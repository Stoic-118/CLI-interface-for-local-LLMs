"""Shared Claude-Code-style terminal UI for the unified Echo console.

Design (per the approved plan):
  * Bottom-anchored, NON-full-screen prompt (native scrollback/selection preserved).
  * Top & bottom rules around the input, a `❯` arrow, monochrome typing area.
  * Bottom toolbar: left = mode · model · tok/s ; right = context-used meter.
  * Colour map: orange banner box; red errors / amber warnings; green/red diffs;
    orange tool-step markers; blue info notes; neutral grey elsewhere; the
    submitted user line gets a light-grey highlight.
  * Streaming replies with a `thinking…` spinner and a per-reply footer.
  * Shift+Tab cycles modes (chat → code → voice).
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
import time
from pathlib import Path

# UTF-8 so glyphs (❯ ⏺ ⎿ …) encode on Windows even when piped.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.text import Text
from rich.live import Live
from rich.spinner import Spinner
from rich.syntax import Syntax
from rich import box

from prompt_toolkit.completion import Completer, PathCompleter, WordCompleter
from prompt_toolkit.document import Document

# ---- palette ------------------------------------------------------------
ACCENT = "#d97706"          # orange — banner box + tool-step markers only
INFO = "blue"               # blue text — info notes / confirmations
ERROR = "red"
WARN = "yellow"
RULE = "grey50"             # neutral rules / arrow / status text
USER_HL = "on grey30"       # light-grey highlight behind submitted user lines

console = Console()

TOOL_LABELS = {
    "file_read": "Read", "file_write": "Write", "shell_exec": "Bash",
    "repl": "Python", "web_search": "Search", "code_interpreter": "Python",
    "ask_user": "Ask",
}

# The cycle label is shared so the input toolbar + completer can see it.
# One of: chat / code / plan / voice  ("plan" = read-only code mode).
_MODE = {"name": "chat"}
_LAST_STATS: dict = {}
_CTX_WINDOW = {"tokens": 8192}
_ON_CYCLE = {"fn": None}    # callback set by the app for Shift+Tab


def set_mode(name: str) -> None:
    _MODE["name"] = name


def get_mode() -> str:
    return _MODE["name"]


def set_cycle_callback(fn) -> None:
    _ON_CYCLE["fn"] = fn


def set_context_window(tokens: int) -> None:
    if tokens and tokens > 0:
        _CTX_WINDOW["tokens"] = int(tokens)


def set_active_model(name: str) -> None:
    """Update the model shown in the status bar immediately (before a reply)."""
    _LAST_STATS["model"] = name
    _LAST_STATS.setdefault("tok_s", 0.0)


def strip_think(text: str) -> str:
    text = re.sub(r"<think>.*?</think>\s*", "", text, flags=re.DOTALL | re.I)
    text = re.sub(r"^.*?</think>\s*", "", text, flags=re.DOTALL | re.I)
    return text.strip()


# ---- simple printers ----------------------------------------------------
def info(msg: str) -> None:
    console.print(Text(msg, style=INFO))


def warn(msg: str) -> None:
    console.print(Text("⚠ " + msg, style=WARN))


def error(msg: str) -> None:
    console.print(Text("✖ " + msg, style=ERROR))


def note(msg: str) -> None:
    console.print(Text(msg, style="dim"))


def echo_prompt(user: str, glyph: str = "❯") -> None:
    """Echo the submitted user line with a light-grey highlight."""
    console.print(Text(f"{glyph} {user}", style=USER_HL))


def status_line(text: str, glyph: str = "◌") -> None:
    console.print(Text(f"{glyph} {text}", style="dim"))


def recording_indicator():
    """A transient spinner shown while capturing mic audio."""
    return Live(Spinner("dots", text=Text(" listening… (speak now)", style=ACCENT)),
                console=console, refresh_per_second=8, transient=True)


# ---- banner -------------------------------------------------------------
def print_banner(subtitle: str, rows: list[tuple], tips_markup: str) -> None:
    """Orange box + title; plain text inside. rows: (label, value, value_style)."""
    body = Text()
    body.append("Local AI on your machine\n\n")
    for label, value, vstyle in rows:
        body.append(f"  {label:<7} ", style="dim")
        body.append(f"{value}\n", style=vstyle or "")
    body.append("\n  ")
    body.append_text(Text.from_markup(tips_markup))
    console.print(Panel(
        body,
        title=Text("E C H O", style=f"bold {ACCENT}"),
        subtitle=Text(subtitle, style="dim"),
        border_style=ACCENT, box=box.ROUNDED, padding=(1, 2),
    ))


def print_help(rows_markup: str) -> None:
    console.print(Panel(Text.from_markup(rows_markup), border_style=RULE,
                        box=box.ROUNDED, padding=(1, 2), title="commands"))


# ---- live tool-use steps (orange markers) -------------------------------
def tool_signature(tool: str, args: dict) -> str:
    label = TOOL_LABELS.get(tool, tool)
    args = args or {}
    if tool in ("file_read", "file_write"):
        p = str(args.get("path", ""))
        return f"{label}({os.path.basename(p) or p})"
    if tool == "shell_exec":
        cmd = args.get("command") or args.get("cmd") or args.get("script") or ""
        return f"{label}({str(cmd).strip().replace(chr(10), ' ')[:60]})"
    if tool in ("repl", "code_interpreter"):
        return f"{label}(…)"
    if tool == "web_search":
        return f"{label}({str(args.get('query', ''))[:50]})"
    if tool == "ask_user":
        return f"{label}(…)"
    if args:
        return f"{label}({str(next(iter(args.values())))[:50]})"
    return f"{label}()"


def _on_tool_start(event) -> None:
    sig = tool_signature(event.data.get("tool", ""), event.data.get("arguments", {}))
    console.print(Text("⏺ ", style=f"bold {ACCENT}") + Text(sig, style="bold"))


def _on_tool_end(event) -> None:
    d = event.data
    ok = d.get("success", False)
    res = (d.get("result") or "").strip()
    lines = res.splitlines()
    if len(lines) > 1:
        summary = f"{len(lines)} lines"
    elif res:
        summary = lines[0][:80]
    else:
        summary = "done" if ok else "failed"
    console.print(Text("  ⎿  ", style=("green" if ok else ERROR))
                  + Text(summary, style="dim"))


def subscribe_tools(bus) -> None:
    from openjarvis.core.events import EventType
    bus.subscribe(EventType.TOOL_CALL_START, _on_tool_start)
    bus.subscribe(EventType.TOOL_CALL_END, _on_tool_end)


# ---- diff rendering (green/red) -----------------------------------------
def render_diff(path: str, diff: str) -> None:
    console.print(Text("✎ ", style=f"bold {ACCENT}") + Text(path, style="bold"))
    console.print(Syntax(diff, "diff", theme="ansi_dark", word_wrap=True,
                         background_color="default"))


# ---- reply rendering ----------------------------------------------------
def render_reply(answer: str, speaker: str = "Echo") -> None:
    console.print(Text("⏺ ", style=f"bold {ACCENT}") + Text(speaker, style="bold"))
    console.print(Markdown(strip_think(answer) or "(no response)"))
    console.print()


# ---- streaming ----------------------------------------------------------
class _ThinkStream:
    """Track <think>…</think> while streaming: spinner during thought."""

    def __init__(self):
        self.raw = ""
        self._spinner = Spinner("dots", text=Text(" thinking…", style="dim"))

    def feed(self, delta: str) -> None:
        self.raw += delta

    @property
    def in_think(self) -> bool:
        low = self.raw.lower()
        return "<think>" in low and "</think>" not in low

    def visible(self) -> str:
        return strip_think(self.raw)

    def render(self):
        if self.in_think:
            return self._spinner
        vis = self.visible()
        return Text(vis) if vis else self._spinner


def _format_footer(model: str, usage: dict, start: float, first_tok: float) -> Text:
    now = time.perf_counter()
    total = now - start
    n = (usage or {}).get("completion_tokens", 0) or 0
    gen = (now - first_tok) if first_tok else total
    toks = (n / gen) if gen > 0 and n else 0.0
    return Text(f"  {model} · {n} tok · {toks:.1f} tok/s · {total:.1f}s", style="dim")


async def _stream_async(engine, messages, *, model, speaker, think, gen_kw):
    console.print(Text("⏺ ", style=f"bold {ACCENT}") + Text(speaker, style="bold"))
    sm = _ThinkStream()
    usage: dict = {}
    start = time.perf_counter()
    first_tok = 0.0
    interrupted = False
    try:
        with Live(console=console, refresh_per_second=12, transient=True) as live:
            async for chunk in engine.stream_full(messages, model=model,
                                                   think=think, **gen_kw):
                content = getattr(chunk, "content", None)
                if content:
                    if not first_tok:
                        first_tok = time.perf_counter()
                    sm.feed(content)
                    live.update(sm.render())
                u = getattr(chunk, "usage", None)
                if u:
                    usage = u
    except (KeyboardInterrupt, asyncio.CancelledError):
        interrupted = True
    visible = sm.visible()
    console.print(Markdown(visible or "(no response)"))
    if interrupted:
        console.print(Text("  · interrupted (partial answer kept)", style=WARN))
    if usage:
        _LAST_STATS.update({
            "model": model,
            "total_tokens": usage.get("total_tokens", usage.get("prompt_tokens", 0)
                                      + usage.get("completion_tokens", 0)),
            "completion_tokens": usage.get("completion_tokens", 0),
            "tok_s": ((usage.get("completion_tokens", 0) /
                       (time.perf_counter() - first_tok))
                      if first_tok and usage.get("completion_tokens") else 0.0),
            "latency": time.perf_counter() - start,
        })
    console.print(_format_footer(model, usage, start, first_tok))
    console.print()
    return sm.raw


def stream_reply(engine, messages, *, model, speaker="Echo", think=True,
                 temperature=0.7, max_tokens=1024, **extra) -> str:
    """Stream a reply live; return the raw text (incl. <think>) for history.

    Falls back to a single non-streaming generate() if streaming fails or we're
    not on a real terminal.
    """
    gen_kw = {"temperature": temperature, "max_tokens": max_tokens}
    gen_kw.update(extra)
    if not console.is_terminal:
        # piped / tests: no Live, just generate once.
        try:
            result = engine.generate(messages, model=model, **gen_kw)
        except Exception as exc:
            error(f"generation failed: {exc}")
            return ""
        content = result.get("content", "") if isinstance(result, dict) else str(result)
        render_reply(content, speaker)
        return content
    try:
        return asyncio.run(_stream_async(engine, messages, model=model,
                                         speaker=speaker, think=think, gen_kw=gen_kw))
    except Exception:
        # streaming unsupported / errored → non-streaming fallback
        try:
            result = engine.generate(messages, model=model, **gen_kw)
            content = (result.get("content", "") if isinstance(result, dict)
                       else str(result))
            render_reply(content, speaker)
            return content
        except Exception as exc:
            error(f"generation failed: {exc}")
            return ""


def last_stats() -> dict:
    return dict(_LAST_STATS)


# ---- context meter ------------------------------------------------------
def _context_pct() -> float:
    total = _LAST_STATS.get("total_tokens", 0)
    win = _CTX_WINDOW["tokens"] or 8192
    return max(0.0, min(1.0, total / win)) if total else -1.0


def _context_bar() -> tuple[str, str]:
    pct = _context_pct()
    if pct < 0:
        return "ctx --%", RULE
    filled = int(round(pct * 10))
    bar = "█" * filled + "░" * (10 - filled)
    style = WARN if pct >= 0.85 else RULE
    return f"ctx ▕{bar}▏ {int(pct*100)}%", style


# ---- bottom-anchored input (PromptSession) ------------------------------
_SESSION = None
_HISTORY_PATH = Path.home() / ".openjarvis" / "echo_cli_history"


class _EchoCompleter(Completer):
    """Slash commands, @file paths, and code-mode path completion."""

    SLASH = ["/chat", "/code", "/plan", "/approve", "/voice", "/model", "/route",
             "/idle", "/persona", "/diff", "/doctor", "/resume", "/clear", "/forget",
             "/copy", "/save", "/index", "/files", "/debug", "/cwd", "/help", "/quit"]

    def __init__(self):
        super().__init__()
        self._slash = WordCompleter(self.SLASH, sentence=True, ignore_case=True)
        self._path = PathCompleter(expanduser=True)

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if text.lstrip().startswith("/"):
            yield from self._slash.get_completions(document, complete_event)
            return
        # @file completion: complete the token after the last '@'
        at = text.rfind("@")
        if at != -1 and (at == 0 or text[at - 1].isspace()):
            frag = text[at + 1:]
            sub = Document(frag, len(frag))
            yield from self._path.get_completions(sub, complete_event)
            return
        if _MODE["name"] in ("code", "plan"):
            yield from self._path.get_completions(document, complete_event)


def _build_session(inp=None, out=None):
    from prompt_toolkit import PromptSession
    from prompt_toolkit.history import FileHistory
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.formatted_text import FormattedText
    from prompt_toolkit.styles import Style
    from prompt_toolkit.application import get_app

    _HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    kb = KeyBindings()

    @kb.add("s-tab")
    def _(event):  # Shift+Tab cycles modes
        order = ["chat", "code", "plan", "voice"]
        i = order.index(_MODE["name"]) if _MODE["name"] in order else 0
        _MODE["name"] = order[(i + 1) % len(order)]
        if _ON_CYCLE["fn"]:
            try:
                _ON_CYCLE["fn"](_MODE["name"])
            except Exception:
                pass
        event.app.invalidate()

    def _cols():
        try:
            return get_app().output.get_size().columns
        except Exception:
            return 80

    def _message():
        w = max(20, _cols())
        return FormattedText([("class:rule", "─" * w + "\n"), ("class:arrow", "❯ ")])

    def _toolbar():
        w = max(20, _cols())
        st = _LAST_STATS
        mode = _MODE["name"]
        if st:
            left = f" {mode} · {st.get('model','-')} · {st.get('tok_s',0):.0f} tok/s"
        else:
            left = f" {mode} · ready"
        bar, _bstyle = _context_bar()
        right = bar + " "
        pad = max(1, w - len(left) - len(right))
        line = left + " " * pad + right
        return FormattedText([("class:rule", "─" * w + "\n"),
                              ("class:toolbar", line)])

    style = Style.from_dict({
        "rule": "#808080",                       # ptk needs hex/ansi, not 'grey50'
        "arrow": f"{ACCENT} bold",
        "toolbar": "noreverse #808080",
        "bottom-toolbar": "noreverse bg:default",
    })
    session = PromptSession(
        message=_message,
        history=FileHistory(str(_HISTORY_PATH)),
        completer=_EchoCompleter(),
        complete_while_typing=True,
        key_bindings=kb,
        bottom_toolbar=_toolbar,
        style=style,
        input=inp,
        output=out,
    )
    return session


def pick(options, current=None, title="Select", inp=None, out=None):
    """Interactive picker: ↑/↓ + Enter, or number keys 1-9, Esc cancels.

    options: list of (value, annotation). Returns the chosen value, or None.
    Generic — used for /model, /persona, /route, /idle, and ask_user.
    """
    if not options:
        return None
    from prompt_toolkit.application import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import Layout
    from prompt_toolkit.layout.containers import HSplit, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.styles import Style

    state = {"i": 0}
    for j, (mid, _ann) in enumerate(options):
        if mid == current:
            state["i"] = j
            break
    nmax = min(9, len(options))

    def render():
        out_ft = [("class:hint",
                   f" {title} — ↑/↓ + Enter, or press 1-{nmax}, Esc to cancel\n\n")]
        for j, (mid, ann) in enumerate(options):
            sel = j == state["i"]
            arrow = "❯" if sel else " "
            num = f"{j+1}." if j < 9 else "  "
            cur = "  (current)" if mid == current else ""
            row = f" {arrow} {num} {mid}{cur}"
            out_ft.append(("class:sel" if sel else "class:row", row.ljust(40)))
            out_ft.append(("class:seldim" if sel else "class:dim", f"  {ann}\n"))
        return out_ft

    kb = KeyBindings()

    @kb.add("up")
    def _(e):
        state["i"] = (state["i"] - 1) % len(options)

    @kb.add("down")
    def _(e):
        state["i"] = (state["i"] + 1) % len(options)

    @kb.add("enter")
    def _(e):
        e.app.exit(result=options[state["i"]][0])

    @kb.add("escape", eager=True)
    @kb.add("c-c")
    @kb.add("c-d")
    def _(e):
        e.app.exit(result=None)

    for n in range(1, nmax + 1):
        @kb.add(str(n))
        def _(e, n=n):
            e.app.exit(result=options[n - 1][0])

    style = Style.from_dict({
        "hint": "#808080", "row": "", "dim": "#808080",
        "sel": f"{ACCENT} bold", "seldim": ACCENT,
    })
    app = Application(
        layout=Layout(HSplit([Window(FormattedTextControl(render, focusable=True),
                                     height=len(options) + 2)])),
        key_bindings=kb, style=style, full_screen=False, mouse_support=False,
        input=inp, output=out,
    )
    try:
        return app.run()
    except Exception:
        return None


def read_user_input(prefill: str = "") -> str | None:
    """Bottom-anchored input in a TTY; plain prompt when piped/tested."""
    if not sys.stdin.isatty():
        try:
            return input("> ")
        except EOFError:
            return None
    global _SESSION
    try:
        if _SESSION is None:
            _SESSION = _build_session()
        return _SESSION.prompt(default=prefill)
    except (EOFError, KeyboardInterrupt):
        return None
    except Exception:
        try:
            return input("> ")
        except EOFError:
            return None
