"""Ultra-lightweight zero-dependency local Web UI & REST/SSE server.

Uses Python's standard library ``http.server.ThreadingHTTPServer`` so startup is
instant (<0.2s) with minimal RAM footprint and zero external web frameworks.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import asdict, is_dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional

STATIC_DIR = Path(__file__).resolve().parent / "static"
INDEX_HTML_PATH = STATIC_DIR / "index.html"

_JOB_ACTION_RE = re.compile(r"^/api/jobs/([^/]+)/(pause|resume|retry|cancel|transcript|download_video)$")
_COURSE_COMPLETE_RE = re.compile(r"^/api/courses/([^/]+)/complete$")
_VIDEO_DL_CANCEL_RE = re.compile(r"^/api/video_downloads/([^/]+)/cancel$")
_JOB_ITEM_RE = re.compile(r"^/api/jobs/([^/]+)$")
_VIDEO_EXTS = (".mp4", ".mkv", ".webm", ".mov", ".m4v")


def mask_api_key(key: str) -> str:
    """Return a masked representation of an API key, never exposing the secret."""
    if not key:
        return ""
    key = key.strip()
    if len(key) <= 8:
        return "*" * len(key)
    return f"{key[:4]}...{key[-4:]}"


def serialize_config_safe(config: Any) -> dict[str, Any]:
    """Convert AppConfig (dataclass or dict) to a JSON-safe dict with masked API key."""
    effective_key = ""
    if hasattr(config, "effective_api_key") and callable(config.effective_api_key):
        try:
            effective_key = str(config.effective_api_key() or "")
        except Exception:
            effective_key = ""

    if hasattr(config, "to_dict") and callable(config.to_dict):
        try:
            raw = dict(config.to_dict(mask_api_key=True))
            if not effective_key and raw.get("has_api_key"):
                masked = str(raw.get("gemini_api_key", ""))
            else:
                masked = mask_api_key(effective_key)
                raw["gemini_api_key"] = masked
                raw["has_api_key"] = bool(effective_key.strip())
            raw["api_key_masked"] = masked
            return raw
        except Exception:
            pass

    if is_dataclass(config):
        raw = asdict(config)
    elif isinstance(config, dict):
        raw = dict(config)
    else:
        raw = {k: getattr(config, k) for k in dir(config) if not k.startswith("_") and not callable(getattr(config, k))}

    api_key = effective_key or str(raw.get("gemini_api_key", "") or "")
    masked = mask_api_key(api_key)
    raw["gemini_api_key"] = masked
    raw["has_api_key"] = bool(api_key.strip())
    raw["api_key_masked"] = masked
    return raw


def _default_ffmpeg_status() -> dict[str, Any]:
    """Detect ffmpeg via downloader.audio_processor.check_ffmpeg or shutil.which."""
    try:
        from lecture_transcriber.downloader.audio_processor import check_ffmpeg  # type: ignore

        res = check_ffmpeg()
        if isinstance(res, dict):
            return res
        if isinstance(res, tuple):
            avail = bool(res[0])
            info = str(res[1]) if len(res) > 1 else ""
            return {"available": avail, "version": info if avail else "", "error": "" if avail else info}
        if isinstance(res, bool):
            return {"available": res, "path": shutil.which("ffmpeg") or ""}
    except Exception:
        pass

    ff_path = shutil.which("ffmpeg")
    if not ff_path:
        return {"available": False, "path": "", "error": "ffmpeg not found in PATH"}
    return {"available": True, "path": ff_path, "version": ff_path}


def _to_plain(obj: Any) -> Any:
    if is_dataclass(obj):
        return asdict(obj)
    if isinstance(obj, dict):
        return {k: _to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_plain(v) for v in obj]
    return obj


def _parse_urls_input(payload: dict[str, Any]) -> list[str]:
    """Extract clean URL list from either urls_text (newline string) or urls (list)."""
    urls: list[str] = []
    if isinstance(payload.get("urls"), list):
        for item in payload["urls"]:
            s = str(item).strip()
            if s and not s.startswith("#"):
                urls.append(s)
    urls_text = payload.get("urls_text", "")
    if isinstance(urls_text, str) and urls_text.strip():
        for line in urls_text.splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                urls.append(s)
    return urls


def _open_folder_in_os(folder_path: str) -> None:
    """Safely open a directory in the OS file explorer."""
    os.makedirs(folder_path, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(folder_path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", folder_path])
    else:
        subprocess.Popen(["xdg-open", folder_path])


class TranscriberHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with clean SSE shutdown signaling and app context."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        *,
        engine: Any,
        config_manager: Any,
        db: Any,
        ffmpeg_status_fn: Optional[Callable[[], dict[str, Any]]] = None,
    ) -> None:
        self.engine = engine
        self.config_manager = config_manager
        self.db = db
        self.ffmpeg_status_fn = ffmpeg_status_fn or _default_ffmpeg_status
        self.shutdown_event = threading.Event()
        self._ffmpeg_cache: Optional[dict[str, Any]] = None
        super().__init__(server_address, handler_cls)

    def _video_target_for_job(
        self,
        job: dict[str, Any],
        courses_by_id: dict[str, dict[str, Any]],
        cfg: Any,
    ) -> tuple[Path, str]:
        from lecture_transcriber.config import clean_filename, strip_media_extension

        course = courses_by_id.get(str(job.get("course_id") or ""))
        course_dir = (course or {}).get("output_dir") or (
            cfg.get("output_base_dir") if isinstance(cfg, dict) else getattr(cfg, "output_base_dir", "")
        )
        videos_dir = Path(course_dir or ".") / "Videos"
        seq = int(job.get("seq_num") or 0)
        raw_title = strip_media_extension(str(job.get("title") or "").strip())
        if not raw_title:
            raw_title = f"Lecture_{seq:03d}" if seq > 0 else "Lecture"
        safe_title = clean_filename(raw_title, max_length=100)
        stem = f"{seq:03d}_{safe_title}" if seq > 0 else safe_title
        return videos_dir, stem

    def get_video_downloads_snapshot(
        self,
        courses: list[dict[str, Any]],
        jobs: list[dict[str, Any]],
        cfg: Any,
    ) -> dict[str, dict[str, Any]]:
        """Build `video_downloads` map from SQLite job fields + fast scan of `<course>/Videos/`."""
        courses_by_id = {str(c.get("id") or ""): c for c in courses}
        snap: dict[str, dict[str, Any]] = {}
        untracked_jobs: list[dict[str, Any]] = []
        dirs_to_scan: set[Path] = set()

        for j in jobs:
            jid = str(j.get("id") or "")
            if not jid:
                continue
            v_status = str(j.get("video_status") or "").strip().lower()
            v_path = str(j.get("video_path") or "").strip()
            v_size = int(j.get("video_size_bytes") or 0)

            if v_status == "done" and v_path:
                snap[jid] = {
                    "job_id": jid,
                    "status": "done",
                    "progress": 100.0,
                    "speed_bps": 0.0,
                    "path": v_path,
                    "filename": os.path.basename(v_path),
                    "size_bytes": v_size,
                }
            elif v_status in ("queued", "downloading", "failed", "cancelled"):
                j_stage = str(j.get("stage") or "").strip().lower()
                is_active_dl = v_status == "downloading"
                prog = (
                    float(j.get("progress") or 0.0)
                    if is_active_dl
                    and (j_stage in ("downloading_video", "downloading") or j.get("task_mode") == "video_only")
                    else 0.0
                )
                entry: dict[str, Any] = {
                    "job_id": jid,
                    "status": v_status,
                    "progress": round(prog, 1),
                    "speed_bps": float(j.get("speed_bps") or 0.0) if is_active_dl else 0.0,
                    "path": v_path,
                    "filename": os.path.basename(v_path) if v_path else "",
                    "size_bytes": v_size,
                }
                if v_status == "failed":
                    entry["error"] = str(j.get("error_message") or "")
                snap[jid] = entry
            else:
                untracked_jobs.append(j)
                vdir, _ = self._video_target_for_job(j, courses_by_id, cfg)
                dirs_to_scan.add(vdir)

        if not untracked_jobs:
            return snap

        # Fast single-pass scandir only for course Videos/ folders that have untracked jobs
        existing_by_dir: dict[Path, dict[str, tuple[str, str, int]]] = {}
        for vdir in dirs_to_scan:
            if not vdir.is_dir():
                continue
            found_map: dict[str, tuple[str, str, int]] = {}
            try:
                with os.scandir(vdir) as it:
                    for entry in it:
                        if not entry.is_file():
                            continue
                        stem, ext = os.path.splitext(entry.name)
                        if ext.lower() not in _VIDEO_EXTS:
                            continue
                        try:
                            sz = entry.stat().st_size
                        except OSError:
                            continue
                        if sz > 50_000:
                            found_map[stem.lower()] = (entry.path, entry.name, sz)
            except OSError:
                pass
            existing_by_dir[vdir] = found_map

        for j in untracked_jobs:
            jid = str(j.get("id") or "")
            vdir, stem = self._video_target_for_job(j, courses_by_id, cfg)
            match = existing_by_dir.get(vdir, {}).get(stem.lower())
            if match is not None:
                found_path, found_name, found_size = match
                snap[jid] = {
                    "job_id": jid,
                    "status": "done",
                    "progress": 100.0,
                    "speed_bps": 0.0,
                    "path": found_path,
                    "filename": found_name,
                    "size_bytes": found_size,
                }
        return snap

    def get_ffmpeg_status(self) -> dict[str, Any]:
        if self._ffmpeg_cache is None:
            try:
                self._ffmpeg_cache = self.ffmpeg_status_fn()
            except Exception as exc:
                self._ffmpeg_cache = {"available": False, "error": str(exc)}
        return self._ffmpeg_cache

    def shutdown(self) -> None:
        self.shutdown_event.set()
        super().shutdown()

    def server_close(self) -> None:
        self.shutdown_event.set()
        super().server_close()


class TranscriberRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler serving the single-file Web UI, REST API, and SSE stream."""

    protocol_version = "HTTP/1.1"

    @property
    def app_server(self) -> TranscriberHTTPServer:
        return self.server  # type: ignore[return-value]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Keep console output clean unless debugging
        if os.environ.get("TRANSCRIBER_HTTP_DEBUG"):
            super().log_message(format, *args)

    # ---------- Response helpers ----------

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(_to_plain(payload), ensure_ascii=False).encode("utf-8")
        self._send_bytes(int(status), body, "application/json; charset=utf-8")

    def _send_error_json(self, message: str, status: int = HTTPStatus.BAD_REQUEST) -> None:
        self._send_json({"ok": False, "error": message}, status=status)

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_len)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > 5 * 1024 * 1024:
            raise ValueError("Request body too large")
        raw = self.rfile.read(length)
        if not raw:
            return {}
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def _get_config(self) -> Any:
        cm = self.app_server.config_manager
        if hasattr(cm, "get"):
            return cm.get()
        if hasattr(cm, "config"):
            return cm.config
        if hasattr(cm, "load"):
            return cm.load()
        return cm

    def _get_online_status(self) -> bool:
        engine = self.app_server.engine
        for attr in ("is_online", "online"):
            val = getattr(engine, attr, None)
            if callable(val):
                try:
                    return bool(val())
                except Exception:
                    pass
            elif isinstance(val, bool):
                return val
        net_mon = getattr(engine, "network_monitor", None)
        if net_mon is not None:
            val = getattr(net_mon, "is_online", None)
            if callable(val):
                return bool(val())
            if isinstance(val, bool):
                return val
        return True

    def _build_state_snapshot(self) -> dict[str, Any]:
        cfg = self._get_config()
        db = self.app_server.db
        courses = _to_plain(db.list_courses()) if hasattr(db, "list_courses") else []
        jobs = _to_plain(db.list_jobs()) if hasattr(db, "list_jobs") else []
        stats = _to_plain(db.get_stats()) if hasattr(db, "get_stats") else {}
        return {
            "config": serialize_config_safe(cfg),
            "courses": courses,
            "jobs": jobs,
            "stats": stats,
            "online": self._get_online_status(),
            "ffmpeg": self.app_server.get_ffmpeg_status(),
            "video_downloads": self.app_server.get_video_downloads_snapshot(courses, jobs, cfg),
        }

    # ---------- HTTP Verb Dispatch ----------

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            if not INDEX_HTML_PATH.is_file():
                self._send_error_json("index.html not found", HTTPStatus.NOT_FOUND)
                return
            self._send_bytes(
                int(HTTPStatus.OK),
                INDEX_HTML_PATH.read_bytes(),
                "text/html; charset=utf-8",
            )
            return

        if path == "/api/state":
            try:
                self._send_json(self._build_state_snapshot())
            except Exception as exc:
                self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if path == "/api/events":
            self._handle_sse()
            return

        match = _JOB_ACTION_RE.match(path)
        if match and match.group(2) == "transcript":
            job_id = urllib.parse.unquote(match.group(1))
            self._handle_get_transcript(job_id)
            return

        match_complete = _COURSE_COMPLETE_RE.match(path)
        if match_complete:
            course_id = urllib.parse.unquote(match_complete.group(1))
            self._handle_get_course_complete(course_id)
            return

        self._send_error_json("Endpoint not found", HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path

        try:
            body = self._read_json_body()
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
            return
        except json.JSONDecodeError as exc:
            self._send_error_json(f"Invalid JSON: {exc}", HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/enqueue":
            self._handle_enqueue(body)
            return

        if path == "/api/download_videos":
            self._handle_download_videos_batch(body)
            return

        if path == "/api/pause_all":
            try:
                res = self.app_server.engine.pause_all()
                self._send_json({"ok": True, "result": res})
            except Exception as exc:
                self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if path == "/api/resume_all":
            try:
                res = self.app_server.engine.resume_all()
                self._send_json({"ok": True, "result": res})
            except Exception as exc:
                self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if path == "/api/settings":
            self._handle_update_settings(body)
            return

        if path == "/api/open_folder":
            self._handle_open_folder(body)
            return

        match_vdl = _VIDEO_DL_CANCEL_RE.match(path)
        if match_vdl:
            dl_id = urllib.parse.unquote(match_vdl.group(1))
            self._handle_cancel_video_download(dl_id)
            return

        match = _JOB_ACTION_RE.match(path)
        if match:
            job_id = urllib.parse.unquote(match.group(1))
            action = match.group(2)
            if action in ("pause", "resume", "retry", "cancel"):
                self._handle_job_action(job_id, action)
                return
            if action == "download_video":
                self._handle_download_video(job_id, body)
                return

        self._send_error_json("Endpoint not found", HTTPStatus.NOT_FOUND)

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        match = _JOB_ITEM_RE.match(parsed.path)
        if not match:
            self._send_error_json("Endpoint not found", HTTPStatus.NOT_FOUND)
            return

        job_id = urllib.parse.unquote(match.group(1))
        try:
            db = self.app_server.db
            engine = self.app_server.engine
            job = db.get_job(job_id) if hasattr(db, "get_job") else None
            if job is None:
                self._send_error_json("Job not found", HTTPStatus.NOT_FOUND)
                return

            if hasattr(engine, "delete_job"):
                engine.delete_job(job_id)
            else:
                if hasattr(engine, "cancel_job"):
                    try:
                        engine.cancel_job(job_id)
                    except Exception:
                        pass
                db.delete_job(job_id)

            self._send_json({"ok": True, "deleted": job_id})
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    # ---------- Endpoint implementations ----------

    def _enqueue_via_engine(
        self,
        course_name: str,
        urls: list[str],
        *,
        include_playlist: bool = False,
        task_mode: str = "transcribe",
    ) -> Any:
        """Invoke engine.enqueue_urls with TypeError fallback for mock engines in tests."""
        engine = self.app_server.engine
        try:
            return engine.enqueue_urls(
                course_name,
                urls,
                include_playlist=include_playlist,
                task_mode=task_mode,
            )
        except TypeError:
            try:
                return engine.enqueue_urls(
                    course_name,
                    urls,
                    include_playlist=include_playlist,
                )
            except TypeError:
                return engine.enqueue_urls(course_name, urls)

    def _handle_enqueue(self, body: dict[str, Any]) -> None:
        course_name = str(body.get("course_name", "")).strip()
        urls = _parse_urls_input(body)
        if not course_name:
            self._send_error_json("course_name is required", HTTPStatus.BAD_REQUEST)
            return
        if not urls:
            self._send_error_json("At least one URL is required", HTTPStatus.BAD_REQUEST)
            return

        raw_task_mode = body.get("task_mode")
        if raw_task_mode is None or (isinstance(raw_task_mode, str) and not raw_task_mode.strip()):
            task_mode = "transcribe_video" if bool(body.get("also_download_video", False)) else "transcribe"
        elif isinstance(raw_task_mode, str):
            task_mode = raw_task_mode.strip().lower()
        else:
            self._send_error_json("Invalid task_mode", HTTPStatus.BAD_REQUEST)
            return

        from lecture_transcriber.config import VALID_TASK_MODES

        if task_mode not in VALID_TASK_MODES:
            self._send_error_json(
                f"Invalid task_mode '{raw_task_mode}'. Expected one of: {', '.join(VALID_TASK_MODES)}",
                HTTPStatus.BAD_REQUEST,
            )
            return

        try:
            include_playlist = bool(body.get("include_playlist", False))
            result = self._enqueue_via_engine(
                course_name,
                urls,
                include_playlist=include_playlist,
                task_mode=task_mode,
            )

            if isinstance(result, dict):
                payload = {"ok": True, **result}
                payload.setdefault("task_mode", task_mode)
                payload.setdefault("video_downloads_started", 0)
            else:
                payload = {
                    "ok": True,
                    "result": result,
                    "task_mode": task_mode,
                    "video_downloads_started": 0,
                }
            self._send_json(payload)
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_download_videos_batch(self, body: dict[str, Any]) -> None:
        course_name = str(body.get("course_name", "")).strip() or "Videos"
        urls = _parse_urls_input(body)
        if not urls:
            self._send_error_json("At least one URL is required", HTTPStatus.BAD_REQUEST)
            return

        try:
            include_playlist = bool(body.get("include_playlist", False))
            result = self._enqueue_via_engine(
                course_name,
                urls,
                include_playlist=include_playlist,
                task_mode="video_only",
            )

            if isinstance(result, dict):
                course = _to_plain(result.get("course") or {})
                course_dir = str(course.get("output_dir") or "") if isinstance(course, dict) else ""
                videos_dir = str(Path(course_dir) / "Videos") if course_dir else ""
                payload: dict[str, Any] = {
                    "ok": True,
                    **result,
                    "task_mode": "video_only",
                    "course_name": (course.get("name") if isinstance(course, dict) else None) or course_name,
                    "videos_dir": videos_dir,
                    "total": int(result.get("total_expanded", result.get("added", 0)) or 0),
                    "started": int(result.get("video_downloads_started", result.get("added", 0)) or 0),
                    "existing": int(result.get("skipped_existing", 0) or 0),
                }
            else:
                payload = {
                    "ok": True,
                    "task_mode": "video_only",
                    "course_name": course_name,
                    "result": result,
                }
            self._send_json(payload)
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_job_action(self, job_id: str, action: str) -> None:
        db = self.app_server.db
        engine = self.app_server.engine
        if hasattr(db, "get_job") and db.get_job(job_id) is None:
            self._send_error_json("Job not found", HTTPStatus.NOT_FOUND)
            return

        method_name = f"{action}_job"
        method = getattr(engine, method_name, None)
        if method is None:
            self._send_error_json(f"Engine does not support {method_name}", HTTPStatus.NOT_IMPLEMENTED)
            return

        try:
            result = method(job_id)
            updated = db.get_job(job_id) if hasattr(db, "get_job") else None
            self._send_json({"ok": True, "action": action, "job_id": job_id, "result": result, "job": updated})
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_get_transcript(self, job_id: str) -> None:
        db = self.app_server.db
        job = db.get_job(job_id) if hasattr(db, "get_job") else None
        if not job:
            self._send_error_json("Job not found", HTTPStatus.NOT_FOUND)
            return
        job_dict = _to_plain(job)
        out_path = job_dict.get("output_path") or ""
        if not out_path or not os.path.isfile(out_path):
            self._send_error_json("Transcript file not available yet", HTTPStatus.NOT_FOUND)
            return
        try:
            content = Path(out_path).read_text(encoding="utf-8", errors="replace")
            self._send_json(
                {
                    "ok": True,
                    "job_id": job_id,
                    "title": job_dict.get("title") or Path(out_path).stem,
                    "filename": os.path.basename(out_path),
                    "path": out_path,
                    "content": content,
                }
            )
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_get_course_complete(self, course_id: str) -> None:
        db = self.app_server.db
        courses = _to_plain(db.list_courses()) if hasattr(db, "list_courses") else []
        course = next((c for c in courses if str(c.get("id") or "") == course_id), None)
        if not course:
            self._send_error_json("Course not found", HTTPStatus.NOT_FOUND)
            return
        out_dir = str(course.get("output_dir") or "")
        if not out_dir or not os.path.isdir(out_dir):
            self._send_error_json("مجلد المادة غير موجود بعد", HTTPStatus.NOT_FOUND)
            return
        from lecture_transcriber.config import clean_filename

        out_path = Path(out_dir)
        clean_course = clean_filename(str(course.get("name") or "Course"))
        preferred = out_path / f"000_Complete_{clean_course}.md"
        if preferred.is_file():
            target = preferred
        else:
            matches = sorted(
                (p for p in out_path.glob("000_Complete_*.md") if p.is_file()),
                key=lambda p: (len(p.name), p.name),
            )
            if not matches:
                self._send_error_json(
                    "الملف الشامل غير جاهز بعد — أكمل محاضرة واحدة على الأقل",
                    HTTPStatus.NOT_FOUND,
                )
                return
            target = matches[0]
        try:
            content = target.read_text(encoding="utf-8", errors="replace")
            self._send_json(
                {
                    "ok": True,
                    "course_id": course_id,
                    "title": f"{course.get('name', 'المادة')} — الملف الشامل",
                    "filename": target.name,
                    "path": str(target),
                    "content": content,
                }
            )
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_update_settings(self, body: dict[str, Any]) -> None:
        cm = self.app_server.config_manager
        updates: dict[str, Any] = {}

        if "gemini_api_key" in body and isinstance(body["gemini_api_key"], str):
            if body["gemini_api_key"].strip():
                updates["gemini_api_key"] = body["gemini_api_key"].strip()

        if "output_base_dir" in body and isinstance(body["output_base_dir"], str):
            val = body["output_base_dir"].strip()
            if val:
                updates["output_base_dir"] = val

        for int_key, lo, hi in (
            ("download_workers", 1, 12),
            ("transcribe_workers", 1, 10),
            ("max_chunk_minutes", 5, 120),
            ("port", 1024, 65535),
        ):
            if int_key in body and body[int_key] is not None:
                try:
                    v = int(body[int_key])
                except (TypeError, ValueError):
                    self._send_error_json(f"Invalid integer for {int_key}", HTTPStatus.BAD_REQUEST)
                    return
                if not (lo <= v <= hi):
                    self._send_error_json(f"{int_key} must be between {lo} and {hi}", HTTPStatus.BAD_REQUEST)
                    return
                updates[int_key] = v

        if "audio_bitrate" in body and isinstance(body["audio_bitrate"], str):
            br = body["audio_bitrate"].strip()
            if re.match(r"^\d{2,3}k$", br):
                updates["audio_bitrate"] = br
            else:
                self._send_error_json("Invalid audio_bitrate (expected e.g. '64k')", HTTPStatus.BAD_REQUEST)
                return

        if "download_mode" in body and body["download_mode"] is not None:
            if not isinstance(body["download_mode"], str):
                self._send_error_json("Invalid download_mode", HTTPStatus.BAD_REQUEST)
                return
            mode_val = body["download_mode"].strip().lower()
            from lecture_transcriber.config import VALID_DOWNLOAD_MODES

            if mode_val not in VALID_DOWNLOAD_MODES:
                self._send_error_json(
                    f"Invalid download_mode '{body['download_mode']}'. Expected one of: {', '.join(VALID_DOWNLOAD_MODES)}",
                    HTTPStatus.BAD_REQUEST,
                )
                return
            updates["download_mode"] = mode_val

        if "video_quality" in body and body["video_quality"] is not None:
            if not isinstance(body["video_quality"], str):
                self._send_error_json("Invalid video_quality", HTTPStatus.BAD_REQUEST)
                return
            vq_val = body["video_quality"].strip().lower()
            from lecture_transcriber.config import VALID_VIDEO_QUALITIES

            if vq_val not in VALID_VIDEO_QUALITIES:
                self._send_error_json(
                    f"Invalid video_quality '{body['video_quality']}'. Expected one of: {', '.join(VALID_VIDEO_QUALITIES)}",
                    HTTPStatus.BAD_REQUEST,
                )
                return
            updates["video_quality"] = vq_val

        if "keep_audio" in body and body["keep_audio"] is not None:
            raw_keep = body["keep_audio"]
            if isinstance(raw_keep, bool):
                updates["keep_audio"] = raw_keep
            elif isinstance(raw_keep, str) and raw_keep.strip().lower() in ("true", "false", "1", "0"):
                updates["keep_audio"] = raw_keep.strip().lower() in ("true", "1")
            elif isinstance(raw_keep, int) and raw_keep in (0, 1):
                updates["keep_audio"] = bool(raw_keep)
            else:
                self._send_error_json("Invalid boolean for keep_audio", HTTPStatus.BAD_REQUEST)
                return

        if "proxy" in body and isinstance(body["proxy"], str):
            updates["proxy"] = body["proxy"].strip()

        if "cookies_file" in body and body["cookies_file"] is not None:
            if not isinstance(body["cookies_file"], str):
                self._send_error_json("Invalid cookies_file", HTTPStatus.BAD_REQUEST)
                return
            updates["cookies_file"] = body["cookies_file"].strip()

        if "models" in body and body["models"] is not None:
            raw_models = body["models"]
            parsed_models: list[str] = []
            if isinstance(raw_models, str):
                parsed_models = [
                    m.strip()
                    for m in re.split(r"[,\r\n]+", raw_models)
                    if m.strip()
                ]
            elif isinstance(raw_models, (list, tuple)):
                for item in raw_models:
                    if not isinstance(item, str):
                        self._send_error_json("Invalid models entry: expected string", HTTPStatus.BAD_REQUEST)
                        return
                    cleaned_m = item.strip()
                    if cleaned_m:
                        parsed_models.append(cleaned_m)
            else:
                self._send_error_json("Invalid models format", HTTPStatus.BAD_REQUEST)
                return

            deduped_models = list(dict.fromkeys(parsed_models))
            if not deduped_models:
                self._send_error_json("models must contain at least one model name", HTTPStatus.BAD_REQUEST)
                return
            updates["models"] = deduped_models

        try:
            if hasattr(cm, "update"):
                cfg = cm.update(**updates)
            else:
                cfg = self._get_config()
                for k, v in updates.items():
                    if hasattr(cfg, k):
                        setattr(cfg, k, v)
                    elif isinstance(cfg, dict):
                        cfg[k] = v
                if hasattr(cm, "save"):
                    cm.save(cfg)

            engine = self.app_server.engine
            if hasattr(engine, "reload_config"):
                engine.reload_config()
            elif hasattr(engine, "update_config"):
                engine.update_config(cfg)

            self._send_json({"ok": True, "config": serialize_config_safe(self._get_config())})
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_download_video(self, job_id: str, body: dict[str, Any]) -> None:
        db = self.app_server.db
        engine = self.app_server.engine
        job_raw = db.get_job(job_id) if hasattr(db, "get_job") else None
        if job_raw is None and hasattr(db, "get_job"):
            self._send_error_json("Job not found", HTTPStatus.NOT_FOUND)
            return

        method = getattr(engine, "request_video_download", None)
        if not callable(method):
            self._send_error_json(
                "Engine does not support request_video_download",
                HTTPStatus.NOT_IMPLEMENTED,
            )
            return

        try:
            res = method(job_id)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if not isinstance(res, dict):
            self._send_json({"ok": True, "job_id": job_id, "result": res})
            return

        if res.get("found") is False:
            self._send_error_json(str(res.get("error") or "Job not found"), HTTPStatus.NOT_FOUND)
            return

        v_path = str(res.get("video_path") or "")
        v_status = str(res.get("video_status") or "")
        v_size = int(res.get("video_size_bytes") or 0)

        if res.get("already_exists") and bool(body.get("open_if_exists", True)):
            open_dir = str(Path(v_path).parent) if v_path else ""
            if not open_dir and job_raw is not None:
                cfg = self._get_config()
                courses = _to_plain(db.list_courses()) if hasattr(db, "list_courses") else []
                courses_by_id = {str(c.get("id") or ""): c for c in courses}
                vdir, _ = self.app_server._video_target_for_job(_to_plain(job_raw), courses_by_id, cfg)
                open_dir = str(vdir)
            if open_dir:
                try:
                    _open_folder_in_os(open_dir)
                except Exception:
                    pass

        video_obj = {
            "job_id": job_id,
            "status": v_status or ("done" if res.get("already_exists") else "queued"),
            "progress": 100.0 if (v_status == "done" or res.get("already_exists")) else 0.0,
            "speed_bps": 0.0,
            "path": v_path,
            "filename": os.path.basename(v_path) if v_path else "",
            "size_bytes": v_size,
        }
        payload = {**res, "video": video_obj}
        self._send_json(payload)

    def _handle_cancel_video_download(self, job_id: str) -> None:
        engine = self.app_server.engine
        method = getattr(engine, "cancel_video_download", None)
        if not callable(method):
            self._send_error_json(
                "Engine does not support cancel_video_download",
                HTTPStatus.NOT_IMPLEMENTED,
            )
            return

        try:
            res = method(job_id)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if not isinstance(res, dict):
            self._send_json({"ok": True, "cancelled": True, "job_id": job_id, "result": res})
            return

        if res.get("found") is False:
            self._send_error_json(str(res.get("error") or "Job not found"), HTTPStatus.NOT_FOUND)
            return

        v_status = str(res.get("video_status") or "cancelled")
        payload = {
            **res,
            "video": {
                "job_id": job_id,
                "status": v_status,
                "speed_bps": 0.0,
            },
        }
        self._send_json(payload)

    def _handle_open_folder(self, body: dict[str, Any]) -> None:
        cfg = self._get_config()
        base_dir = cfg.get("output_base_dir") if isinstance(cfg, dict) else getattr(cfg, "output_base_dir", "")
        target_dir = base_dir

        course_id = body.get("course_id")
        if course_id:
            db = self.app_server.db
            courses = _to_plain(db.list_courses()) if hasattr(db, "list_courses") else []
            for c in courses:
                if c.get("id") == course_id and c.get("output_dir"):
                    target_dir = c["output_dir"]
                    break

        req_videos_dir = str(body.get("videos_dir") or "").strip()
        if req_videos_dir and base_dir:
            try:
                base_abs = os.path.abspath(base_dir)
                req_abs = os.path.abspath(req_videos_dir)
                if os.path.commonpath([base_abs, req_abs]) == base_abs:
                    os.makedirs(req_abs, exist_ok=True)
                    target_dir = req_abs
            except ValueError:
                pass

        subfolder = str(body.get("subfolder") or "").strip()
        if subfolder and target_dir and subfolder in ("Videos",):
            sub_path = os.path.join(target_dir, subfolder)
            if os.path.isdir(sub_path):
                target_dir = sub_path

        if not target_dir:
            self._send_error_json("Output folder is not configured", HTTPStatus.BAD_REQUEST)
            return

        resolved = os.path.abspath(target_dir)
        # Ensure we only open the configured output_base_dir or a subdirectory / registered course dir
        try:
            _open_folder_in_os(resolved)
            self._send_json({"ok": True, "path": resolved})
        except Exception as exc:
            self._send_error_json(f"Failed to open folder: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_sse(self) -> None:
        self.close_connection = True
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        ev_queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=256)
        engine = self.app_server.engine

        def _push_cb(event: dict[str, Any]) -> None:
            try:
                ev_queue.put_nowait(event)
            except queue.Full:
                try:
                    ev_queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    ev_queue.put_nowait(event)
                except queue.Full:
                    pass

        sub_token: Any = None
        use_queue: queue.Queue[Any] = ev_queue
        subscribed_callback = False

        if hasattr(engine, "subscribe"):
            try:
                # Support both subscribe() -> Queue and subscribe(callback) -> token/id
                sub_ret = engine.subscribe()
                if isinstance(sub_ret, queue.Queue):
                    use_queue = sub_ret
                    sub_token = sub_ret
                else:
                    sub_token = sub_ret
            except TypeError:
                sub_token = engine.subscribe(_push_cb)
                subscribed_callback = True

        try:
            # Send initial connected comment & snapshot immediately
            init_payload = {
                "type": "snapshot",
                "data": {
                    "online": self._get_online_status(),
                    "courses": _to_plain(self.app_server.db.list_courses()) if hasattr(self.app_server.db, "list_courses") else [],
                    "jobs": _to_plain(self.app_server.db.list_jobs()) if hasattr(self.app_server.db, "list_jobs") else [],
                },
            }
            self.wfile.write(f"data: {json.dumps(init_payload, ensure_ascii=False)}\n\n".encode("utf-8"))
            self.wfile.flush()

            last_ping = time.monotonic()
            while not self.app_server.shutdown_event.is_set():
                try:
                    item = use_queue.get(timeout=0.5)
                    msg = json.dumps(_to_plain(item), ensure_ascii=False)
                    self.wfile.write(f"data: {msg}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    last_ping = time.monotonic()
                except queue.Empty:
                    if time.monotonic() - last_ping >= 15.0:
                        self.wfile.write(b": heartbeat\n\n")
                        self.wfile.flush()
                        last_ping = time.monotonic()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            if hasattr(engine, "unsubscribe"):
                try:
                    if subscribed_callback:
                        engine.unsubscribe(sub_token if sub_token is not None else _push_cb)
                    elif sub_token is not None:
                        engine.unsubscribe(sub_token)
                except Exception:
                    pass


def create_server(
    engine: Any,
    config_manager: Any,
    db: Any,
    host: str = "127.0.0.1",
    port: int = 8765,
    ffmpeg_status_fn: Optional[Callable[[], dict[str, Any]]] = None,
) -> TranscriberHTTPServer:
    """Create a configured ThreadingHTTPServer (pass port=0 for ephemeral port)."""
    return TranscriberHTTPServer(
        (host, port),
        TranscriberRequestHandler,
        engine=engine,
        config_manager=config_manager,
        db=db,
        ffmpeg_status_fn=ffmpeg_status_fn,
    )


def run_server(
    host: str = "127.0.0.1",
    port: Optional[int] = None,
    open_browser: bool = True,
) -> None:
    """Initialize ConfigManager, Database, TranscriptionEngine and serve the Web UI."""
    from lecture_transcriber.config import ConfigManager, ensure_utf8_stdio
    from lecture_transcriber.database import Database
    from lecture_transcriber.engine import TranscriptionEngine

    ensure_utf8_stdio()
    config_manager = ConfigManager()
    cfg = config_manager.get() if hasattr(config_manager, "get") else config_manager.load()
    actual_port = port if port is not None else getattr(cfg, "port", 8765)

    db = Database()
    engine = TranscriptionEngine(config_manager, db)
    engine.start()

    server = create_server(engine, config_manager, db, host=host, port=actual_port)
    bound_host, bound_port = server.server_address[:2]
    url = f"http://{bound_host}:{bound_port}"
    print(f"Lecture Transcriber Web UI running at {url}")
    print("Press Ctrl+C to stop safely (active downloads can resume next launch).")

    if open_browser:
        threading.Timer(0.35, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever(poll_interval=0.4)
    except KeyboardInterrupt:
        print("\nShutting down gracefully...")
    finally:
        server.shutdown_event.set()
        server.server_close()
        if hasattr(engine, "stop"):
            engine.stop()
        if hasattr(db, "close"):
            db.close()
