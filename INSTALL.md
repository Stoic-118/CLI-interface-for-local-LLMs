# Installing Echo (Windows)

Echo is a front end for **OpenJarvis**, so the install is two parts:
**(A)** get OpenJarvis + Ollama working, then **(B)** add Echo on top.

The whole thing runs locally and offline once the models are downloaded.

---

## Prerequisites

- **Windows 10/11.**
- **Python 3.13** on your PATH. **Python 3.14 is not supported** (its dependencies,
  e.g. numpy, don't have wheels yet). If your default Python is 3.14, install 3.13
  alongside it — `winget install Python.Python.3.13`.
- **git** (`winget install Git.Git`).
- A GPU is recommended (an 8 GB card comfortably runs an 8B model).

---

## Part A — Install OpenJarvis + Ollama

1. Install OpenJarvis using its own installer (it sets up `uv`, a Python venv, the
   Ollama runtime, and a starter model). See
   <https://github.com/open-jarvis/OpenJarvis>. By default it lands at
   `C:\OpenJarvis\src` with a venv at `C:\OpenJarvis\src\.venv`.
2. Make sure **Ollama** is installed and running. If the OpenJarvis installer's
   silent Ollama step hangs, install Ollama via winget instead — the bundled
   installer is **Inno Setup** and needs `/VERYSILENT`, which winget handles:
   `winget install Ollama.Ollama`.
3. Pull a model:
   ```powershell
   ollama pull qwen3:8b        # ~5 GB, the default Echo uses
   ollama pull qwen3.5:2b      # optional small/fast model for routing
   ```

> Why not `pip install echo`? `openjarvis` isn't published on PyPI, so Echo can't be
> a standalone pip package — it needs the OpenJarvis install above as its engine.

---

## Part B — Install Echo

### Option 1 — automated (recommended)

```powershell
git clone https://github.com/Stoic-118/CLI-interface-for-local-LLMs.git
cd CLI-interface-for-local-LLMs
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

The installer:
- adds Echo's pip dependencies to the OpenJarvis venv,
- copies the Echo source to `C:\OpenJarvis\echo`,
- downloads the Kokoro voice model (~340 MB) for voice mode,
- generates the `echo-x` / `echo-chat` / `echo-code` / `echo-voice` launchers
  (PowerShell, cmd, and Git Bash) and adds them to your PATH.

Flags: `-VenvPython <path>` if OpenJarvis isn't at the default location;
`-InstallDir`, `-BinDir` to relocate; `-NoModel` to skip the voice download.

### Option 2 — manual

```powershell
$py = "C:\OpenJarvis\src\.venv\Scripts\python.exe"
uv pip install --python $py -r requirements.txt          # or: & $py -m pip install -r requirements.txt
Copy-Item echo\*.py, echo\voice_config.txt C:\OpenJarvis\echo\ -Force
# (optional, for voice) download the Kokoro model into C:\OpenJarvis\echo\models\:
#   kokoro-v1.0.onnx and voices-v1.0.bin from the kokoro-onnx v1.0 release.
```
Then create launchers from the templates in `bin\` (replace `__PY__` with `$py`
and `__APP__` with `C:\OpenJarvis\echo\echo_app.py`) and add their folder to PATH.

---

## Verify

Open a **new** terminal (so the PATH change is picked up):

```powershell
echo-x --version          # -> echo-x 1.0.0
echo-x                    # launches the console
```
Inside, run **`/doctor`** — it should show green for Ollama, your model, and the
voice/RAG dependencies, and list any loaded model. Type **`/help`** for the full
command list (or see [docs/USAGE.md](docs/USAGE.md)).

---

## Notes & gotchas (learned the hard way)

- **Voice uses ONNX, not PyTorch.** Echo uses `kokoro-onnx` for text-to-speech, so
  there's no PyTorch or C++ build-tools requirement. faster-whisper handles
  speech-to-text; on Windows Echo feeds it audio as a numpy array directly (the
  library's temp-file path is brittle on Windows).
- **After any `uv sync` in OpenJarvis**, re-run `scripts\install.ps1` (or the pip
  step) — a sync can remove Echo's extra packages from the venv.
- **First runs download models once**: the Kokoro voice model (installer) and the
  faster-whisper "base" model (first time you use voice). After that, fully offline.
- **The bordered input + streaming render in a real terminal** (Windows Terminal /
  PowerShell). Piped/redirected use falls back to a plain prompt.
- Echo stores its settings/memory under `~/.openjarvis/` (shared with OpenJarvis):
  `echo_state.json`, `echo_cli_history`, `sessions.db`, `logs/`.
