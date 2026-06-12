# Echo — a Claude Code–style CLI for local LLMs

Echo is a single, friendly terminal console for talking to **local** large language
models. It runs fully offline on your own machine, and brings the polish of a modern
AI coding CLI — streaming replies, a bottom-anchored input bar, slash commands,
mode-switching with **Shift+Tab**, a plan mode, diff-before-write file editing, and
more — to local models via [OpenJarvis](https://github.com/open-jarvis/OpenJarvis)
and [Ollama](https://ollama.com).

> **Status:** Windows-first (PowerShell, cmd, and Git Bash). Built and tested with
> Python 3.13, OpenJarvis 1.0.2, and Ollama, on an NVIDIA GPU.

---

## What it does

One command, four modes you switch between live (**Shift+Tab** cycles
`chat → code → plan → voice`, or use `/chat` `/code` `/plan` `/voice`):

- **chat** — streamed conversation; remembers across sessions.
- **code** — reads/writes files and runs commands in a folder you choose (scoped);
  every file write shows a **diff and asks before applying**; the agent can pause to
  **ask you a question** mid-task.
- **plan** — read-only: it investigates and proposes a step-by-step plan (changes
  nothing); `/approve` then carries it out.
- **voice** — hands-free: press Enter on an empty line to **talk**, or just type;
  replies are spoken (a local neural voice) and printed.

Highlights:

- **Streaming replies** with a "thinking…" indicator and a per-reply
  `model · tokens · tok/s` footer.
- **Bottom-anchored input** with a context-usage meter, command history, and
  tab-completion — and it keeps your terminal's native scrollback and copy/paste.
- **`/model` picker** (↑/↓ + Enter or number keys) with live model switching and
  optional auto-routing (small model for chat, big model for code/complex turns).
- **Cross-session memory**, **`@file`** mentions, **chat-with-your-files** (local
  RAG), **personas**, **`/copy`** / **`/save`**, and an **idle / on-exit auto-unload**
  that frees your GPU when you're not using it.

See **[docs/USAGE.md](docs/USAGE.md)** for the full command reference.

## Quick start

Echo runs on top of an OpenJarvis install. Full steps (with the gotchas) are in
**[INSTALL.md](INSTALL.md)** — the short version:

1. Install **OpenJarvis** (it sets up Ollama, a Python venv, and a starter model).
2. Run `scripts/install.ps1` to add Echo's dependencies, copy the code into place,
   download the voice model, and create the `echo-x` launchers.
3. `ollama pull qwen3:8b` (or any model you like).
4. Open a new terminal and run **`echo-x`**. Type `/help` to explore.

## How Echo relates to other projects

Echo is an **independent, unofficial** hobby project. It stands on two shoulders:

- **It extends [OpenJarvis](https://github.com/open-jarvis/OpenJarvis)** (Apache-2.0,
  © The OpenJarvis Authors). Echo uses OpenJarvis as its backend — the local
  inference engine, tool registry, agents, and session store — and adds an
  interactive terminal experience on top. Echo imports OpenJarvis as a dependency;
  it does **not** copy or redistribute OpenJarvis's source.
- **Its UX is inspired by Anthropic's Claude Code CLI** — the bottom input bar,
  slash commands, Shift+Tab mode cycling, streaming output, plan mode,
  diff-before-write, and the interactive pickers are all modelled on the experience
  Claude Code popularised. Echo contains **no** Claude Code code and is **not**
  affiliated with, endorsed by, or connected to Anthropic.

In short: **Echo = an OpenJarvis backend + a Claude-Code-style front end**, for
running capable assistants entirely on local hardware.

## Requirements

- Windows 10/11, Python **3.13** (3.14 isn't supported yet — no numpy wheels).
- An [OpenJarvis](https://github.com/open-jarvis/OpenJarvis) install + [Ollama](https://ollama.com).
- A few extra Python packages (see `requirements.txt`); the installer handles them.
- A local model pulled in Ollama (e.g. `qwen3:8b`, ~5 GB). A GPU is recommended.

## License

[MIT](LICENSE) © Stoic-118. OpenJarvis is separately licensed under Apache-2.0.
"Claude Code" and "Claude" are trademarks of Anthropic; this project is not
affiliated with Anthropic.
