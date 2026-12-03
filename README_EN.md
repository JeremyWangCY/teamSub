<p align="center">
  <img src="./docs/readme/hero-en.svg" width="100%" alt="TeamSub — reads the live captions Teams and Feishu already render on screen, and translates them as you go">
</p>

<p align="center">
  <strong>English</strong> · <a href="./README.md">简体中文</a>
  &nbsp;&nbsp;|&nbsp;&nbsp;
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-4263EB" alt="Windows 10/11 x64">
  <img src="https://img.shields.io/badge/python-3.12-2B4FA3" alt="Python 3.12">
  <img src="https://img.shields.io/badge/version-0.3.0-25804A" alt="v0.3.0">
  <img src="https://img.shields.io/badge/license-MIT-60636A" alt="MIT">
</p>

Reads the live captions Teams and Feishu **already render on screen** through Windows UI Automation — no screenshots, no OCR, no changes to the meeting client itself. Captions are searchable, filterable by speaker, translatable into 13 languages against a meeting topic, and exportable as Markdown or bilingual SRT.

<p align="center">
  <img src="./docs/readme/section-01-en.svg" width="100%" alt="01 · Install">
</p>

Download `TeamSub-Setup-<version>.exe` from [Releases](https://github.com/JeremyWangCY/teamSub/releases/latest). No Python, no admin rights. It installs to `%USERPROFILE%\Apps\TeamSub`, and your settings and meeting records survive upgrades and uninstalls.

Running from source needs Python 3.12 and Tkinter:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\start.bat
```

<p align="center">
  <img src="./docs/readme/section-02-en.svg" width="100%" alt="02 · How it reads">
</p>

<p align="center">
  <img src="./docs/readme/pipeline-en.svg" width="100%" alt="Capture path: the meeting client renders captions → the accessibility tree is read → fragments merge and translate → the floating caption bar and meeting history">
</p>

Three steps: turn on live captions in the meeting client (Teams: More → Language and speech → Turn on live captions), launch TeamSub and pick the meeting mode, then fill in engine, endpoint, model, and key under **Settings → Service** if you want translation.

| Stage | Behaviour |
|---|---|
| **Reading** | Walks the accessibility tree for the caption structure and participant list, separating speaker from body text; latency is usually under a second |
| **Fragment merging** | Same speaker + short gap + previous line without terminal punctuation folds a continuation into one entry; rewrites replace in place |
| **Floating bar** | A frameless rounded window you can drag and resize; it takes over when the main window is minimised, keeps the last 40 entries, and older lines fade without yanking you back down |
| **Line breaking** | Chinese line-breaking rules: no punctuation at line start, no splitting Latin words |
| **Empty states** | Distinguishes "waiting for captions" (with the path to enable them), "cleared", and "no matching captions" |

<p align="center">
  <img src="./docs/readme/section-03-en.svg" width="100%" alt="03 · Translation">
</p>

Translation is off by default. Choose "A ⇄ B" or "translate everything into X"; the language picker is searchable.

- **Topic**: a domain description plus a glossary (one `original=translation` per line), importable and exportable as JSON. OpenAI-compatible engines put the current topic into the system prompt of every request, and the model prefers those terms. The DeepL and Azure adapters do not use these two fields yet.
- **Reasoning effort**: defaults to `Auto` (request untouched). Picking off/low/medium/high probes the upstream through candidate fields in order and moves on when it is rejected for an unknown parameter; **Detect** records the field the upstream actually accepts so later requests stop probing.
- **Backfill**: translate missing entries inside a meeting record, choosing the direction and topic for that run, and watch progress, saved, and failed counts.
- **Export**: Markdown, SRT, or plain text, as original, translation, or side by side. Exports use a snapshot, so the current search and filters do not affect them.

<p align="center">
  <img src="./docs/readme/section-04-en.svg" width="100%" alt="04 · Data and privacy">
</p>

| Item | Detail |
|---|---|
| **What is read** | Only captions already visible on screen; no recording, no screenshots, no access to meeting audio |
| **Where it is stored** | By default next to the program: `appconfig.json` for settings, `captions/` for meeting records; point `TEAMSUB_DATA_DIR` elsewhere if you prefer |
| **Record format** | One file per meeting: SQLite is the structured source of truth, Markdown is the readable projection, updated by ID and replaced atomically |
| **What leaves the machine** | With translation on, caption text and the configured context go to the translation service you configured |
| **Keys** | API keys are encrypted with Windows DPAPI and stay on this machine; another machine or Windows account cannot decrypt them |
| **Update checks** | Only the public GitHub Releases API and official resource domains; translation settings, keys, and meeting records are never read or sent |

> Do not commit your `appconfig.json`, `cache/`, or `captions/` to any public repository.

---

<details>
<summary><strong>Known limits</strong></summary>

- Depends on the meeting client's accessibility tree. **A client update can rename controls**, which then needs the corresponding reader updated; after an upgrade, confirm captions are still readable first.
- Only captions the client has already rendered can be read.
- Translation quality depends on the chosen model and topic description; offline tests do not replace a real meeting.

</details>

<details>
<summary><strong>Build and release</strong></summary>

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\build_exe.bat                    # dist\TeamSub.exe, prints the SHA256 when done
.\build_installer.ps1 -IsccPath 'C:\Program Files\Inno Setup 7\ISCC.exe'
```

The single-file build unpacks to a temporary directory on first launch (about 2–5 seconds). **Settings, meeting records, and logs live next to the exe**, so give it a fixed folder rather than a temporary one. Releases include `SHA256SUMS.txt`.

The app icon is generated by `brand.py` (16–256 px, small sizes simplified separately), and the brand mark in the UI uses the same drawing code:

```powershell
.\.venv\Scripts\python.exe brand.py teamsub.ico
```

</details>

<details>
<summary><strong>Shortcuts, tray, and tests</strong></summary>

- **Shortcuts**: `Ctrl+1` live meeting, `Ctrl+2` meeting history, `Ctrl+,` settings, `F1` help, `Esc` back.
- **Tray**: closing the main window keeps capturing and translating in the tray; minimising keeps the taskbar entry; only "Quit TeamSub" ends the process. When the tray is unavailable, close falls back to minimising to the taskbar.
- **High DPI**: the process declares DPI awareness and scales the whole UI by the system factor; set `TEAMSUB_UI_SCALE=1.5` to force a scale while debugging.
- **Tests**:

```powershell
python -m unittest discover -s tests -p 'test_*.py' -v
```

Covers version comparison, request privacy, corrupt/truncated/interrupted downloads, cancel and retry, install prechecks, the meeting save barrier, startup-failure recovery records, page rebuilds, and widget timers; uses a temporary data directory with real capture and outbound network disabled.

</details>

---

Current version v0.3.0. Auto-update and failure recovery are in [docs/UPDATING.md](docs/UPDATING.md); tested client compatibility is in [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md).

MIT, see [LICENSE](LICENSE).
