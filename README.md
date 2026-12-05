<div align="center">

<img src="logo.ico" alt="StudyNotes Logo" width="120" />

# StudyNotes — Automatic Lecture Recording, Transcription & Summarization

**A lightweight Windows desktop app that records system audio (online lectures, meetings, Zoom, Teams), transcribes speech with Whisper & Gemini, and generates structured, lecturer-style Markdown notes with rendered math equations — all with zero manual effort.**

[![Version](https://img.shields.io/badge/version-1.8.4-blue)](../../releases/latest)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Tkinter](https://img.shields.io/badge/GUI-Tkinter-4c4ddc?logo=python&logoColor=white)](https://docs.python.org/3/library/tkinter.html)
[![Gemini](https://img.shields.io/badge/AI-Gemini-8E75B2?logo=googlegemini&logoColor=white)](https://ai.google.dev/)
[![Groq](https://img.shields.io/badge/AI-Groq-F55036?logo=groq&logoColor=white)](https://groq.com/)
[![NVIDIA](https://img.shields.io/badge/AI-NVIDIA-76B900?logo=nvidia&logoColor=white)](https://www.nvidia.com/)

</div>

---

## What does this project do?

- **Zero-loss system audio recording:** Records internal system audio while a lecture or meeting is playing — automatically partitioned every 30 minutes to prevent oversized files and corrupted streams.
- **Background Opus compression:** Every finished chunk is immediately compressed to high-efficiency **Opus** via `ffmpeg` in the background, saving disk space with zero downtime or recording pauses.
- **Multi-provider AI transcription:** One-click transcription leveraging **Groq Whisper** (`whisper-large-v3`) as the ultra-fast primary engine, with **Google Gemini** as an automatic fallback.
- **Subject-aware AI notes:** Transcripts are transformed into structured, lecturer-style Markdown notes tailored to specific domains (Computer Science, Engineering, Medicine, Law, Business, Languages, Math/Science, Humanities).
- **Hierarchical consolidation:** Long lectures are processed chunk-by-chunk and merged hierarchically in small batches using dedicated consolidation prompts, eliminating the "Lost in the Middle" context degradation problem.
- **In-app math rendering:** LaTeX equations (`$...$` and `$$...$$`) are parsed and rendered directly inside the built-in HTML viewer using headless matplotlib mathtext.
- **Headless PDF export:** Exports notes to publication-ready PDFs (featuring right-to-left Arabic formatting, Pygments syntax highlighting, callout boxes, and equations) using the user's existing local browser (Edge or Chrome) without heavy third-party PDF dependencies.
- **Cloud-managed dynamic AI routing:** Model priority orders, circuit breaker parameters, and fallbacks are fetched dynamically from `model_config.json` without requiring app updates.
- **Full state tracking & undo:** Audio parts, transcripts, and notes are tracked per-lecture with status badges (`متسجل بس`, `متفرغ`, `متفرغ ومتشرّح`) and multi-level undo support.

---

## Features

| Feature | Detail |
|---|---|
| 🎙️ **System Audio Recording** | Native WASAPI Loopback capture with automatic 30-minute chunking, pause/resume, and live title bar status |
| 🗜️ **Automatic Compression** | Asynchronous background FLAC $\to$ Opus transcoding (24 kbps) with zero capture interruptions |
| 📝 **Multi-Provider STT** | Groq (`whisper-large-v3` / `turbo`) as primary, falling back to Google Gemini File API |
| 🧠 **Subject-Aware Summarization** | 8 tailored subject profiles (CS, Engineering, Medicine, Law, Business, Languages, Science, Humanities) |
| 🔀 **Hierarchical Merging** | Partial chunk notes are consolidated in batches of 4, preserving granular detail across multi-hour sessions |
| 📄 **Native PDF Export** | One-click headless browser PDF generation with full RTL Arabic, Monokai code highlighting, and vector math |
| 🌐 **Remote Model Config** | Dynamic model ordering and circuit breaker tuning fetched via GitHub with local cache and hardcoded safety nets |
| 🛡️ **Circuit Breaker & Backoff** | Exponential backoff, OTPM token limit detection, and automatic model failover |
| ➗ **LaTeX Math Rendering** | Converts inline and display LaTeX equations into transparent Base64 PNGs |
| 🗂️ **State Management & Undo** | Tracks audio-to-text byte ranges per chunk, supporting multi-step notes rollback |
| 🧹 **Selective Cleanup** | Granular deletion of audio, raw transcripts, or notes with confirmation guards |
| 📦 **Windows Installer** | Packaged as a clean, portable installer via PyInstaller and Inno Setup |

---

## System Architecture

<div align="center">

### End-to-End Processing Pipeline

![StudyNotes Processing Pipeline](assets/logos/pipeline.svg)

<br/>

### High-Level Component Architecture

![StudyNotes System Architecture](assets/logos/architecture.svg)

</div>

---

### End-to-End Data Flow Sequence

The complete lifecycle of a lecture—from live system sound to rendered study notes—follows this continuous pipeline:

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant GUI as gui_app.py (UI)
    participant Audio as Audio Capture Engine
    participant Disk as Local File System
    participant State as state_manager.py
    participant STT as process_lecture (STT)
    participant LLM as process_lecture (Summarizer)
    participant Cloud as Cloud APIs (Groq/Gemini/NVIDIA)
    participant Render as math_render & pdf_export

    User->>GUI: Click "▶ ابدأ التسجيل"
    GUI->>Audio: Start WASAPI Loopback capture thread
    loop Every 1 second
        Audio->>Audio: Buffer 16,000 float32 frames
        Audio->>Disk: Stream to Sound_Recorded/{lecture}__Part01.flac
    end
    Note over Audio,Disk: At 30 Mins OR User Clicks "Stop"
    Audio->>Disk: Close FLAC & launch FFmpeg (libopus 24k)
    Disk->>Disk: Output Sound_Recorded/{lecture}__Part01.opus

    User->>GUI: Click "فرّغ + لخّص" (Transcribe & Summarize)
    GUI->>State: Read {lecture}.json (Check transcribed_files)
    State-->>GUI: Pending audio chunks list
    GUI->>STT: transcribe_files(pending_chunks)
    loop For each audio chunk
        STT->>Cloud: Send audio chunk (Groq Whisper / Gemini)
        Cloud-->>STT: Return literal Arabic transcription
        STT->>Disk: Append with timestamp to Transcript/{lecture}.txt
        STT->>State: Record character offsets in transcript_ranges
    end

    GUI->>LLM: summarize_new_part(full_text)
    LLM->>LLM: Partition text into sentences (chunk_text <= 15,000 chars)
    loop For each text chunk
        LLM->>Cloud: Request study notes (build_explain_prompt + carry-over context)
        Cloud-->>LLM: Return structured Markdown notes
    end
    LLM->>LLM: Hierarchical Merge (_hierarchical_merge in batches of 4)
    LLM->>Disk: Append formatted section to Markdown/{lecture}.md
    LLM->>State: Update summarized_chars & push to _undo_stack

    User->>GUI: Open Lecture / Click "تصدير PDF"
    GUI->>Render: Parse Markdown + Render LaTeX ($...$) via Matplotlib
    Render->>Render: Convert LaTeX to transparent Base64 PNGs
    Render->>GUI: Display inside TkinterWeb HtmlFrame
    opt If Export to PDF clicked
        Render->>Disk: Launch Edge/Chrome (--headless --print-to-pdf)
        Disk-->>User: Output publication-grade {lecture}.pdf
    end
```

---

### Core Subsystem Architecture & Engineering Highlights

#### 1. Audio Ingestion & Asynchronous Compression (`record_session.py` & `gui_app.py`)
- **Native WASAPI Loopback:** Directly samples Windows audio endpoints without physical or virtual microphones (16,000 Hz, 1 channel, 32-bit float).
- **Zero-Downtime Chunking:** Automatically partitions active recordings every **30 minutes** (`CHUNK_MINUTES = 30`), ensuring multi-hour sessions remain memory-safe and recoverable against crashes.
- **Background Opus Transcoding:** Launches detached FFmpeg workers converting uncompressed FLAC to ultra-compact Opus (`libopus`, 24 kbps, 16 kHz), achieving **~85% file size reduction** without interrupting ongoing capture.

#### 2. Atomic State Management & Storage Engine (`state_manager.py`)
- **Power-Loss Resilient Atomic Writes:** State files are written to `.json.tmp`, flushed, synchronized via `os.fsync()`, and atomically swapped via `os.replace()`, preventing half-written corrupted states during sudden power loss.
- **Granular Character Range Offsets:** Maps each audio chunk to exact character boundaries within the master transcript (`transcript_ranges: {"Part 01.opus": [start, end]}`), enabling surgical single-part deletions.
- **Multi-Level State Rollback:** Maintains an in-session `_undo_stack` allowing users to revert the latest summarization operation without touching underlying audio or transcripts.

#### 3. Dynamic Remote Routing & Circuit Breaker (`remote_config.py`)
- **3-Tier Configuration Hierarchy:** Model chains, active priorities, and tuning limits are loaded through a robust fallback chain:
  $$\text{Remote JSON (GitHub HTTPS)} \longrightarrow \text{Local Cache (.state/)} \longrightarrow \text{Hardcoded Fallbacks}$$
- **Self-Healing Circuit Breaker:** Monitors consecutive provider failures; upon 2 consecutive failures, trips the model into an exponential cooldown (`90s` up to `600s`) before testing recovery.
- **Structural OTPM Detection:** Identifies unrecoverable Output Tokens Per Minute exhaustion (e.g. Qwen 27B payload limits) and skips futile retries to immediately route to higher-capacity fallback models.

#### 4. Domain Prompt Engine & Hierarchical Consolidation (`prompts.py` & `process_lecture.py`)
- **8 Specialized Subject Profiles:** Dynamically tailors summarization rules for Computer Science, Engineering, Medicine, Law, Business, Languages, Mathematics/Science, and Humanities.
- **Context Carry-Over:** Injects the trailing ~220 characters of prior chunk summaries into subsequent chunk prompts, eliminating redundant definitions and ensuring thematic continuity.
- **Hierarchical Batch Merging:** Consolidates partial summaries in batches of 4 (`MERGE_BATCH_SIZE = 4`) using dedicated consolidation prompts (`CONSOLIDATION_PROMPT`), overcoming LLM "Lost in the Middle" attention degradation.

#### 5. Headless LaTeX Rendering & PDF Export (`math_render.py` & `pdf_export.py`)
- **Transparent Math PNG Synthesis:** Parses inline (`$...$`) and display (`$$...$$`) LaTeX equations, converting them into transparent Base64 PNGs via headless `matplotlib.pyplot` in `Agg` mode.
- **Browser-Powered Headless PDF Export:** Discovers native Microsoft Edge or Google Chrome binaries, executing a detached print process (`--headless=new --print-to-pdf`) with full right-to-left Arabic layout, Monokai syntax highlighting, and callout boxes.

---

### Concurrency & Threading Model

StudyNotes coordinates background tasks through dedicated daemon threads to prevent any UI freezing on the main Tkinter thread:

| Thread Worker | Target Function | Lifecycle | Communication Mechanism |
| :--- | :--- | :--- | :--- |
| **Main GUI Thread** | `StudyApp.mainloop` | App Lifetime | Native Tkinter Event Loop & Dispatcher |
| **Capture Worker** | `_capture_loop` | Active Recording | Streams audio frames into thread-safe `audio_queue` |
| **Chunk Writer** | `_write_loop` | Active Recording | Consumes `audio_queue` and writes FLAC to disk |
| **FFmpeg Transcoder** | `_compress_chunk_background` | Per 30-min chunk / on stop | Spawns FFmpeg CLI, dispatches completion via `root.after` |
| **AI Processor** | `_process_worker` | Transcription / Summarization | Executes network STT & LLM calls, streams logs via `root.after` |
| **PDF Exporter** | `_export_pdf.worker` | PDF Generation | Runs headless browser subprocess, alerts UI on completion |
| **Config Refresher** | `remote_config.refresh` | App launch & settings changes | Fetches remote models asynchronously without blocking UI |

---

## Releases & Changelog

Newest first. Releases with pre-built binaries are available on the [Releases](../../releases) page.

### v1.8.4 — 2026-12-01

#### New
- **User Identity Onboarding:** Added a `Your Name` field to the First-Run Setup wizard (`first_run_setup.py`) and a lightweight quick-setup prompt (`_UserIdentityDialog`) for existing users upgrading from older versions, storing `USER_NAME` and an auto-generated unique `USER_ID` (UUID) in `.env`.
- **Silent Active-User Registration:** Added non-blocking background registration (`evaluation.register_user_async`) to upsert `user_id`, `user_name`, `app_version`, and `last_seen_at` to Supabase with a 45-second request timeout and up to 3 silent retries (60 seconds apart) to accommodate sleeping free-tier instances.

#### Security & Reliability Hardening
- **Cryptographic SHA-256 Update Verification:** Hardened `updater.py` with mandatory SHA-256 integrity checks against `version.json`. If a downloaded installer binary does not match its expected checksum, the file is instantly deleted and aborted before execution, guarding against corrupted or manipulated updates.
- **Session-Isolated Recording Lifecycle & Error Safeguards:** Refactored recording start/stop concurrency in `gui_app.py` to allocate an isolated `stop_flag` and bounded `audio_queue(maxsize=120)` per recording session, explicitly track and join both `_capture_thread` and `_write_thread` before re-enabling recording controls, and immediately abort capture with a user-facing error if disk writes fail.
- **Reserved System Name Protection:** Added `is_reserved_lecture_name()` in `state_manager.py` and enforced validation across lecture/meeting creation, renaming, and state access (`pending_feedback`, `remote_config_cache` — case-insensitive), preventing internal queues or caches from being overwritten.
- **Guaranteed Transcript & Notes Disk Persistence:** Added `flush()` and `os.fsync()` to `transcribe_files()` and `summarize_new_part()` before updating session state or deleting original audio chunks, preventing data loss on abrupt shutdowns.
- **Exact Text Offset Checkpointing:** Replaced approximate character counting in `summarize_new_part()` with `chunk_text_with_offsets()`, tracking exact `[start, end)` indices inside the source transcript so interrupted summaries resume with zero duplication or skipped text.
- **Isolated MouseWheel Event Binding:** Refactored `<MouseWheel>` canvas event handlers in `first_run_setup.py` using localized `<Enter>` / `<Leave>` bindings and `<Destroy>` listeners, eliminating global `bind_all` leaks that could trigger exceptions across destroyed canvas windows.
- **Crash-Resilient State Backup & Automatic Recovery:** Upgraded `state_manager.py` to maintain a `.json.bak` shadow backup on every atomic save. When loading a corrupted or interrupted state file, the engine now automatically archives the broken file into `_corrupted_state_backup/` and transparently recovers from `.bak`, preventing irreversible loss of session history.
- **Thread-Isolated Cancellation & Sequential Safety:** Fixed processing concurrency in `gui_app.py` by actively tracking the processing thread (`self._processing_thread`). Prevents starting new transcription or summarization tasks while a previous cancelled background worker is finalizing its exit, avoiding thread collisions and stale state writes.

---

### v1.8.3 — 2026-11-23

#### New
- **Visual Session Differentiation & Categorization:** Added clear visual distinction across the app for Lectures (📚) vs. Meetings (👥) in the session selector dropdown and a dedicated colored badge next to the session controls.
- **Fast Session Filter Chips:** Introduced interactive top filter chips (`الكل`, `📚 المحاضرات`, `👥 الاجتماعات`) with live session counters, enabling instant narrowing of large session lists without modifying or closing the active session.
- **Automated Self-Healing Audio Repair:** When the application or host system closes abruptly while recording is active (leaving unfinalised FLAC files with unwritten headers and `duration N/A`), the engine now automatically detects the corrupt header, reconstructs the audio stream into a valid Opus chunk via FFmpeg, updates state duration safely, and moves the raw broken file to `_corrupted_backup/` — completely transparent to the user without manual terminal commands.

#### Improved
- **Instantaneous Job Cancellation & UX Redesign:** The processing cancellation flow no longer stalls waiting for pending network API requests or chunk pauses. Cancellation checks now poll responsively every 0.1s, immediately halting ongoing transcription and summarization tasks. Redesigned the cancel button with prominent visual styling, explicit confirmation dialog, and immediate `"⏳ جاري الإلغاء..."` state feedback.
- **Recording Flush Safeguard:** Integrated periodic stream flushing (`f.flush()`) inside audio capture write loops (`gui_app.py` and `record_session.py`), ensuring newly recorded frames are continuously committed to disk.

#### Fixed
- **Clean Lecture Name Tracking:** Fixed lecture name comparisons during rename and delete workers (`_rename_lecture_worker` and `_delete_lecture_worker`) by properly stripping visual session icons before state lookups.
- **Corrupted Audio Tooltip Guidance:** Updated chunk list tooltip for irrecoverable files to provide clear and reassuring guidance instead of prompting users to manually invoke CLI `ffmpeg` commands.

---

### v1.8.2 — 2026-11-11

#### Fixed

- **Crash on corrupted state file:** Fixed an app crash when opening lectures whose state file contained a non-dict root value (e.g. a JSON list). The file is now safely treated as corrupted and silently reset to defaults, instead of throwing an `AttributeError`.
- **Pending feedback queue appearing as a lecture:** The offline feedback queue (`pending_feedback.json`) and the remote config cache (`remote_config_cache.json`) are now explicitly excluded from the lecture list and are protected from accidental deletion.
- **Lectures incorrectly marked as corrupted during compression:** Chunks being compressed in the background (`.opus` file not yet finalised) no longer appear as broken — the app now falls back to the sibling `.flac` file's duration as a reliable indicator that compression is still in progress.
- **Transcription/summarization getting stuck on unstable connections:** Added a hard 120-second HTTP-level timeout (`_HTTP_CLIENT_TIMEOUT_SEC`) to Gemini, Groq, and NVIDIA clients so a silently stalled connection always fails fast, freeing the background thread instead of leaving it blocked forever.
- **Feedback logs including Windows username:** Event logs are now sanitised with `_sanitize_log()` before being attached to any feedback submission, replacing the real Windows account name with the placeholder `<user>`.
- **Slow NVIDIA API key verification during first-run setup:** The validation probe now calls `client.models.list()` (a lightweight auth check) instead of a full chat completion, making the first-run wizard noticeably faster.
- **Filename conflict when re-downloading an update:** The installer is now downloaded to a versioned temporary filename (e.g. `StudyNotes_Update_Setup_1.8.2.exe.tmp`) and atomically renamed only after a fully successful download, eliminating conflicts with leftover partial files from previous failed attempts.
- **Part-number collision after deleting lecture audio:** `_next_part_number()` now also consults `state["transcribed_files"]` (the historical list of already-transcribed chunks), so recording a lecture again after its audio was deleted can never silently re-use a part number that was already processed.
- **Lecture audio invisible when name contains square brackets:** Replaced all `RECORD_FOLDER.glob(f"{lecture}__*")` calls with `iterdir()` + `startswith/endswith` comparisons, preventing `pathlib` from interpreting `[` and `]` in lecture names as glob character-class patterns.
- **Factual correction mode defaulting to off:** `enable_corrections` now falls back to `True` (matching the documented default) instead of `False`, ensuring correction markup is active out of the box even for older or incompletely migrated lecture sessions.
- **Remote config cache writing to the wrong location:** `remote_config.py` now imports `STATE_FOLDER` (the user data directory) instead of `BASE_DIR` (the installation directory), preventing `PermissionError` failures when the app is installed in a protected folder such as `Program Files`.
- **Atomic audio compression and update downloads:** Both `compress_to_opus()` and `download_installer()` now write to a `.tmp` intermediate file and perform an atomic `os.replace()` only after the operation fully succeeds. An interrupted compression or download can no longer leave a corrupt or partial file at the final path.

---

### v1.8.1 — 2026-11-03

#### Fixed
- **Domain Extra Toggles Now Active:** Fixed a disconnect where selected subject options (`lecture_extra1/2/3`) — such as exact code extraction, interview question spotting, full mathematical derivations, clinical differential diagnosis, and legal exceptions — were saved in settings but never passed to the AI summarization prompt.
- **Factual Correction Mode Default:** Resolved a configuration mismatch where factual error corrections (`🔧`) were turned off by default despite release specifications, ensuring it is now properly enabled out of the box.
- **Atomic State Persistence:** Implemented safe atomic writes (`.json.tmp` + `os.fsync` + `os.replace`) and corrupted JSON recovery in `state_manager.py` to prevent session loss or app crashes during sudden system power downs.
- **Gemini Cloud Storage Leak:** Added guaranteed file cleanup (`client.files.delete`) in a `finally` block after Gemini audio transcription, preventing account-level 20GB quota exhaustion over time.
- **Oversized Unpunctuated Chunking:** Transcripts of rapid or continuous speech without punctuation marks are now dynamically partitioned (`_split_oversized_sentence`) at whitespace boundaries before reaching payload limits.

---

### v1.8.0 — 2026-11-02

#### New
- **Subject-Tailored Notes:** Added 8 specialized academic subject profiles (Programming/CS, Engineering, Medicine, Law, Business, Languages, Math/Science, Humanities & History) adapting terminology, structure, and formatting.
- **Domain Extra Toggles:** Configurable per-subject extraction options (e.g., exact code blocks, interview questions, clinical red-flag warnings, legal exceptions, derivation steps).
- **Automatic Lecture Recap:** Appends a consolidated end-of-lecture executive recap once all segments are summarized.
- **Remote Model Configuration (`remote_config.py`):** Model chains and fallback priorities can now be updated remotely via `model_config.json` on GitHub without re-releasing the application.
- **Dynamic Model Settings Dialog:** Visualized fallback chains using color-coded, numbered pill chips with instant status updates.
- **Subject-Aware Meeting Consolidation:** Applied subject-aware heuristics to meeting minutes and action-item merges.

#### Improved
- **Fast Failover on Structural OTPM:** Recognizes Output Tokens Per Minute exhaustion (e.g. Qwen 27B on Groq) and advances immediately to higher-capacity models without wasting time on futile retries.
- **Smart Manual Selection Routing:** If a manually chosen model fails, the system tries other models from the same provider first before jumping to a different vendor.
- **Responsive Cancellation:** Job cancellation (`threading.Event`) halts processing immediately at any sub-stage and checkpoints finished work instead of discarding it.
- **Model Roster Update:** Deprecated retired models and introduced newer Gemini 3.8/3.7 and Groq configurations.

#### Fixed
- App crashing on session creation due to invalid color palette lookup.
- UI dialog layout defects: off-center meeting cards, shrinking buttons under custom subjects, and clipped action buttons.
- Emoji rendering fallback issues on older Windows font configurations.
- Bidirectional text scrambling when mixing Arabic and English titles in dialog headers.
- Orphaned lecture entries remaining visible in lists after manual file deletions.
- Progress bar displaying confusing `0` values after skipping previously transcribed parts.
- Audio segment indexing collisions when re-recording after deleting previous audio files.
- Memory and storage quota build-up on cloud provider accounts during long-running sessions.

---

### v1.7.0 — 2026-10-08

- Fixed audio chunks occasionally yielding shorter durations after Opus compression.
- Eliminated black console windows flashing during background FFmpeg transcoding.
- Simplified update installation flow by launching Inno Setup with direct user prompts.
- Resolved launcher startup failures on non-standard Windows locales.

---

### v1.6.0 — 2026-09-29

- Fixed API keys failing to persist across application restarts.
- Resolved intermittent PDF export failures on clean Windows installations.
- Optimized bundle size by stripping unused binary dependencies from PyInstaller.
- Corrected application icon rendering in the Windows "Installed Apps" control panel.
- Enabled custom directory selection during the setup wizard.

---

### v1.5.0 — 2026-09-24

- **PDF Export Lock Fix:** Resolved `WinError 32` when cleaning up temporary browser profiles by implementing graceful retry loops while Chromium sub-processes release locks.

---

### v1.4.0 — 2026-09-24

- **In-App Feedback System:** Integrated modal rating window with offline JSON queueing (`evaluation.py`) powered by Supabase REST endpoints.
- **Hierarchical Consolidation:** Introduced small-batch merging (`MERGE_BATCH_SIZE = 4`) to prevent context loss during long 10+ chunk lectures.
- **Dedicated Consolidation Prompts:** Separated initial summarization prompts from consolidation logic into `prompts.py`.

---

### v1.3.0 — 2026-09-03

- **Subject-Aware Prompts:** Added preliminary domain selection for academic lectures.
- **NVIDIA NIM Integration:** Added NVIDIA Nemotron models as an optional third-tier summarization provider.
- **First-Run Wizard:** Interactive onboarding dialog with real-time API key verification.
- **Adaptive Chunk Splitting:** Oversized text blocks automatically bisect and retry upon provider payload rejection.

---

### v1.2.0 — 2026-08-28

- **Sequential Part Numbering:** Enforced `__Part 01`, `__Part 02` naming schema across session pauses.
- **Live Title Indicator:** Reflects active recording and pause status directly in the taskbar.
- **Markdown Fenced Blocks:** Guaranteed proper syntax fences for all technical code snippets.

---

### v1.1.0 — 2026-08-25

- Fixed mixed-language Arabic/English text reversing inside log widgets using Unicode Bidi Isolates.
- Added live pause/resume capability during recording sessions.
- Added disk space safety checks before initiating recording.

---

### v1.0.0 — 2026-08-23

- Initial release: WASAPI Loopback recording, Opus transcoding, Groq/Gemini transcription, Markdown generation, and LaTeX math rendering.

---

## Project Structure

```text
.
├── assets/
│   └── logos/                 # App logos, diagrams & UI icons
├── system/
│   ├── gui_app.py             # Main Tkinter GUI application & event controller
│   ├── process_lecture.py     # AI pipeline (STT, summarization, chunking, circuit breaker)
│   ├── remote_config.py       # Dynamic remote model config, local cache & fallback chains
│   ├── prompts.py             # Academic subject prompts, meeting profiles & consolidation prompts
│   ├── state_manager.py       # File hierarchy, lecture locks & state tracker (.state/*.json)
│   ├── math_render.py         # Matplotlib headless LaTeX ($...$) to Base64 PNG renderer
│   ├── pdf_export.py          # Headless Edge/Chrome PDF printer (RTL Arabic + CSS)
│   ├── record_session.py      # WASAPI loopback audio recorder (also launchable as CLI)
│   ├── first_run_setup.py     # Onboarding setup wizard & API key validation dialogs
│   ├── updater.py             # Auto-update checker & installer launcher
│   ├── evaluation.py          # In-app user feedback dialog & Supabase offline queue
│   ├── manage_config.py       # API key & directory settings helpers
│   └── manage_config_gui.py   # Settings dialog (GUI wrapper for manage_config)
├── .env.example               # Template for API keys and directory configuration
├── .gitignore                 # Excludes local state, audio, notes & secrets
├── LICENSE                    # Project license
├── README.md                  # Documentation & changelog
├── logo.ico                   # Windows application icon
├── model_config.json          # Master remote model priority & tuning configuration
├── requirements.txt           # Python dependency specifications
└── version.json               # Current version, SHA-256 & download URL (read by auto-updater)
```

> **Runtime Directories:** When running, StudyNotes automatically manages data inside `%LOCALAPPDATA%\StudyNotes\` (or next to the script in portable mode):
> - `Sound_Recorded/`: Stores `.flac` and compressed `.opus` audio segments.
> - `Transcript/`: Accumulative verbatim transcript backups (`.txt`).
> - `Markdown/`: Formatted lecture study notes (`.md`).
> - `.state/`: JSON session state, range offsets, and cached configurations.

---

## Requirements

- **Operating System:** Windows 10 or Windows 11 (64-bit recommended).
- **Python:** Version 3.11 or higher.
- **FFmpeg:** Optional but highly recommended. Enables background Opus compression and self-healing audio repair. If omitted, recordings remain as uncompressed FLAC.
- **Web Browser:** Microsoft Edge (pre-installed on Windows 10/11) or Google Chrome (required only for PDF export).
- **API Keys (At least one required):**
  - [Google Gemini API Key](https://ai.google.dev/) (`GEMINI_API_KEY`)
  - [Groq Cloud API Key](https://console.groq.com/) (`GROQ_API_KEY`)
  - [NVIDIA NIM API Key](https://build.nvidia.com/) (Optional: `NVIDIA_API_KEY`)

---

## Installation & Setup

### 1. Clone the Repository

```bash
git clone https://github.com/Eyad-Elghonemy/StudyNotes.git
cd StudyNotes
```

### 2. Create and Activate a Virtual Environment

```bash
python -m venv venv
venv\Scripts\activate
```

### 3. Install Dependencies

```bash
pip install -r requirements.txt
```

### 4. Install FFmpeg (Recommended)

FFmpeg enables automatic background Opus compression (reducing audio file sizes significantly). Windows 10/11 users can install it with one command:

```powershell
winget install -e --id Gyan.FFmpeg
```

> **Note:** Pre-built releases (`StudyNotes_Setup.exe`) already bundle `ffmpeg.exe`, so end users using the installer do not need to run this step.

### 5. Configure API Keys

Copy the sample environment file:

```bash
copy .env.example .env
```

Edit `.env` with your API keys:

```env
GEMINI_API_KEY=your_gemini_api_key_here
GROQ_API_KEY=your_groq_api_key_here
NVIDIA_API_KEY=your_nvidia_api_key_here

# Optional: custom base storage directory (defaults to %LOCALAPPDATA%\StudyNotes)
STUDYNOTES_DIR=

# Auto-populated on first launch
USER_NAME=
USER_ID=
```

> **Tip:** You can leave `.env` empty and launch the app directly. The built-in **First-Run Wizard** will automatically prompt for keys, test their validity with low-overhead ping requests, and save them securely.

---

## Running the Application

### Graphical Interface (Recommended)

```bash
python system/gui_app.py
```

### Standalone CLI Audio Recorder

```bash
python system/record_session.py
```

### Headless Batch Processing for a Specific Lecture

```bash
python system/process_lecture.py "Lecture_Name"
```

---

## Privacy & Security Considerations

- **Excluded from Version Control:** `.env`, `.state/`, and all recording/notes directories are excluded via `.gitignore` to prevent leaking private audio or API secrets.
- **Third-Party AI Processing:** Audio and transcript segments are transmitted over encrypted TLS connections to Google Gemini, Groq, and NVIDIA APIs in accordance with user selection.
- **Local Data Retention:** All audio recordings, transcripts, and Markdown notes reside exclusively on the user's local disk under `%LOCALAPPDATA%\StudyNotes`. Uninstalling the software leaves user notes completely intact.

---

<div align="center">
<sub>StudyNotes · Engineered with Python, Tkinter, Groq, Gemini &amp; NVIDIA</sub>
</div>
