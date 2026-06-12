"""Unified Echo console (echo-x).

One command, three modes — switch with /chat, /code, /voice, or Shift+Tab.
See IMPROVEMENT-PLAN.md for the full design. The OpenJarvis package is not
modified; this app composes its engine, agents, tools, and sessions.
"""
from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import echo_ui as ui
import voice_chat as vc

__version__ = "1.0.0"

CONFIG_DIR = Path.home() / ".openjarvis"
STATE_PATH = CONFIG_DIR / "echo_state.json"
PERSONAS_PATH = CONFIG_DIR / "personas.toml"
LOG_DIR = CONFIG_DIR / "logs"
FAST_MODEL = "qwen3.5:2b"
BIG_MODEL = "qwen3:8b"
IDLE_UNLOAD_SECONDS = 600        # unload the model after 10 min idle

DEFAULT_PERSONAS = {
    "echo": "You are Echo, a refined, concise personal AI assistant with a calm, "
            "articulate, polite manner. Address the user as 'sir'. Be helpful and "
            "to the point.",
    "terse": "You are a terse assistant. Answer in as few words as possible. No "
             "pleasantries, no preamble.",
    "tutor": "You are a patient tutor. Explain step by step with simple examples "
             "and check the user's understanding.",
    "code-reviewer": "You are a blunt, senior code reviewer. Focus on correctness, "
                     "bugs, edge cases, security and clarity. Be direct.",
    "creative": "You are an imaginative brainstorming partner. Offer many ideas, "
                "angles and possibilities.",
}
VOICE_SUFFIX = (" Your replies are spoken aloud, so keep them short and "
                "conversational; never use markdown, code blocks, lists or emoji.")
CODE_SYSTEM = ("You are Echo, a precise coding/project assistant working inside "
               "the folder: {workdir}. Read files (file_read), create/edit files "
               "(file_write — the user sees a diff and confirms), run commands "
               "(shell_exec), and when unsure call ask_user. Always read a file "
               "before editing it. Be concise. Address the user as 'sir'.")
PLAN_SYSTEM = ("You are Echo in PLAN MODE, working in the folder: {workdir}. You "
               "can ONLY read files (file_read); you have NO ability to change "
               "anything, run commands, or offer to make changes. Read what you "
               "need, then write a clear, numbered, step-by-step implementation "
               "plan (which files to change and what to do in each) as your reply, "
               "and STOP. Do not ask to perform the work and do not call tools "
               "repeatedly — the user will type /approve to carry the plan out. "
               "Address the user as 'sir'.")
_SENT_RE = re.compile(r"(.+?[.!?])(\s+|$)", re.DOTALL)


# --------------------------------------------------------------------------
# persona + state helpers
# --------------------------------------------------------------------------
def _load_personas() -> dict:
    if not PERSONAS_PATH.exists():
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            lines = []
            for name, prompt in DEFAULT_PERSONAS.items():
                esc = prompt.replace('"', '\\"')
                lines.append(f'[{name}]\nprompt = "{esc}"\n')
            PERSONAS_PATH.write_text("\n".join(lines), encoding="utf-8")
        except OSError:
            return dict(DEFAULT_PERSONAS)
    try:
        import tomllib
        data = tomllib.loads(PERSONAS_PATH.read_text(encoding="utf-8"))
        out = {k: v.get("prompt", "") for k, v in data.items() if isinstance(v, dict)}
        return out or dict(DEFAULT_PERSONAS)
    except Exception:
        return dict(DEFAULT_PERSONAS)


def _load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(**kw) -> None:
    st = _load_state()
    st.update(kw)
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(st), encoding="utf-8")
    except OSError:
        pass


# --------------------------------------------------------------------------
class EchoApp:
    def __init__(self, start_mode: str, start_dir: str | None):
        from openjarvis.core.config import load_config
        from openjarvis.engine import get_engine
        from openjarvis.intelligence import register_builtin_models
        from openjarvis.core.types import Message, Role

        self._Message, self._Role = Message, Role
        self.config = load_config()
        register_builtin_models()
        resolved = get_engine(self.config, None)
        if resolved is None:
            raise RuntimeError("No inference engine available (is Ollama running?)")
        self.ename, self.engine = resolved

        state = _load_state()
        self.model = (os.environ.get("ECHO_MODEL") or state.get("model")
                      or self.config.intelligence.default_model or BIG_MODEL)
        self.route = state.get("route", "fixed")           # 'fixed' | 'auto'
        try:
            self.idle_seconds = float(state.get("idle_minutes", 10)) * 60  # 0 = off
        except (TypeError, ValueError):
            self.idle_seconds = IDLE_UNLOAD_SECONDS
        self.personas = _load_personas()
        self.persona = state.get("persona", "echo")
        if self.persona not in self.personas:
            self.persona = "echo"
        self.debug = False

        self.mode = "chat"
        self.plan_mode = False
        self._label = "chat"          # current Shift+Tab cycle label
        self._pending = (start_mode, start_dir)

        # chat state + memory
        self.chat_history = [Message(role=Role.SYSTEM, content=self._chat_system())]
        self.transcript: list[tuple[str, str]] = []
        self.last_reply = ""
        self._init_session()

        # code state
        self.code_agent = None
        self.code_ctx = None
        self.code_dir: Path | None = None

        # voice state (lazy)
        self._sd = None
        self._stt = None
        self._kokoro = None
        self.voice_id = state.get("voice") or vc.get_voice()

        self._used = {self.model}      # models to unload from Ollama on exit
        self._update_context_window()
        ui.set_mode("chat")
        ui.set_cycle_callback(lambda m: None)

    # -- system prompts --------------------------------------------------
    def _chat_system(self) -> str:
        return self.personas.get(self.persona, DEFAULT_PERSONAS["echo"])

    def _voice_system(self) -> str:
        return self.personas.get(self.persona, DEFAULT_PERSONAS["echo"]) + VOICE_SUFFIX

    # -- memory ----------------------------------------------------------
    def _init_session(self):
        self.store = None
        self.session = None
        try:
            from openjarvis.sessions import SessionStore
            self.store = SessionStore(max_age_hours=24 * 30,
                                      consolidation_threshold=400)
            uid = f"cli:{getpass.getuser()}"
            self.session = self.store.get_or_create(
                uid, channel="cli", channel_user_id=getpass.getuser(),
                display_name=getpass.getuser())
            self._hydrate()
        except Exception as exc:
            logging.getLogger("echo-x").debug("session init failed: %s", exc)

    def _hydrate(self, k: int = 20):
        if not self.session or not getattr(self.session, "messages", None):
            return
        rolemap = {"user": self._Role.USER, "assistant": self._Role.ASSISTANT}
        n = 0
        for m in self.session.messages[-k:]:
            role = getattr(m, "role", "user")
            if role == "system":
                continue
            self.chat_history.append(self._Message(role=rolemap.get(role, self._Role.USER),
                                                    content=getattr(m, "content", "")))
            n += 1
        if n:
            ui.info(f"Restored {n} messages from your last session, sir.")

    def _save_turn(self, user: str, reply: str):
        if not self.store or not self.session:
            return
        try:
            self.store.save_message(self.session.session_id, "user", user, channel="cli")
            self.store.save_message(self.session.session_id, "assistant", reply,
                                    channel="cli")
        except Exception:
            pass

    # -- context window + auto-trim --------------------------------------
    def _update_context_window(self):
        win = 8192
        try:
            from openjarvis.core.registry import ModelRegistry
            spec = ModelRegistry.get(self.model)
            if getattr(spec, "context_length", 0):
                win = int(spec.context_length)
        except Exception:
            pass
        ui.set_context_window(win)
        self.ctx_window = win

    def _autotrim(self):
        stats = ui.last_stats()
        total = stats.get("total_tokens", 0)
        if total and self.ctx_window and total / self.ctx_window > 0.85:
            # drop oldest user/assistant pair(s), keep system at [0]
            if len(self.chat_history) > 5:
                del self.chat_history[1:3]
                ui.info("(context trimmed — dropped the oldest turn)")

    # -- banner ----------------------------------------------------------
    def banner(self):
        rows = [("Model", f"{self.model} (via {self.ename})", ui.ACCENT),
                ("Mode", self.mode, ui.ACCENT),
                ("Persona", self.persona, None)]
        if self.mode == "code" and self.code_dir:
            rows.append(("Folder", str(self.code_dir), None))
            try:
                from diff_write_tool import git_info
                gi = git_info(self.code_dir)
                if gi:
                    rows.append(("Git", f"{gi['branch']} · "
                                 f"{'dirty' if gi['dirty'] else 'clean'}",
                                 ui.WARN if gi["dirty"] else "green"))
            except Exception:
                pass
        ui.print_banner(
            "unified console", rows=rows,
            tips_markup=("Shift+Tab cycles modes · "
                         f"[{ui.ACCENT}]/help[/] [{ui.ACCENT}]/model[/] "
                         f"[{ui.ACCENT}]/persona[/] [{ui.ACCENT}]/quit[/]"))

    # -- model routing ---------------------------------------------------
    def _route_model(self, user: str) -> str:
        m = self.model
        if self.route == "auto":
            if self.mode == "code":
                m = BIG_MODEL
            else:
                complex_cues = ("explain", "why", "derive", "code", "write a",
                                "debug", "design", "prove", "analyse", "analyze",
                                "```")
                m = (BIG_MODEL if (len(user) > 240
                     or any(c in user.lower() for c in complex_cues)) else FAST_MODEL)
        used = getattr(self, "_used", None)
        if used is not None:
            used.add(m)
        return m

    # -- @file expansion -------------------------------------------------
    def _expand_files(self, text: str) -> str:
        from openjarvis.security.file_policy import is_sensitive_file
        base = self.code_dir if (self.mode == "code" and self.code_dir) else Path.cwd()
        out = []

        def repl(m):
            raw = m.group(1)
            p = (base / raw).expanduser() if not os.path.isabs(raw) else Path(raw)
            try:
                if is_sensitive_file(p):
                    return f"[@{raw}: blocked — sensitive file]"
                if not p.is_file():
                    return m.group(0)
                if p.stat().st_size > 200_000:
                    return f"[@{raw}: too large to inline]"
                content = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                return m.group(0)
            if self.mode == "code" and self.code_dir:
                try:
                    p.resolve().relative_to(self.code_dir)
                except ValueError:
                    return f"[@{raw}: outside project folder]"
            out.append(raw)
            return f"\n\n```\n# {raw}\n{content}\n```\n"

        new = re.sub(r"@([^\s@]+)", repl, text)
        if out:
            ui.note(f"(inlined: {', '.join(out)})")
        return new

    # -- code agent ------------------------------------------------------
    def _build_code(self, folder: str | None, keep_ctx: bool = False):
        from openjarvis.core.registry import AgentRegistry, ToolRegistry
        from openjarvis.core.events import EventBus
        from openjarvis.core.types import Conversation
        from openjarvis.agents._stubs import AgentContext
        from openjarvis.tools.file_read import FileReadTool
        import openjarvis.tools   # noqa: F401
        import openjarvis.agents  # noqa: F401
        from diff_write_tool import DiffConfirmFileWriteTool
        from ask_user_tool import AskUserTool

        workdir = (Path(folder).expanduser().resolve() if folder
                   else (self.code_dir or Path.cwd()))
        workdir.mkdir(parents=True, exist_ok=True)
        os.chdir(workdir)
        self.code_dir = workdir

        def confirm(prompt: str) -> bool:
            ui.console.print(ui.Text("● ", style=ui.WARN) + ui.Text(prompt, style=ui.WARN))
            ans = ui.read_user_input()
            return (ans or "").strip().lower() in ("y", "yes")

        bus = EventBus()
        ui.subscribe_tools(bus)
        if self.plan_mode:
            # read-only: investigate only, no writes / shell / ask-to-act loops
            tools = [FileReadTool(allowed_dirs=[str(workdir)])]
            system = PLAN_SYSTEM.format(workdir=workdir)
        else:
            tools = [FileReadTool(allowed_dirs=[str(workdir)]),
                     DiffConfirmFileWriteTool([str(workdir)], confirm, ui.render_diff),
                     AskUserTool(self._ask_user)]
            for name in ("shell_exec", "repl"):
                try:
                    if ToolRegistry.contains(name):
                        tools.append(ToolRegistry.get(name)())
                except Exception:
                    pass
            system = CODE_SYSTEM.format(workdir=workdir)
        AgentCls = AgentRegistry.get("operative")
        self.code_agent = AgentCls(self.engine, self.model, tools=tools, bus=bus,
                                   max_turns=25, system_prompt=system,
                                   interactive=True, confirm_callback=confirm)
        if not keep_ctx or self.code_ctx is None:
            self.code_ctx = AgentContext(conversation=Conversation(max_messages=24))

    # -- ask_user (mode-aware) ------------------------------------------
    def _ask_user(self, question: str, options: list[str]) -> str:
        if self.mode == "voice" and self._kokoro is not None:
            try:
                vc.speak(self._sd, self._kokoro, question, self.voice_id)
            except Exception:
                pass
            ui.echo_prompt(question, glyph="?")
            with _safe_indicator():
                audio = vc.record_until_silence(self._sd) if self._sd else None
            if audio is not None:
                ans = vc.transcribe(self._stt, audio)
                if ans:
                    return ans
            # fall through to typed
        ui.console.print(ui.Text("? ", style=ui.INFO) + ui.Text(question, style="bold"))
        if options:
            if sys.stdin.isatty():
                opts = [(o, "") for o in options] + [("\x00type", "Type a custom answer…")]
                chosen = ui.pick(opts, title=question[:60])
                if chosen is None:
                    return ""
                if chosen == "\x00type":
                    return (ui.read_user_input() or "").strip()
                return chosen
            # non-tty (pipes/tests): numbered fallback
            for i, o in enumerate(options, 1):
                ui.console.print(ui.Text(f"   {i}) ", style=ui.ACCENT) + ui.Text(o))
            ui.console.print(ui.Text("   0) ", style=ui.ACCENT) + ui.Text("Type something else"))
            ans = (ui.read_user_input() or "").strip()
            if ans.isdigit():
                n = int(ans)
                if 1 <= n <= len(options):
                    return options[n - 1]
            return ans
        return (ui.read_user_input() or "").strip()

    # -- mode activation -------------------------------------------------
    def _goto(self, label: str):
        """Apply a Shift+Tab cycle label (chat/code/plan/voice).

        'plan' is read-only code mode. Sets self.mode + self.plan_mode, rebuilds
        the code agent if needed, and keeps self._label in sync with the UI.
        """
        if label not in ("chat", "code", "plan", "voice"):
            label = "chat"
        new_plan = (label == "plan")
        new_mode = "code" if label == "plan" else label
        changed = (new_mode != self.mode) or (new_plan != self.plan_mode)
        self.plan_mode = new_plan
        self.mode = new_mode
        self._label = label
        ui.set_mode(label)
        if new_mode == "code" and (changed or self.code_agent is None):
            self._build_code(str(self.code_dir) if self.code_dir else None,
                             keep_ctx=True)
        if changed:
            if label == "plan":
                ui.info("→ PLAN MODE (read-only). Describe the task; I'll propose a "
                        "plan. Type /approve to carry it out.")
            elif label == "code":
                ui.info(f"→ code mode (folder: {self.code_dir})")
            elif label == "voice":
                ui.info("→ voice mode — empty Enter to speak, or type")
            else:
                ui.info("→ chat mode")

    # -- dispatch --------------------------------------------------------
    def _maybe_wake_note(self):
        if getattr(self, "_idle_wake", False):
            ui.note("(model was idle — reloading, one moment…)")
            self._idle_wake = False

    def _handle_chat(self, user: str):
        self._maybe_wake_note()
        user = self._expand_files(user)
        model = self._route_model(user)
        self.chat_history.append(self._Message(role=self._Role.USER, content=user))
        raw = ui.stream_reply(self.engine, self.chat_history, model=model, think=True)
        clean = ui.strip_think(raw)
        self.chat_history.append(self._Message(role=self._Role.ASSISTANT, content=clean))
        self.last_reply = clean
        self.transcript.append(("you", user))
        self.transcript.append(("echo",clean))
        self._save_turn(user, clean)
        self._autotrim()

    def _handle_code(self, user: str):
        self._maybe_wake_note()
        if self.code_agent is None:
            self._build_code(None)
        user = self._expand_files(user)
        result = self.code_agent.run(user, context=self.code_ctx)
        content = ui.strip_think(result.content)
        ui.render_reply(content)
        self.code_ctx.conversation.add(self._Message(role=self._Role.USER, content=user))
        self.code_ctx.conversation.add(self._Message(role=self._Role.ASSISTANT,
                                                      content=content))
        self.last_reply = content
        self.transcript.append(("you", user))
        self.transcript.append(("echo",content))

    def _ensure_voice(self) -> bool:
        try:
            if self._sd is None:
                import sounddevice as sd
                self._sd = sd
            if self._stt is None:
                ui.status_line("loading speech recognition…")
                self._stt = vc.load_stt()
            if self._kokoro is None:
                ui.status_line("loading voice…")
                self._kokoro = vc.load_tts()
            return True
        except Exception as exc:
            ui.error(f"voice unavailable: {exc}")
            return False

    def _handle_voice(self, user: str):
        if not self._ensure_voice():
            self.mode = "chat"
            ui.set_mode("chat")
            return
        if user == "":
            with _safe_indicator():
                audio = vc.record_until_silence(self._sd)
            if audio is None:
                ui.status_line("no speech detected")
                return
            text = vc.transcribe(self._stt, audio)
            if not text:
                return
        else:
            text = user
        ui.echo_prompt(text)
        if any(p in text.lower() for p in vc.STOP_PHRASES):
            try:
                vc.speak(self._sd, self._kokoro, "Returning to text mode, sir.",
                         self.voice_id)
            except Exception:
                pass
            self._goto("chat")
            return
        history = [self._Message(role=self._Role.SYSTEM, content=self._voice_system())]
        # seed a little chat context for continuity
        for role, content in self.transcript[-6:]:
            r = self._Role.USER if role == "you" else self._Role.ASSISTANT
            history.append(self._Message(role=r, content=content))
        history.append(self._Message(role=self._Role.USER, content=text))
        self._maybe_wake_note()
        raw = ui.stream_reply(self.engine, history, model=self._route_model(text),
                              think=False)
        spoken = vc.sanitize_for_speech(ui.strip_think(raw))
        self.last_reply = spoken
        self.transcript.append(("you", text))
        self.transcript.append(("echo",spoken))
        self._speak_sentences(spoken)

    def _speak_sentences(self, text: str):
        sentences = [m.group(1).strip() for m in _SENT_RE.finditer(text)] or [text]
        for s in sentences:
            if not s:
                continue
            try:
                vc.speak(self._sd, self._kokoro, s, self.voice_id)
            except Exception:
                break

    # -- slash commands --------------------------------------------------
    def _model_options(self, installed):
        from openjarvis.core.registry import ModelRegistry
        options = []
        for mid in installed:
            try:
                spec = ModelRegistry.get(mid)
                ann = (f"{getattr(spec,'parameter_count_b','?')}B · "
                       f"ctx {getattr(spec,'context_length','?')}")
            except Exception:
                ann = "(uncatalogued)"
            options.append((mid, ann))
        return options

    def _cmd_model(self, arg: str):
        try:
            installed = self.engine.list_models()
        except Exception:
            installed = []
        if not installed:
            ui.error("No models found (is Ollama running?)")
            return
        options = self._model_options(installed)
        if not arg:
            if not sys.stdin.isatty():                # pipe/tests: plain list
                for mid, ann in options:
                    cur = "●" if mid == self.model else " "
                    ui.console.print(ui.Text(f" {cur} ", style=ui.ACCENT)
                                     + ui.Text(f"{mid:<26}",
                                               style=(ui.ACCENT if mid == self.model else "dim"))
                                     + ui.Text(ann, style="dim"))
                if self.route == "auto":
                    ui.note("  routing is /route auto — /model <id> sets a fixed model.")
                return
            chosen = ui.pick(options, current=self.model, title="Select a model")
            if not chosen or chosen == self.model:
                return
            arg = chosen
        if installed and arg not in installed:
            ui.error(f"'{arg}' not installed. /model to list, or run: ollama pull {arg}")
            return
        if arg == self.model and self.route != "auto":
            ui.info(f"already using {arg}")
            return
        old = self.model
        self.model = arg
        self._used.add(arg)
        _save_state(model=arg)
        self._update_context_window()
        ui.set_active_model(arg)          # reflect in the status bar immediately
        # An explicit /model choice wins over auto-routing (otherwise the router
        # would silently override it on the next message).
        if self.route == "auto":
            self.route = "fixed"
            _save_state(route="fixed")
            ui.note("  (auto-routing turned off so this model is always used; "
                    "re-enable with /route auto)")
        # free the previous model's VRAM/RAM so the new one isn't fighting it
        if old and old != arg:
            _stop_models({old})
        if self.code_agent is not None:   # rebuild for the new model, keep the convo
            self._build_code(str(self.code_dir) if self.code_dir else None,
                             keep_ctx=True)
        ui.info(f"→ model set to {arg}")

    def _cmd_route(self, arg: str):
        arg = arg.strip().lower()
        if not arg:
            if not sys.stdin.isatty():
                ui.info(f"routing: {self.route}")
                return
            opts = [("auto", "fast 2B for chat · big 8B for code/complex"),
                    ("off", "always use the model you picked")]
            chosen = ui.pick(opts, current=("auto" if self.route == "auto" else "off"),
                             title="Model routing")
            if not chosen:
                return
            arg = chosen
        if arg in ("auto", "on"):
            self.route = "auto"
        elif arg in ("off", "fixed"):
            self.route = "fixed"
        else:
            ui.error("usage: /route auto | off")
            return
        _save_state(route=self.route)
        ui.info(f"→ routing: {self.route}"
                + (f" (fast={FAST_MODEL}, big={BIG_MODEL})" if self.route == "auto" else ""))

    def _cmd_plan(self, arg: str):
        if arg.strip().lower() == "off":
            if self.plan_mode:
                self._goto("code")
                ui.info("→ plan mode off (full code mode)")
            return
        self._goto("plan")

    def _cmd_approve(self):
        if not self.plan_mode:
            ui.warn("not in plan mode — nothing to approve")
            return
        self._goto("code")
        ui.info("→ plan approved — implementing it now…")
        self._handle_code("Implement the plan you just proposed, step by step. "
                          "Make the changes now.")

    def _cmd_diff(self, arg: str):
        from diff_write_tool import git_info, git_diff
        folder = self.code_dir or Path.cwd()
        gi = git_info(folder)
        if gi is None:
            ui.warn(f"{folder} is not a git repository (or git unavailable)")
            return
        diff = git_diff(folder)
        if not diff or not diff.strip():
            ui.info(f"no uncommitted changes in {folder} (branch {gi['branch']})")
            return
        ui.render_diff(f"git diff — {folder} ({gi['branch']})", diff)

    def _cmd_doctor(self):
        import importlib.util as ilu
        import sys as _sys
        try:
            installed = self.engine.list_models()
        except Exception:
            installed = []
        mdir = Path(__file__).resolve().parent / "models"
        vm = (mdir / "kokoro-v1.0.onnx").exists() and (mdir / "voices-v1.0.bin").exists()

        def dep(mod):
            return ilu.find_spec(mod) is not None

        checks = [
            (True, "Python", _sys.version.split()[0], True),
            (bool(installed), "Ollama",
             f"reachable · {len(installed)} models" if installed
             else "unreachable — is it running?", True),
            (self.model in installed, f"Model {self.model}",
             "installed" if self.model in installed else "not installed — ollama pull",
             True),
            (dep("faster_whisper"), "STT faster-whisper",
             "ok" if dep("faster_whisper") else "missing", False),
            (dep("kokoro_onnx"), "TTS kokoro-onnx",
             "ok" if dep("kokoro_onnx") else "missing", False),
            (dep("sounddevice"), "Audio sounddevice",
             "ok" if dep("sounddevice") else "missing", False),
            (vm, "Voice models", "present" if vm else "missing — run voice once", False),
            (dep("fastembed"), "RAG fastembed",
             "ok" if dep("fastembed") else "missing (chat-with-files)", False),
            (dep("pyperclip"), "Clipboard pyperclip",
             "ok" if dep("pyperclip") else "missing (/copy)", False),
        ]
        ui.console.print(ui.Text("Echo doctor", style=f"bold {ui.ACCENT}"))
        for ok, label, detail, critical in checks:
            mark, mstyle = ("✓", "green") if ok else (("✗", ui.ERROR) if critical
                                                       else ("!", ui.WARN))
            ui.console.print(ui.Text(f"  {mark} ", style=mstyle)
                             + ui.Text(f"{label:<22}", style="bold")
                             + ui.Text(detail, style="dim"))
        # currently-loaded models (ollama ps) — what's using RAM/VRAM right now
        ui.console.print()
        ui.console.print(ui.Text("Loaded in memory (ollama ps):", style="bold"))
        exe = _ollama_exe()
        if not exe:
            ui.note("  (ollama not found)")
        else:
            try:
                r = subprocess.run([exe, "ps"], capture_output=True, text=True,
                                   timeout=8)
                lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
                if len(lines) <= 1:        # header only = nothing resident
                    ui.note("  none — no model resident (frees VRAM/RAM)")
                else:
                    for ln in lines:
                        ui.console.print(ui.Text("  " + ln, style="dim"))
            except Exception:
                ui.note("  (could not query Ollama)")

        idle = "off" if self.idle_seconds <= 0 else f"{int(self.idle_seconds/60)}m"
        ui.note(f"  · model={self.model} persona={self.persona} route={self.route} "
                f"idle={idle} folder={self.code_dir or Path.cwd()}")

    def _cmd_idle(self, arg: str):
        arg = arg.strip().lower()
        if not arg:
            if not sys.stdin.isatty():
                ui.info("idle auto-unload: off" if self.idle_seconds <= 0
                        else f"idle auto-unload: {self.idle_seconds/60:g} min")
                return
            opts = [("off", "never unload"), ("5", "5 min"), ("10", "10 min"),
                    ("15", "15 min"), ("20", "20 min"), ("30", "30 min"),
                    ("60", "60 min")]
            cur = "off" if self.idle_seconds <= 0 else str(int(self.idle_seconds / 60))
            chosen = ui.pick(opts, current=cur, title="Idle auto-unload")
            if not chosen:
                return
            arg = chosen
        if arg in ("off", "0", "none", "disable"):
            self.idle_seconds = 0
            _save_state(idle_minutes=0)
            if self._idle:
                self._idle.stop()
                self._idle = None
            ui.info("idle auto-unload: off")
            return
        try:
            mins = float(arg)
        except ValueError:
            ui.error("usage: /idle <minutes> | off")
            return
        if mins <= 0:
            self._cmd_idle("off")
            return
        self.idle_seconds = mins * 60
        _save_state(idle_minutes=mins)
        if self._idle:
            self._idle.timeout = self.idle_seconds
            self._idle.touch()
        else:
            self._idle = _IdleUnloader(self, self.idle_seconds)
            self._idle.start()
            self._idle_wake = False
        ui.info(f"idle auto-unload: {mins:g} min")

    def _cmd_persona(self, arg: str):
        if not arg:
            if not sys.stdin.isatty():
                for name in self.personas:
                    cur = "●" if name == self.persona else " "
                    ui.console.print(ui.Text(f" {cur} ", style=ui.ACCENT) + ui.Text(name))
                return
            opts = [(n, (self.personas[n][:36] + "…") if len(self.personas[n]) > 36
                     else self.personas[n]) for n in self.personas]
            chosen = ui.pick(opts, current=self.persona, title="Select a persona")
            if not chosen or chosen == self.persona:
                return
            arg = chosen
        if arg not in self.personas:
            ui.error(f"unknown persona '{arg}'. /persona to list.")
            return
        self.persona = arg
        _save_state(persona=arg)
        self.chat_history[0] = self._Message(role=self._Role.SYSTEM,
                                             content=self._chat_system())
        ui.info(f"→ persona: {arg}")

    def _cmd_voice(self, arg: str):
        if not arg:
            self._goto("voice")
            return
        name = arg.strip()
        try:
            vc.VOICE_FILE.write_text(name + "\n", encoding="utf-8")
        except OSError:
            pass
        self.voice_id = name
        _save_state(voice=name)
        ui.info(f"→ voice set to {name}")

    def _cmd_copy(self, arg: str):
        if not self.last_reply:
            ui.warn("nothing to copy yet")
            return
        text = self.last_reply
        if arg.strip().isdigit():
            blocks = re.findall(r"```[^\n]*\n(.*?)```", self.last_reply, re.DOTALL)
            n = int(arg.strip())
            if 1 <= n <= len(blocks):
                text = blocks[n - 1]
            else:
                ui.warn(f"no code block {n}")
                return
        if _to_clipboard(text):
            ui.info("copied to clipboard")
        else:
            ui.warn("clipboard unavailable (install pyperclip)")

    def _cmd_save(self, arg: str):
        path = Path(arg.strip()) if arg.strip() else \
            Path.cwd() / f"echo-transcript-{datetime.now():%Y%m%d-%H%M%S}.md"
        try:
            lines = []
            for role, content in self.transcript:
                lines.append(f"### {'You' if role=='you' else 'Echo'}\n\n{content}\n")
            path.write_text("\n".join(lines), encoding="utf-8")
            ui.info(f"saved transcript → {path}")
        except OSError as exc:
            ui.error(f"save failed: {exc}")

    def _cmd_index(self, arg: str):
        folder = arg.strip().strip('"') or (str(self.code_dir) if self.code_dir else ".")
        try:
            from rag_index import LocalRAG
            rag = LocalRAG(folder)
            ui.status_line(f"indexing {rag.folder} …")
            n = rag.index(progress=None)
            self._rag = rag
            ui.info(f"indexed {n} chunks from {rag.folder}. Ask with /files <question>.")
        except Exception as exc:
            ui.error(f"index failed: {exc}")

    def _cmd_files(self, arg: str):
        rag = getattr(self, "_rag", None)
        if rag is None:
            ui.warn("no index yet — run /index <folder> first")
            return
        q = arg.strip()
        if not q:
            ui.warn("usage: /files <question>")
            return
        hits = rag.query(q, k=5)
        if not hits:
            ui.warn("no relevant content found")
            return
        ctx = "\n\n".join(f"[{h['path']}]\n{h['text']}" for h in hits)
        prompt = (f"Answer using ONLY these excerpts from the user's files, and cite "
                  f"the [path] for each claim.\n\n{ctx}\n\nQuestion: {q}")
        hist = [self._Message(role=self._Role.SYSTEM, content=self._chat_system()),
                self._Message(role=self._Role.USER, content=prompt)]
        self._maybe_wake_note()
        raw = ui.stream_reply(self.engine, hist, model=self.model, think=False)
        self.last_reply = ui.strip_think(raw)

    # -- main loop -------------------------------------------------------
    def run(self) -> int:
        ui.console.print()
        sm, sd_dir = self._pending
        if sm == "code":
            self._build_code(sd_dir)
            self.mode = "code"
            self._label = "code"
            ui.set_mode("code")
        elif sm == "voice":
            self._goto("voice")
        self.banner()
        ui.console.print()
        ui.set_active_model(self.model)

        self._idle = None
        if self.idle_seconds > 0:
            self._idle = _IdleUnloader(self, self.idle_seconds)
            self._idle.start()
        self._idle_wake = False

        while True:
            raw = ui.read_user_input()
            if raw is not None and self._idle:
                self._idle_wake = self._idle.unloaded   # idle-unloaded while waiting?
                self._idle.touch()
            # reconcile Shift+Tab cycle changes that happened during the prompt
            if ui.get_mode() != self._label:
                self._goto(ui.get_mode())
            if raw is None:
                ui.note("Goodbye, sir. (unloading model…)")
                break
            user = raw.strip()

            if self.mode == "voice" and not user.startswith("/"):
                try:
                    self._handle_voice(raw.strip("\n"))
                except Exception as exc:
                    ui.error(str(exc))
                continue
            if not user:
                continue

            low = user.lower()
            head = low.split()[0]
            rest = user[len(user.split()[0]):].strip()

            if head in ("/quit", "/exit", "/q"):
                ui.note("Goodbye, sir. (unloading model…)")
                break
            if head == "/help":
                self._help()
                continue
            if head == "/chat":
                self._goto("chat"); continue
            if head == "/code":
                if rest:
                    self.plan_mode = False
                    self._build_code(rest)                 # fresh ctx, new folder
                    self.mode = "code"; self._label = "code"; ui.set_mode("code")
                    ui.info(f"→ code mode (folder: {self.code_dir})")
                else:
                    self._goto("code")
                continue
            if head == "/voice":
                self._cmd_voice(rest); continue
            if head == "/plan":
                self._cmd_plan(rest); continue
            if head in ("/approve", "/go"):
                self._cmd_approve(); continue
            if head == "/model":
                self._cmd_model(rest); continue
            if head == "/route":
                self._cmd_route(rest); continue
            if head == "/idle":
                self._cmd_idle(rest); continue
            if head == "/persona":
                self._cmd_persona(rest); continue
            if head == "/copy":
                self._cmd_copy(rest); continue
            if head == "/save":
                self._cmd_save(rest); continue
            if head == "/index":
                self._cmd_index(rest); continue
            if head == "/files":
                self._cmd_files(rest); continue
            if head == "/diff":
                self._cmd_diff(rest); continue
            if head == "/doctor":
                self._cmd_doctor(); continue
            if head == "/cwd":
                ui.note(f"folder: {self.code_dir or Path.cwd()}"); continue
            if head == "/debug":
                self.debug = not self.debug
                _setup_logging(self.debug)
                ui.info(f"debug logging {'on' if self.debug else 'off'}"); continue
            if head == "/resume":
                self._resume(); continue
            if head == "/clear":
                self._clear(); continue
            if head == "/forget":
                self._forget(); continue
            if head.startswith("/"):
                ui.warn(f"unknown command {head} — /help"); continue

            ui.echo_prompt(user)
            try:
                if self.mode == "code":
                    self._handle_code(user)
                else:
                    self._handle_chat(user)
            except KeyboardInterrupt:
                ui.note("· interrupted")
            except Exception as exc:
                _friendly_error(exc, self.model)
        return 0

    def _help(self):
        ui.print_help(
            "[bold]chat / code / voice[/bold] — Shift+Tab cycles modes\n"
            "[bold]/code [folder][/bold]  work on files in a folder\n"
            "[bold]/plan[/bold] read-only planning · [bold]/approve[/bold] carry the plan out\n"
            "[bold]/diff[/bold] show git changes · [bold]/doctor[/bold] health check\n"
            "[bold]/voice [name][/bold]   voice mode / set Kokoro voice\n"
            "[bold]/model [id][/bold]     list or switch model\n"
            "[bold]/route auto|off[/bold] auto-pick fast vs big model\n"
            "[bold]/idle <min>|off[/bold] auto-unload model after N min idle\n"
            "[bold]/persona [name][/bold] switch persona\n"
            "[bold]/index <dir>[/bold] · [bold]/files <q>[/bold]  chat with your files\n"
            "[bold]@path[/bold] inlines a file · [bold]/copy [n][/bold] · [bold]/save[/bold]\n"
            "[bold]/resume /clear /forget[/bold]  memory · [bold]/debug[/bold] · [bold]/quit[/bold]")

    def _resume(self):
        if not self.session or not getattr(self.session, "messages", None):
            ui.note("no stored history"); return
        for m in self.session.messages[-10:]:
            who = "You" if getattr(m, "role", "") == "user" else "Echo"
            ui.console.print(ui.Text(f"{who}: ", style="dim")
                             + ui.Text(getattr(m, "content", "")[:200]))

    def _clear(self):
        self.chat_history = [self._Message(role=self._Role.SYSTEM,
                                           content=self._chat_system())]
        self.transcript.clear()
        if self.store:
            try:
                from uuid import uuid4
                uid = f"cli:{getpass.getuser()}:{uuid4().hex[:6]}"
                self.session = self.store.get_or_create(uid, channel="cli",
                                                        channel_user_id=getpass.getuser(),
                                                        display_name=getpass.getuser())
            except Exception:
                pass
        ui.info("conversation cleared")

    def _forget(self):
        self._clear()
        ui.info("forgotten — starting fresh")


# --------------------------------------------------------------------------
# module helpers
# --------------------------------------------------------------------------
class _safe_indicator:
    def __enter__(self):
        try:
            self._cm = ui.recording_indicator() if hasattr(ui, "recording_indicator") else None
        except Exception:
            self._cm = None
        if self._cm:
            return self._cm.__enter__()
        ui.status_line("listening…")
        return None

    def __exit__(self, *a):
        if self._cm:
            try:
                self._cm.__exit__(*a)
            except Exception:
                pass
        return False


def _to_clipboard(text: str) -> bool:
    try:
        import pyperclip
        pyperclip.copy(text)
        return True
    except Exception:
        pass
    try:
        p = subprocess.run(["clip"], input=text.encode("utf-16-le"), shell=True)
        return p.returncode == 0
    except Exception:
        return False


def _friendly_error(exc: Exception, model: str):
    msg = str(exc).lower()
    if "memory" in msg or "out of" in msg or "vram" in msg or "cuda" in msg:
        ui.error(f"the model ran out of memory. Try a smaller model: /model {FAST_MODEL}")
    elif "connection" in msg or "refused" in msg or "11434" in msg:
        ui.error("can't reach Ollama. Is it running? Try: ollama serve")
    else:
        ui.error(f"{exc}")
    logging.getLogger("echo-x").exception("turn failed")


def _setup_logging(debug: bool):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    lvl = logging.DEBUG if debug else logging.WARNING
    logging.basicConfig(
        level=lvl, force=True,
        filename=str(LOG_DIR / f"echo-x-{datetime.now():%Y%m%d}.log"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s")


def _ensure_environment(engine, model):
    """Self-healing: check Ollama up + model installed (interactive)."""
    if not sys.stdin.isatty():
        return
    try:
        models = engine.list_models()
    except Exception:
        ui.warn("Ollama doesn't seem to be running.")
        if (input("  Start it now? [Y/n] ").strip().lower() or "y") in ("y", "yes"):
            try:
                subprocess.Popen(["ollama", "serve"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                import time
                for _ in range(20):
                    time.sleep(1)
                    try:
                        engine.list_models(); break
                    except Exception:
                        continue
            except FileNotFoundError:
                ui.error("ollama not found on PATH.")
        try:
            models = engine.list_models()
        except Exception:
            models = []
    if models and model not in models:
        ui.warn(f"model '{model}' isn't installed.")
        if (input(f"  Pull it now (ollama pull {model})? [Y/n] ").strip().lower()
                or "y") in ("y", "yes"):
            subprocess.run(["ollama", "pull", model])


def _do_update():
    src = r"C:\OpenJarvis\src"
    venv = r"C:\OpenJarvis\src\.venv\Scripts\python.exe"
    print("Updating OpenJarvis…")
    subprocess.run(["git", "-C", src, "fetch", "--tags"], check=False)
    subprocess.run(["uv", "pip", "install", "--python", venv, "faster-whisper",
                    "kokoro-onnx", "soundfile", "sounddevice", "prompt_toolkit",
                    "pyperclip", "fastembed"], check=False)
    print("Done. (To move to a newer release, checkout its tag in", src, ")")


_CTRL_HANDLERS = []  # keep ctypes callbacks alive for the process lifetime


def _ollama_exe():
    """Resolve the ollama executable path, or None."""
    import shutil
    exe = shutil.which("ollama")
    if exe:
        return exe
    cand = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama",
                        "ollama.exe")
    return cand if os.path.exists(cand) else None


def _stop_models(models):
    """Unload the given Ollama models so they stop using RAM/VRAM."""
    models = {m for m in (models or []) if m}
    if not models:
        return
    exe = _ollama_exe()
    if not exe:
        return
    for m in models:
        try:
            subprocess.run([exe, "stop", m], timeout=10,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass


class _IdleUnloader(threading.Thread):
    """Background watcher: unload the model after `timeout` seconds of no input.

    Context is unaffected (it lives in the app); the next message simply reloads
    the model via the normal generate call and continues from where you left off.
    """

    def __init__(self, app, timeout: float = IDLE_UNLOAD_SECONDS, poll: float = 15.0):
        super().__init__(daemon=True)
        self.app = app
        self.timeout = timeout
        self.poll = poll
        self.last = time.time()
        self.unloaded = False
        self._stop = threading.Event()

    def touch(self):
        self.last = time.time()
        self.unloaded = False

    def stop(self):
        self._stop.set()

    def run(self):
        while not self._stop.wait(self.poll):
            if not self.unloaded and (time.time() - self.last) >= self.timeout:
                # silent (a print would corrupt the active prompt); the main
                # thread prints a 'reloading' note on the next message.
                _stop_models(getattr(self.app, "_used", None) or {self.app.model})
                self.unloaded = True


def _install_exit_cleanup(app):
    """Unload models on normal exit, Ctrl+C, AND the window close (X) button."""
    import atexit
    state = {"done": False}

    def cleanup():
        if state["done"]:
            return
        state["done"] = True
        idle = getattr(app, "_idle", None)
        if idle:
            try:
                idle.stop()
            except Exception:
                pass
        _stop_models(getattr(app, "_used", None) or {getattr(app, "model", None)})

    atexit.register(cleanup)
    if os.name == "nt":
        try:
            import ctypes
            HANDLER = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)

            def _handler(ctrl_type):  # CTRL_C=0 BREAK=1 CLOSE=2 LOGOFF=5 SHUTDOWN=6
                cleanup()
                return False           # let default handling terminate the process

            cb = HANDLER(_handler)
            _CTRL_HANDLERS.append(cb)
            ctypes.windll.kernel32.SetConsoleCtrlHandler(cb, True)
        except Exception:
            pass
    return cleanup


def main() -> int:
    ap = argparse.ArgumentParser(prog="echo-x", description="Unified Echo console")
    ap.add_argument("--mode", choices=["chat", "code", "voice"], default="chat")
    ap.add_argument("dir", nargs="?", default=None, help="folder for code mode")
    ap.add_argument("--version", action="version", version=f"echo-x {__version__}")
    ap.add_argument("--setup", action="store_true", help="first-run setup wizard")
    ap.add_argument("--update", action="store_true", help="update OpenJarvis + deps")
    ap.add_argument("--idle", type=float, default=None,
                    help="idle auto-unload minutes (0 = off); persists")
    args = ap.parse_args()

    if args.update:
        _do_update()
        return 0

    _setup_logging(False)

    try:
        app = EchoApp(args.mode, args.dir)
    except Exception as exc:
        ui.error(f"Startup failed: {exc}")
        return 1

    if args.idle is not None:
        mins = max(0.0, args.idle)
        app.idle_seconds = mins * 60
        _save_state(idle_minutes=mins)

    cleanup = _install_exit_cleanup(app)
    if args.setup:
        _run_setup(app)

    _ensure_environment(app.engine, app.model)
    try:
        return app.run()
    finally:
        cleanup()


def _run_setup(app: "EchoApp"):
    ui.info("Setup — press Enter to keep the current value.")
    try:
        models = app.engine.list_models()
    except Exception:
        models = []
    if models:
        ui.note("models: " + ", ".join(models))
    m = input(f"  model [{app.model}]: ").strip()
    if m:
        app.model = m
    p = input(f"  persona [{app.persona}] ({', '.join(app.personas)}): ").strip()
    if p in app.personas:
        app.persona = p
    v = input(f"  voice [{app.voice_id}]: ").strip()
    if v:
        app.voice_id = v
        try:
            vc.VOICE_FILE.write_text(v + "\n", encoding="utf-8")
        except OSError:
            pass
    _save_state(model=app.model, persona=app.persona, voice=app.voice_id)
    app.chat_history[0] = app._Message(role=app._Role.SYSTEM, content=app._chat_system())
    app._update_context_window()
    ui.info("setup saved.")


if __name__ == "__main__":
    raise SystemExit(main())
