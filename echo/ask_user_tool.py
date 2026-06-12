"""ask_user tool — lets the code-mode agent pause and ask the user a question.

The actual prompting is delegated to an injected ``ask_fn(question, options)``
supplied by the app, so this tool stays decoupled from UI/voice details. The
app's ask_fn is mode-aware: in text it shows numbered options + a "type
something else" entry; in voice it speaks the question and listens.
"""
from __future__ import annotations

from typing import Any

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec


@ToolRegistry.register("ask_user")
class AskUserTool(BaseTool):
    """Ask the user a clarifying question and return their answer."""

    tool_id = "ask_user"

    def __init__(self, ask_fn=None) -> None:
        self._ask_fn = ask_fn

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="ask_user",
            description=(
                "Ask the user a clarifying question when you are unsure how to "
                "proceed, then continue using their answer. Optionally provide a "
                "short list of discrete choices."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "question": {"type": "string",
                                 "description": "The question to ask the user."},
                    "options": {"type": "array", "items": {"type": "string"},
                                "description": "Optional discrete choices."},
                },
                "required": ["question"],
            },
            category="interaction",
            timeout_seconds=3600,
        )

    def execute(self, **params: Any) -> ToolResult:
        question = str(params.get("question", "")).strip()
        options = params.get("options") or []
        if not isinstance(options, list):
            options = []
        if not question:
            return ToolResult(tool_name="ask_user", content="No question provided.",
                              success=False)
        if self._ask_fn is None:
            return ToolResult(tool_name="ask_user",
                              content="Cannot ask the user in this context.",
                              success=False)
        try:
            answer = self._ask_fn(question, [str(o) for o in options])
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer is None or str(answer).strip() == "":
            return ToolResult(tool_name="ask_user",
                              content="(user did not provide an answer)",
                              success=True)
        return ToolResult(tool_name="ask_user", content=str(answer).strip(),
                          success=True)
