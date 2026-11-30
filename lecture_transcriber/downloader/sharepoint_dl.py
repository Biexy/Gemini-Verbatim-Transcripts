"""Lightweight, resilient Microsoft SharePoint / Stream downloader powered by yt-dlp."""

from __future__ import annotations

import os
import random
import threading
import time
from pathlib import Path
from typing import Any, Callable

import yt_dlp

from ..config import AppConfig, clean_filename
from ..network import is_online, wait_for_internet
from .url_parser import (
    DownloadCancelledError,
    DownloadError,
    DownloadPausedError,
    SharePointAuthError,
)
from .youtube_dl import (
    _QuietYtdlpLogger,
    _check_control_events,
    _cleanup_partial_files,
    _find_downloaded_file,
    _wait_interruptible,
)

SHAREPOINT_ECO_AUDIO_FORMAT = "bestaudio[abr<=64]/bestaudio[abr<=96]/worstaudio/bestaudio/ba"
SHAREPOINT_BALANCED_AUDIO_FORMAT = "bestaudio[abr<=128]/bestaudio/ba"
SHAREPOINT_STRICT_AUDIO_FORMAT = SHAREPOINT_ECO_AUDIO_FORMAT
SHAREPOINT_FALLBACK_AUDIO_FORMAT = "source/best"

# On SharePoint slide recordings, the original `source` MP4 is typically far smaller
# and sharper than SharePoint's transcoded DASH/HLS video segments (e.g. 50 MB vs 155 MB).
SHAREPOINT_VIDEO_QUALITY_FORMATS: dict[str, str] = {
    "480p": "bestvideo[height<=480][ext=mp4]+bestaudio[ext=m4a]/best[height<=480][ext=mp4]/source/best",
    "720p": "source/bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best",
    "best": "source/bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
}
SHAREPOINT_FALLBACK_VIDEO_FORMAT = "source/best"

SHAREPOINT_AUTH_ERROR_MSG = (
    "رابط SharePoint يتطلب صلاحية وصول أو ملف كوكيز — استخدم رابط المشاركة العام (:v:/g/...) "
    "أو أضف ملف cookies.txt من الإعدادات. | SharePoint URL requires session cookies — "
    "use a public share link (:v:/g/...) or configure cookies.txt in Settings."
)

_AUTH_ERROR_MARKERS = (
    "login.microsoftonline.com",
    "session cookies are required",
    "login required",
    "authentication required",
    "http error 401",
    "401 unauthorized",
    "access denied",
)

_PERMANENT_ERROR_MARKERS = (
    "http error 404",
    "file not found",
    "item does not exist",
    "this item might not exist",
    "has been removed",
)

_FORMAT_FALLBACK_MARKERS = (
    "requested format",
    "format is not available",
    "no video formats found",
    "no audio formats found",
    "fragment",
    "did not get any data blocks",
    "empty",
)


def _is_sharepoint_auth_error(err_text: str) -> bool:
    lower = (err_text or "").lower()
    return any(marker in lower for marker in _AUTH_ERROR_MARKERS)


def _is_permanent_sharepoint_error(err_text: str) -> bool:
    lower = (err_text or "").lower()
    return any(marker in lower for marker in _PERMANENT_ERROR_MARKERS)


def _should_use_format_fallback(err_text: str) -> bool:
    lower = (err_text or "").lower()
    return any(marker in lower for marker in _FORMAT_FALLBACK_MARKERS)


def _resolve_download_mode(cfg: AppConfig) -> str:
    mode = str(getattr(cfg, "download_mode", "eco") or "eco").strip().lower()
    return mode if mode in ("eco", "balanced", "strict_audio") else "eco"


def _resolve_video_quality(video_quality: str | None, cfg: AppConfig) -> str:
    vq = str(video_quality or getattr(cfg, "video_quality", "720p") or "720p").strip().lower()
    return vq if vq in SHAREPOINT_VIDEO_QUALITY_FORMATS else "720p"


def _wait_for_network_or_control(
    cancel_event: threading.Event | None,
    pause_event: threading.Event | None,
    on_status: Callable[..., Any] | None = None,
) -> None:
    """Wait until internet connectivity returns, aborting immediately on pause/cancel."""
    _check_control_events(cancel_event, pause_event)
    if is_online():
        return

    bridge_stop = threading.Event()

    def _watcher() -> None:
        while not bridge_stop.is_set():
            if (cancel_event and cancel_event.is_set()) or (
                pause_event and pause_event.is_set()
            ):
                bridge_stop.set()
                return
            bridge_stop.wait(timeout=0.2)

    watcher_thread = threading.Thread(target=_watcher, daemon=True)
    watcher_thread.start()
    try:
        reconnected = wait_for_internet(
            stop_event=bridge_stop,
            check_interval=3.0,
            on_status=on_status,
        )
    finally:
        bridge_stop.set()
        watcher_thread.join(timeout=1.0)

    _check_control_events(cancel_event, pause_event)
    if not reconnected:
        raise DownloadError("انقطع الاتصال بالإنترنت / Internet connection unavailable")


def _build_common_ydl_opts(
    out_tmpl: str,
    cfg: AppConfig,
    progress_hook: Callable[[dict[str, Any]], None],
    logger: _QuietYtdlpLogger,
    *,
    postprocessor_hook: Callable[[dict[str, Any]], None] | None = None,
    merge_mp4: bool = False,
) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "outtmpl": out_tmpl,
        "continuedl": True,
        "concurrent_fragment_downloads": 4,
        "retries": 10,
        "fragment_retries": 10,
        "file_access_retries": 5,
        "socket_timeout": cfg.socket_timeout,
        "http_chunk_size": 1048576,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "progress_hooks": [progress_hook],
        "logger": logger,
    }
    if merge_mp4:
        opts["merge_output_format"] = "mp4"
    if postprocessor_hook is not None:
        opts["postprocessor_hooks"] = [postprocessor_hook]
    if cfg.proxy:
        opts["proxy"] = cfg.proxy
    cookies_path = str(getattr(cfg, "cookies_file", "") or "").strip()
    if cookies_path and os.path.isfile(cookies_path):
        opts["cookiefile"] = cookies_path
    return opts


def _build_audio_profiles(
    out_tmpl: str,
    cfg: AppConfig,
    progress_hook: Callable[[dict[str, Any]], None],
    logger: _QuietYtdlpLogger,
) -> list[dict[str, Any]]:
    common = _build_common_ydl_opts(out_tmpl, cfg, progress_hook, logger)
    mode = _resolve_download_mode(cfg)
    primary_fmt = (
        SHAREPOINT_BALANCED_AUDIO_FORMAT
        if mode == "balanced"
        else SHAREPOINT_ECO_AUDIO_FORMAT
    )

    primary = dict(common)
    primary["format"] = primary_fmt
    profiles = [primary]

    if mode != "strict_audio":
        fallback = dict(common)
        fallback["format"] = SHAREPOINT_FALLBACK_AUDIO_FORMAT
        profiles.append(fallback)

    return profiles


def _build_video_profiles(
    out_tmpl: str,
    cfg: AppConfig,
    video_quality: str,
    progress_hook: Callable[[dict[str, Any]], None],
    postprocessor_hook: Callable[[dict[str, Any]], None],
    logger: _QuietYtdlpLogger,
) -> list[dict[str, Any]]:
    vq = _resolve_video_quality(video_quality, cfg)
    common = _build_common_ydl_opts(
        out_tmpl,
        cfg,
        progress_hook,
        logger,
        postprocessor_hook=postprocessor_hook,
        merge_mp4=True,
    )
    primary = dict(common)
    primary["format"] = SHAREPOINT_VIDEO_QUALITY_FORMATS[vq]

    fallback = dict(common)
    fallback["format"] = SHAREPOINT_FALLBACK_VIDEO_FORMAT

    return [primary, fallback]


def download_sharepoint_audio(
    url: str,
    source_id: str,
    temp_dir: str | Path,
    config: AppConfig | None = None,
    progress_cb: Callable[[float, float, float | None, int, int], Any] | None = None,
    cancel_event: threading.Event | None = None,
    pause_event: threading.Event | None = None,
    on_status: Callable[..., Any] | None = None,
) -> str:
    """Download audio from a Microsoft SharePoint / Stream URL via yt-dlp.

    Prefers lightweight adaptive audio-only DASH/HLS streams in ``eco`` / ``strict_audio``
    modes, supports ``cookies_file`` for private links, resume via ``continuedl``,
    and automatic outage recovery.
    """
    cfg = config or AppConfig()
    out_dir = Path(temp_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_id = clean_filename(source_id or "sharepoint_audio", max_length=80)
    out_tmpl = str(out_dir / f"{safe_id}.%(ext)s")

    recorded_file: dict[str, str | None] = {"path": None}

    def _progress_hook(d: dict[str, Any]) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError("تم إلغاء التحميل / Download cancelled")
        if pause_event is not None and pause_event.is_set():
            raise DownloadPausedError("تم إيقاف التحميل مؤقتاً / Download paused")

        status = d.get("status")
        if status == "finished":
            if d.get("filename"):
                recorded_file["path"] = str(d["filename"])
            total = int(d.get("total_bytes") or d.get("downloaded_bytes") or 0)
            if progress_cb:
                try:
                    progress_cb(100.0, float(d.get("speed") or 0.0), 0.0, total, total)
                except Exception:
                    pass
            return

        if status == "downloading":
            downloaded = int(d.get("downloaded_bytes") or 0)
            total = int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
            speed = float(d.get("speed") or 0.0)
            eta = d.get("eta")
            eta_val = float(eta) if isinstance(eta, (int, float)) else None
            pct = min(100.0, (downloaded / total) * 100.0) if total > 0 else 0.0
            if progress_cb:
                try:
                    progress_cb(pct, speed, eta_val, downloaded, total)
                except Exception:
                    pass

    mode = _resolve_download_mode(cfg)
    profile_count = len(_build_audio_profiles(out_tmpl, cfg, _progress_hook, _QuietYtdlpLogger()))
    raw_retries = int(cfg.max_retries)
    max_attempts = max(profile_count, raw_retries + 1) if raw_retries >= 1 else 1
    profile_index = 0
    attempt = 0
    last_error: Exception | None = None

    try:
        while attempt < max_attempts:
            _check_control_events(cancel_event, pause_event)
            _wait_for_network_or_control(cancel_event, pause_event, on_status=on_status)

            logger = _QuietYtdlpLogger()
            profiles = _build_audio_profiles(out_tmpl, cfg, _progress_hook, logger)
            last_profile_idx = len(profiles) - 1
            opts = profiles[min(profile_index, last_profile_idx)]

            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=True)
                    if not recorded_file["path"] and isinstance(info, dict):
                        req_dls = info.get("requested_downloads") or []
                        if req_dls and isinstance(req_dls[0], dict) and req_dls[0].get("filepath"):
                            recorded_file["path"] = str(req_dls[0]["filepath"])
                        else:
                            try:
                                recorded_file["path"] = ydl.prepare_filename(info)
                            except Exception:
                                pass

                found = _find_downloaded_file(out_dir, safe_id, recorded_file["path"])
                if found is not None:
                    return str(found)

                raise DownloadError(
                    f"لم يتم العثور على الملف المحمّل بعد انتهاء التحميل / "
                    f"Downloaded file not found for {source_id}"
                )

            except (DownloadCancelledError, DownloadPausedError, SharePointAuthError):
                raise
            except Exception as exc:
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelledError("تم إلغاء التحميل / Download cancelled") from exc
                if pause_event is not None and pause_event.is_set():
                    raise DownloadPausedError("تم إيقاف التحميل مؤقتاً / Download paused") from exc

                last_error = exc
                err_msg = " | ".join([str(exc), *logger.errors])

                if _is_sharepoint_auth_error(err_msg):
                    raise SharePointAuthError(SHAREPOINT_AUTH_ERROR_MSG) from exc

                if _is_permanent_sharepoint_error(err_msg):
                    raise DownloadError(
                        f"فيديو SharePoint غير موجود أو تم حذفه / SharePoint video not found ({source_id}): {exc}"
                    ) from exc

                if not is_online():
                    _wait_for_network_or_control(cancel_event, pause_event, on_status=on_status)
                    continue

                lower_err = err_msg.lower()
                if _should_use_format_fallback(err_msg) and profile_index < last_profile_idx:
                    profile_index += 1
                    _wait_interruptible(0.5, cancel_event, pause_event)
                    attempt += 1
                    continue

                if (
                    mode == "strict_audio"
                    and profile_index >= last_profile_idx
                    and ("requested format" in lower_err or "format is not available" in lower_err)
                ):
                    break

                attempt += 1
                if attempt >= max_attempts:
                    break

                delay = min(30.0, 2.0 * (2 ** min(attempt - 1, 4))) * random.uniform(0.5, 1.0)
                _wait_interruptible(delay, cancel_event, pause_event)
    except DownloadCancelledError:
        _cleanup_partial_files(out_dir, safe_id)
        raise

    if mode == "strict_audio":
        raise DownloadError(
            f"لم يتم العثور على بث صوتي فقط في وضع الصوت الصارم (Strict Audio) لرابط SharePoint ({source_id}) / "
            f"No audio-only stream available in Strict Audio mode for SharePoint ({source_id}): {last_error}"
        ) from last_error

    raise DownloadError(
        f"فشل تحميل الصوت من SharePoint بعد {max_attempts} محاولات / "
        f"SharePoint audio download failed for {source_id}: {last_error}"
    ) from last_error


def download_sharepoint_video(
    url: str,
    source_id: str,
    temp_dir: str | Path,
    config: AppConfig | None = None,
    video_quality: str = "720p",
    progress_cb: Callable[[float, float, float | None, int, int], Any] | None = None,
    cancel_event: threading.Event | None = None,
    pause_event: threading.Event | None = None,
    on_status: Callable[..., Any] | None = None,
) -> str:
    """Download an MP4 video from a Microsoft SharePoint / Stream URL via yt-dlp."""
    cfg = config or AppConfig()
    out_dir = Path(temp_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_id = clean_filename(source_id or "sharepoint_video", max_length=80)
    out_tmpl = str(out_dir / f"{safe_id}.%(ext)s")

    recorded_file: dict[str, str | None] = {"path": None, "merged_path": None}

    def _progress_hook(d: dict[str, Any]) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError("تم إلغاء تحميل الفيديو / Video download cancelled")
        if pause_event is not None and pause_event.is_set():
            raise DownloadPausedError("تم إيقاف تحميل الفيديو مؤقتاً / Video download paused")

        status = d.get("status")
        if status == "finished":
            if d.get("filename"):
                recorded_file["path"] = str(d["filename"])
            total = int(d.get("total_bytes") or d.get("downloaded_bytes") or 0)
            if progress_cb:
                try:
                    progress_cb(100.0, float(d.get("speed") or 0.0), 0.0, total, total)
                except Exception:
                    pass
            return

        if status == "downloading":
            downloaded = int(d.get("downloaded_bytes") or 0)
            total = int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
            speed = float(d.get("speed") or 0.0)
            eta = d.get("eta")
            eta_val = float(eta) if isinstance(eta, (int, float)) else None
            pct = min(100.0, (downloaded / total) * 100.0) if total > 0 else 0.0
            if progress_cb:
                try:
                    progress_cb(pct, speed, eta_val, downloaded, total)
                except Exception:
                    pass

    def _postprocessor_hook(d: dict[str, Any]) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError("تم إلغاء تحميل الفيديو / Video download cancelled")
        if d.get("status") == "finished":
            info_dict = d.get("info_dict")
            if isinstance(info_dict, dict):
                fp = info_dict.get("filepath") or info_dict.get("_filename")
                if fp:
                    recorded_file["merged_path"] = str(fp)

    vq = _resolve_video_quality(video_quality, cfg)
    profile_count = len(
        _build_video_profiles(
            out_tmpl, cfg, vq, _progress_hook, _postprocessor_hook, _QuietYtdlpLogger()
        )
    )
    raw_retries = int(cfg.max_retries)
    max_attempts = max(profile_count, raw_retries + 1) if raw_retries >= 1 else 1
    profile_index = 0
    attempt = 0
    last_error: Exception | None = None

    try:
        while attempt < max_attempts:
            _check_control_events(cancel_event, pause_event)
            _wait_for_network_or_control(cancel_event, pause_event, on_status=on_status)

            logger = _QuietYtdlpLogger()
            profiles = _build_video_profiles(
                out_tmpl, cfg, vq, _progress_hook, _postprocessor_hook, logger
            )
            last_profile_idx = len(profiles) - 1
            opts = profiles[min(profile_index, last_profile_idx)]

            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=True)
                    if isinstance(info, dict):
                        req_dls = info.get("requested_downloads") or []
                        if req_dls and isinstance(req_dls[0], dict) and req_dls[0].get("filepath"):
                            recorded_file["merged_path"] = str(req_dls[0]["filepath"])
                        elif not recorded_file["merged_path"] and not recorded_file["path"]:
                            try:
                                recorded_file["path"] = ydl.prepare_filename(info)
                            except Exception:
                                pass

                preferred_mp4 = out_dir / f"{safe_id}.mp4"
                if (
                    recorded_file["merged_path"]
                    and Path(recorded_file["merged_path"]).is_file()
                    and Path(recorded_file["merged_path"]).stat().st_size > 0
                ):
                    return str(Path(recorded_file["merged_path"]).resolve())
                if preferred_mp4.is_file() and preferred_mp4.stat().st_size > 0:
                    return str(preferred_mp4.resolve())

                found = _find_downloaded_file(out_dir, safe_id, recorded_file["path"])
                if found is not None:
                    return str(found.resolve())

                raise DownloadError(
                    f"لم يتم العثور على ملف الفيديو بعد انتهاء التحميل / "
                    f"Downloaded video file not found for {source_id}"
                )

            except (DownloadCancelledError, DownloadPausedError, SharePointAuthError):
                raise
            except Exception as exc:
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelledError("تم إلغاء تحميل الفيديو / Video download cancelled") from exc
                if pause_event is not None and pause_event.is_set():
                    raise DownloadPausedError("تم إيقاف تحميل الفيديو مؤقتاً / Video download paused") from exc

                last_error = exc
                err_msg = " | ".join([str(exc), *logger.errors])

                if _is_sharepoint_auth_error(err_msg):
                    raise SharePointAuthError(SHAREPOINT_AUTH_ERROR_MSG) from exc

                if _is_permanent_sharepoint_error(err_msg):
                    raise DownloadError(
                        f"فيديو SharePoint غير موجود أو تم حذفه / SharePoint video not found ({source_id}): {exc}"
                    ) from exc

                if not is_online():
                    _wait_for_network_or_control(cancel_event, pause_event, on_status=on_status)
                    continue

                if _should_use_format_fallback(err_msg) and profile_index < last_profile_idx:
                    profile_index += 1
                    _wait_interruptible(0.5, cancel_event, pause_event)
                    attempt += 1
                    continue

                attempt += 1
                if attempt >= max_attempts:
                    break

                if profile_index < last_profile_idx:
                    profile_index += 1

                delay = min(30.0, 2.0 * (2 ** min(attempt - 1, 4))) * random.uniform(0.5, 1.0)
                _wait_interruptible(delay, cancel_event, pause_event)
    except DownloadCancelledError:
        _cleanup_partial_files(out_dir, safe_id)
        raise

    raise DownloadError(
        f"فشل تحميل الفيديو من SharePoint بعد {max_attempts} محاولات / "
        f"SharePoint video download failed for {source_id}: {last_error}"
    ) from last_error
