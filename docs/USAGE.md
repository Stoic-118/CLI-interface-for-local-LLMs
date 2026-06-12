# Echo-X — unified CLI usage

`echo-x` is one local-AI console with three modes you can switch between live.
Built on OpenJarvis (Ollama + local models), fully offline. Source lives in
`C:\OpenJarvis\echo\` (a snapshot is mirrored in `cli/` here). Launchers are in
`C:\OpenJarvis\bin\` and work in **PowerShell, cmd, and Git Bash**.

## Start it
```
echo-x                 # unified console (starts in chat)
echo-chat              # start in chat mode
echo-code "C:\path"    # start in code mode in a folder
echo-voice             # start in voice mode
```
`echo-x --help`, `echo-x --version`, `echo-x --setup` (wizard), `echo-x --update`.

## Modes (**Shift+Tab** cycles chat → code → plan → voice, or use a slash command)
- **chat** — plain conversation, streamed replies.
- **code** — reads/writes files & runs commands in the current folder (scoped).
  File writes show a **diff** and ask before applying; the agent can **ask you a
  question** mid-task (`ask_user`).
- **plan** — read-only planning: it investigates (reads files only, makes **no**
  changes) and proposes a numbered step-by-step plan; type **`/approve`** to carry
  it out (or **`/plan off`** to cancel). Same as cycling to "plan" with Shift+Tab.
- **voice** — hands-free: **press Enter on an empty line to talk**, or just type
  (e.g. to paste a path / fix a mistranscription). Replies are spoken + printed.

## Commands
> **Tip:** running `/model`, `/persona`, `/route`, or `/idle` with **no argument** opens an interactive picker — **↑/↓ + Enter, or number keys 1-9** (Esc cancels). Passing the value directly (e.g. `/persona tutor`) still works.

| Command | What it does |
|---|---|
| `/chat` `/code [folder]` `/voice [voice]` | switch mode (Shift+Tab cycles chat→code→plan→voice) |
| `/plan` … `/approve` | **plan mode**: read-only investigate + propose a plan, then `/approve` carries it out (`/plan off` cancels) |
| `/model` | open an interactive picker (**↑/↓ + Enter, or number keys 1-9**, Esc cancels) |
| `/model <id>` | switch directly — frees the old model's VRAM, updates the status bar instantly, and turns off auto-routing so your choice is actually used |
| `/route [auto`\|`off]` | auto-pick fast (2B) vs big (8B) model per turn (bare = picker) |
| `/idle [<min>`\|`off]` | auto-unload the model after N minutes idle, default 10 (bare = picker) |
| `/persona [name]` | switch style: echo, terse, tutor, code-reviewer, creative (bare = picker) |
| `@path` | inline a file's contents into your message |
| `/index <folder>` then `/files <question>` | chat with your own files (local RAG, cited) |
| `/copy [n]` `/save [path]` | copy last reply / code block; save transcript |
| `/diff` | show the git diff (uncommitted changes) of the working folder |
| `/doctor` | health check — Ollama, active model, voice/RAG/clipboard deps, **and the currently-loaded models (`ollama ps`) with VRAM + auto-unload time** |
| `/resume` `/clear` `/forget` | conversation memory (persists across sessions) |
| `/debug` | toggle verbose logging to `~/.openjarvis/logs/` |
| `/cwd` `/help` `/quit` | misc (Ctrl+C also stops a streaming reply, keeping the partial) |

## Look & feel
- Bottom-anchored input (`❯`) + status/context bar — **native terminal
  selection/copy and scrollback still work** (not a full-screen app).
- Bottom-right **context meter** shows how full the model's context window is.
- Monochrome typing area; **orange** banner; **blue** info notes; **red/amber**
  errors/warnings; **green/red** diffs; your submitted lines are grey-highlighted.

## Memory, models, voice
- Conversations persist in `~/.openjarvis/sessions.db`; on launch it restores
  your last messages ("Restored N messages").
- Default model `qwen3:8b`; fast model `qwen3.5:2b`. Choice/persona/voice/route
  saved in `~/.openjarvis/echo_state.json`.
- Voice: British male Kokoro voice (`bm_george`); change with `/voice bm_lewis`.

## Auto-unload (idle + on exit)
The model is freed from RAM/VRAM (`ollama stop`) automatically:
- **On exit** — the window's **X button** (Windows console close-handler), or `/quit` / **Ctrl+C** (exit hook).
- **After an idle period** (default **10 min**) — a background watcher unloads it if you
  haven't sent a message. Your **conversation isn't lost** (it lives in the app, not the
  model): the next message reloads the model and **picks up right where you left off** —
  you'll see a brief "model was idle — reloading…" note while it warms back up.
  Configure it: **`/idle <minutes>`** (e.g. `/idle 20`), **`/idle off`** to disable, or
  start with **`--idle <minutes>`**. The setting persists in `echo_state.json`.

(Without this, Ollama keeps the model resident ~5 minutes after each use.)

## Notes / known limits
- Streaming + the bordered bottom input render in a real terminal (Windows
  Terminal / PowerShell); piped/redirected use degrades to a plain prompt.
- Barge-in (interrupting the spoken voice by talking) is stubbed off for now;
  voice speaks sentence-by-sentence.
- It's a local 8B model — great for concrete tasks, not a frontier model.

## Dependencies added to the venv
`faster-whisper`, `kokoro-onnx`, `soundfile`, `sounddevice`, `prompt_toolkit`,
`pyperclip`, `fastembed`. Re-install after any `uv sync` with `echo-x --update`.
