"""Unit tests for the Echo CLI pure logic (no TTY / no Ollama needed)."""
import time
import types

import echo_ui as ui
import diff_write_tool
import ask_user_tool
import rag_index
import echo_app


# ---- echo_ui ------------------------------------------------------------
def test_strip_think():
    assert ui.strip_think("<think>reasoning</think>Hello") == "Hello"
    assert ui.strip_think("leading reasoning</think>Bar") == "Bar"
    assert ui.strip_think("plain text") == "plain text"


def test_tool_signature():
    assert ui.tool_signature("file_read", {"path": "a/b/c.py"}) == "Read(c.py)"
    assert ui.tool_signature("shell_exec", {"command": "ls -la"}).startswith("Bash(")
    assert ui.tool_signature("ask_user", {}) == "Ask(…)"


def test_context_bar():
    ui._LAST_STATS.clear()
    assert ui._context_pct() == -1.0          # nothing yet
    ui.set_context_window(1000)
    ui._LAST_STATS["total_tokens"] = 850
    label, style = ui._context_bar()
    assert "85%" in label and style == ui.WARN
    ui._LAST_STATS.clear()


# ---- diff_write_tool ----------------------------------------------------
def test_diff_outside_dir(tmp_path):
    t = diff_write_tool.DiffConfirmFileWriteTool([str(tmp_path)], lambda q: True,
                                                 lambda p, d: None)
    res = t.execute(path=str(tmp_path.parent / "x.txt"), content="hi")
    assert not res.success and "denied" in res.content.lower()


def test_diff_confirm_yes(tmp_path):
    f = tmp_path / "a.txt"
    t = diff_write_tool.DiffConfirmFileWriteTool([str(tmp_path)], lambda q: True,
                                                 lambda p, d: None)
    res = t.execute(path=str(f), content="hello", create_dirs=True)
    assert res.success and f.read_text(encoding="utf-8") == "hello"


def test_diff_confirm_no(tmp_path):
    f = tmp_path / "a.txt"
    t = diff_write_tool.DiffConfirmFileWriteTool([str(tmp_path)], lambda q: False,
                                                 lambda p, d: None)
    res = t.execute(path=str(f), content="hello", create_dirs=True)
    assert not res.success and not f.exists()


def test_diff_noop(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("same", encoding="utf-8")
    calls = {"n": 0}

    def confirm(q):
        calls["n"] += 1
        return True
    t = diff_write_tool.DiffConfirmFileWriteTool([str(tmp_path)], confirm,
                                                 lambda p, d: None)
    res = t.execute(path=str(f), content="same")
    assert res.success and calls["n"] == 0     # no confirm for a no-op write


# ---- ask_user_tool ------------------------------------------------------
def test_ask_user_returns_answer():
    t = ask_user_tool.AskUserTool(lambda q, o: "blue")
    res = t.execute(question="colour?", options=["red", "blue"])
    assert res.success and res.content == "blue"


def test_ask_user_no_fn():
    t = ask_user_tool.AskUserTool(None)
    res = t.execute(question="?")
    assert not res.success


# ---- rag_index ----------------------------------------------------------
def test_rag_chunks():
    chunks = list(rag_index._chunks("x" * 2000))
    assert len(chunks) >= 2 and all(isinstance(c, str) for c in chunks)


# ---- echo_app -----------------------------------------------------------
def test_personas_defaults():
    p = echo_app._load_personas()
    assert "echo" in p and "tutor" in p and p["echo"]


def test_idle_unloader(monkeypatch):
    calls = []
    monkeypatch.setattr(echo_app, "_stop_models", lambda m: calls.append(set(m)))
    app = types.SimpleNamespace(_used={"qwen3:8b"}, model="qwen3:8b")
    u = echo_app._IdleUnloader(app, timeout=0.3, poll=0.05)
    u.start()
    time.sleep(0.7)
    assert u.unloaded and calls and "qwen3:8b" in calls[0]
    u.touch()                      # a new message resets the idle clock
    assert not u.unloaded
    u.stop()


def test_prompt_renders_and_returns(monkeypatch, tmp_path):
    """Drive the real PromptSession (message + toolbar + completer + keybindings)
    via a pipe input + dummy output — catches TTY-only render bugs."""
    monkeypatch.setattr(ui, "_HISTORY_PATH", tmp_path / "hist")
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    with create_pipe_input() as inp:
        inp.send_text("hello there\n")
        session = ui._build_session(inp=inp, out=DummyOutput())
        result = session.prompt()
    assert result == "hello there"


def test_shift_tab_cycles_through_plan(monkeypatch, tmp_path):
    """Shift+Tab cycles chat -> code -> plan -> voice."""
    monkeypatch.setattr(ui, "_HISTORY_PATH", tmp_path / "hist")
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    ui.set_mode("chat")
    for expected in ("code", "plan", "voice", "chat"):
        with create_pipe_input() as inp:
            inp.send_text("\x1b[Z\n")          # Shift+Tab (BackTab), then Enter
            ui._build_session(inp=inp, out=DummyOutput()).prompt()
        assert ui.get_mode() == expected
    ui.set_mode("chat")


def test_select_model_picker():
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    opts = [("qwen3:8b", "8B"), ("qwen3.5:2b", "2B"), ("llama3:8b", "8B")]
    # number key picks directly
    with create_pipe_input() as inp:
        inp.send_text("2")
        assert ui.pick(opts, current="qwen3:8b", inp=inp,
                       out=DummyOutput()) == "qwen3.5:2b"
    # arrow down then enter (start highlighted on current = index 0)
    with create_pipe_input() as inp:
        inp.send_text("\x1b[B\r")
        assert ui.pick(opts, current="qwen3:8b", inp=inp,
                       out=DummyOutput()) == "qwen3.5:2b"
    # Ctrl+C cancels -> None
    with create_pipe_input() as inp:
        inp.send_text("\x03")
        assert ui.pick(opts, current="qwen3:8b", inp=inp,
                       out=DummyOutput()) is None


def test_route_heuristic():
    ns = types.SimpleNamespace(route="auto", mode="chat", model="qwen3:8b")
    assert echo_app.EchoApp._route_model(ns, "hi") == echo_app.FAST_MODEL
    assert echo_app.EchoApp._route_model(
        ns, "explain in detail how decorators work") == echo_app.BIG_MODEL
    ns.mode = "code"
    assert echo_app.EchoApp._route_model(ns, "x") == echo_app.BIG_MODEL
    ns.route, ns.mode = "fixed", "chat"
    assert echo_app.EchoApp._route_model(ns, "explain") == "qwen3:8b"
