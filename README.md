<div align="center">

# 🎙️ Gemini Verbatim Transcripts
### مُفرِّغ المحاضرات الذكي — Lightweight, Outage-Resilient Lecture Audio & Verbatim Transcriber

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-10B981.svg)](LICENSE)
[![CI Tests](https://github.com/Biexy/Gemini-Verbatim-Transcripts/actions/workflows/ci.yml/badge.svg)](https://github.com/Biexy/Gemini-Verbatim-Transcripts/actions/workflows/ci.yml)
[![Zero-Bloat Server](https://img.shields.io/badge/Web%20Server-Stdlib%20Only-6366F1)](lecture_transcriber/web/server.py)
[![Sources](https://img.shields.io/badge/Sources-YouTube%20%7C%20Drive%20%7C%20SharePoint-EF4444)](#supported-sources)
[![Complete Markdown](https://img.shields.io/badge/Output-Complete%20Markdown-8B5CF6)](#structured-markdown-output)

**Fast, ultra-lightweight, bandwidth-saving lecture transcriber engineered for slow or unstable internet connections.**  
Downloads audio-only streams from **YouTube**, **Google Drive**, and **Microsoft SharePoint / Stream**, survives disconnects/crashes with byte-level resume, transcribes verbatim with `[MM:SS]` timestamps via **Google Gemini AI** (optimized for Free Tier), and exports clean **Markdown** + a single combined **Complete Course Markdown** file.

*أداة خفيفة وفائقة الاعتمادية لتحميل صوت وفيديو المحاضرات من **YouTube** و **Google Drive** و **Microsoft SharePoint / Stream** وتفريغها حرفياً مع الطوابع الزمنية `[MM:SS]` باستخدام **Google Gemini**، مصممة خصيصاً للإنترنت البطيء والمتقطع وتوليد ملفات **Markdown** منظّمة وملف شامل موحّد لكل مادة.*

</div>

---

## ✨ Key Engineering Highlights

| Capability | How It Works | Real-World Benefit |
|---|---|---|
| **⚡ Ultra-Low Bandwidth (`eco` Mode)** | Prefers compact speech-clear audio-only streams (`<=64kbps` M4A/Opus) across YouTube clients (`default → android/ios → tv/web`), Google Drive smart transcoded streams, and SharePoint/Stream adaptive audio-only tracks before any video fallback. | **~84% bandwidth savings** (e.g., **10.0 MB** M4A audio instead of **63.8 MB** 360p MP4 per 30-min lecture) + direct upload skip when already compact. |
| **🔌 Outage & Crash Resilience** | SQLite **WAL** persistent state machine (`state.db`), HTTP `Range: bytes=<offset>-` resumption, `.part` resume, and a background network watchdog. | Survives Wi-Fi drops, ISP resets, or PC shutdowns — automatically pauses while offline and resumes from the exact byte upon reconnect. |
| **🧠 Free-Tier Multi-Model Failover** | Ordered quality-first Gemini chain (`gemini-3.6-flash → gemini-3-flash-preview → gemini-3.5-flash → gemini-3.8-flash → gemini-3.5-flash-lite → gemini-3.1-flash-lite`) with fast `503/504` failover & per-model `429` RPD skipping. | Maximizes free daily high-accuracy requests while keeping downloaded audio cached if quota runs out. |
| **🛡️ Truncation & Loop Guards** | Splits long lectures into **12-minute** FFmpeg chunks with automatic `[MM:SS]` offset stitching, validates `finish_reason != MAX_TOKENS` & **≥72% timestamp coverage**, and strips AI repetition loops. | Eliminates silent mid-lecture cutoffs, missing minutes, and infinite hallucination loops. |
| **🌍 Bilingual Technical & LaTeX Math Verbatim** | Dedicated prompt preserves **English technical terms** (`Embedded System`, `I2C`, `ADC`) and writes all math equations in standardized **LaTeX** (`$...$`), with an **offline LaTeX renderer** built into the Transcript Reader. | Clean, searchable, portable study notes for math, CS, engineering, and medical courses ready for any Markdown or AI workflow. |
| **🎬 Unified Task Modes & MP4 Quality** | Choose per-batch SQLite task modes (`transcribe`, `transcribe_video`, `video_only`) with independent `video_quality` (`480p` / `720p` / `best`) or trigger on-demand MP4 downloads into `<Course>/Videos/`. | Download once in `transcribe_video` mode (extracting audio locally without double-downloading), or stay in `eco` audio-only for daily transcription. |
| **🪶 Zero-Bloat Local Web UI + CLI** | Built on Python stdlib `ThreadingHTTPServer` + live **Server-Sent Events (SSE)** — zero Flask, FastAPI, Electron, or external CDN dependencies. | Boots in **<0.2s**, tiny RAM footprint, full Arabic RTL light/dark dashboard that works even while offline. |

---

## 🏗️ Architecture

```mermaid
flowchart LR
    UI["Web Dashboard (RTL + SSE)<br/>or Headless CLI"] --> ENG["TranscriptionEngine<br/>(SQLite WAL State + Network Watchdog)"]
    ENG --> S1["Stage 1 Pool (Download + Audio)<br/>3 Concurrent Workers"]
    S1 --> YT["YouTube Audio-Only / MP4<br/>(yt-dlp + 1MB Chunks + .part Resume)"]
    S1 --> GD["Google Drive Smart Saver<br/>(Virus-Confirm + HTTP Range 206 Resume)"]
    S1 --> SP["Microsoft SharePoint / Stream<br/>(Adaptive Audio-Only Eco + Cookies Support)"]
    YT --> FF["FFmpeg Processor<br/>(Direct Pass-Through or 32k/64k Mono + 12m Split)"]
    GD --> FF
    SP --> FF
    FF --> Q["Ready Queue"]
    Q --> S2["Stage 2 Pool (AI Transcription)<br/>Free-Tier Safe Worker"]
    S2 --> GEM["Gemini File API + Multi-Model Failover<br/>(MAX_TOKENS & 72% Coverage Guard)"]
    GEM --> POST["Post-Processor<br/>(Loop Removal + Timestamp Formatting)"]
    POST --> OUT["Auto-Saved Course Folder<br/>Per-Lecture .md + 000_Complete_Course.md"]
```

---

## 🚀 Quick Start

### ⚡ One-Command Install *(Recommended — Auto-installs Python, FFmpeg, isolated `.venv`, & Desktop Shortcut)*

**Windows (PowerShell):**
```powershell
irm https://raw.githubusercontent.com/Biexy/Gemini-Verbatim-Transcripts/main/install.ps1 | iex
```

**macOS / Linux:**
```bash
curl -fsSL https://raw.githubusercontent.com/Biexy/Gemini-Verbatim-Transcripts/main/install.sh | bash
```

> Works even without Git installed. Re-running the same command updates the app in-place while preserving your config & database.  
> After installing, launch anytime from any terminal by typing **`gv`** (or **`transcribe`** / **`gemini-transcribe`**) or using the **Desktop shortcut**!

---

### 🛠️ Manual Installation

#### 1. Prerequisites
- **Python 3.10+**
- **FFmpeg & FFprobe** installed and available in `PATH`:
  - Windows: `winget install Gyan.FFmpeg` (or `choco install ffmpeg`)
  - macOS: `brew install ffmpeg`
  - Ubuntu/Debian: `sudo apt install ffmpeg`
- **Google Gemini API Key** — free key from [Google AI Studio](https://aistudio.google.com/apikey)

#### 2. Install Minimal Dependencies
Only 3 lightweight packages (`yt-dlp`, `google-genai`, `requests`):

```bash
git clone https://github.com/Biexy/Gemini-Verbatim-Transcripts.git
cd Gemini-Verbatim-Transcripts
pip install -r requirements.txt
```

#### 3. Launch the Local Web Dashboard
- **Windows (1-Click)**: Double-click **`Launch_Transcriber.bat`**
- **Any OS (Terminal)**:
  ```bash
  python run.py
  ```
  Opens automatically at `http://127.0.0.1:8765`. Click **الإعدادات (Settings)** to paste your Gemini API key (or set the `GEMINI_API_KEY` environment variable) and pick your output directory.

#### 4. Headless CLI Mode
```bash
# Transcribe YouTube, Google Drive, and SharePoint / Stream links directly
python run.py --cli --course "Embedded_Systems" --mode eco \
  --urls "https://youtu.be/VIDEO_ID" "https://drive.google.com/file/d/FILE_ID/view" "https://org-my.sharepoint.com/:v:/g/personal/..."

# Read URLs from a text file (one URL per line) and also save lightweight MP3 copies
python run.py --cli --course "Embedded_Systems" --file links.txt --keep-audio

# Resume interrupted jobs safely after a crash or network outage
python run.py --cli --resume-only
```

---

## 🔗 Supported Sources

- **YouTube**: Standard videos (`watch?v=`), short links (`youtu.be/`), Shorts (`/shorts/`), Livestreams (`/live/`), and full Playlists (`playlist?list=`).
- **Google Drive**: Shared files (`/file/d/<ID>`, `open?id=`, `uc?id=`) of **any size** (automatic virus-scan warning bypass) and public shared **Folders** (`/drive/folders/<ID>` — automatically expanded into individual lectures).
  > Make sure Google Drive links are shared as **"Anyone with the link (Viewer)"**.
- **Microsoft SharePoint / Stream**: Public share links (`/:v:/g/...`) with adaptive audio-only `Eco` support for minimal bandwidth, plus `stream.aspx` / organization-authenticated recordings using an optional Netscape `cookies.txt` file configured in **Settings**.

---

## 🎚️ Bandwidth, Task Modes & Video Quality

### Audio Bandwidth Modes (`download_mode` / `--mode`)
Applies to audio-only transcription downloads (switchable from the header pill, Quick Controls, or CLI):

| Mode | Audio Download Strategy | FFmpeg / Upload Behavior |
|---|---|---|
| **`eco`** *(Default — أقصى توفير)* | Smallest clear speech audio (`<=64kbps` M4A/Opus) across YouTube, Drive smart transcoded streams, and SharePoint adaptive audio-only tracks. | Direct upload without re-encoding for small pure audio (`<=20MB`, `<=80kbps`); otherwise **32kbps mono MP3** (~14 MB/hr). |
| **`balanced`** *(متوازن)* | Audio-only up to `128kbps` across all clients before last-resort fallback. | Converts to **64kbps mono 16kHz MP3** (~28 MB/hr). |
| **`strict_audio`** *(صوت فقط صارم)* | Strictly audio-only — **never** falls back to MP4 video (fails clearly instead of burning data). | Same ultra-light upload optimization as `eco`. |

### Unified SQLite Task Modes (`task_mode`) & `video_quality`
- **`transcribe`** *(Default)*: Downloads speech-clear audio only and transcribes to Markdown.
- **`transcribe_video`**: Downloads the MP4 video once at the selected `video_quality` into `<Course>/Videos/`, then extracts audio locally via FFmpeg for transcription (zero double-downloading).
- **`video_only`**: Downloads the MP4 video directly into `<Course>/Videos/` with full pause, resume, and cancel support in SQLite.
- **`video_quality`** (`480p` / `720p` / `best`): Independent of audio saver mode — controls MP4 resolution for `transcribe_video`, `video_only`, and on-demand MP4 downloads.
- **Keep Audio Toggle (`--keep-audio` / Settings)**: Disabled by default to save disk space. When enabled, saves a clean merged MP3 of each lecture under `<Course_Folder>/audio/`.

---

## 📂 Structured Markdown Output

All transcripts are **saved automatically** to disk the moment each lecture finishes:

```text
Transcripts/
└── Embedded_Systems/
    ├── 000_Complete_Embedded_Systems.md              # Single combined course transcript with TOC
    ├── _Summary_Report.md                            # Live status & file index table
    ├── 001_Chapter1_PartA.md                         # Individual verbatim lecture with [MM:SS] timestamps
    ├── 002_Chapter1_PartB.md
    ├── Videos/                                       # Saved MP4 lectures (for video modes / on-demand MP4)
    └── audio/                                        # Optional lightweight MP3s (when Keep Audio is enabled)
```

---

## 🌐 Local REST & SSE API

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/` | Self-contained RTL Web UI (`index.html`) |
| `GET` | `/api/state` | Full snapshot: masked config (including `cookies_file` & `video_quality`), courses, jobs, stats, online & FFmpeg status |
| `GET` | `/api/events` | Real-time **Server-Sent Events (SSE)** stream (`snapshot`, `job_update`, `video_download`, `online`, `offline`, `log`) |
| `POST` | `/api/enqueue` | Expand & enqueue URLs `{ "course_name": "...", "urls_text": "...", "task_mode": "transcribe|transcribe_video|video_only" }` |
| `POST` | `/api/jobs/<id>/(pause\|resume\|retry\|cancel)` | Per-job control (pause preserves `.part` & prepared chunks) |
| `DELETE` | `/api/jobs/<id>` | Cancel, clean temp artifacts, and remove job |
| `POST` | `/api/pause_all` / `/api/resume_all` | Global queue pause & resume |
| `GET` | `/api/jobs/<id>/transcript` | Fetch saved Markdown transcript for preview/copy |
| `GET` | `/api/courses/<id>/complete` | Fetch the combined course Markdown file (`000_Complete_<Course>.md`) |
| `POST` | `/api/jobs/<id>/download_video` | Trigger or open an on-demand MP4 video download for a lecture |
| `POST` | `/api/settings` | Update API key, models order, `download_mode`, `video_quality`, `keep_audio`, `cookies_file`, workers, bitrate, proxy |
| `POST` | `/api/open_folder` | Open output directory (or `<Course>/Videos`) in OS file explorer |

---

## 🧪 Running the Test Suite

Unit & integration tests cover SQLite WAL concurrency & crash recovery, HTTP Range 206 mid-stream cut resumption with SHA-256 verification, SharePoint / Stream detection & downloads, FFmpeg conversion & chunking, `MAX_TOKENS` & 72% timestamp coverage failover, hallucination loop removal, REST/SSE endpoints, and CLI entrypoints:

```bash
python -m unittest discover -s lecture_transcriber/tests -v
```

---

## 📄 License

Released under the [MIT License](LICENSE).
