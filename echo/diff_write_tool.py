"""Diff-before-write file tool + git awareness for Echo code mode."""
from __future__ import annotations

import difflib
import subprocess
from pathlib import Path
from typing import Any, List, Optional

from openjarvis.core.types import ToolResult
from openjarvis.tools.file_write import FileWriteTool


class DiffConfirmFileWriteTool(FileWriteTool):
    """file_write that shows a unified diff and asks before writing.

    Keeps the registered name ``file_write`` (the model keeps calling it) but is
    NOT re-registered. Re-runs the parent's safety checks, then delegates the
    actual write to ``super().execute`` so allowed-dir / sensitive-file / size
    guards all still apply.
    """

    tool_id = "file_write"

    def __init__(self, allowed_dirs: Optional[List[str]], confirm_callback,
                 render_diff) -> None:
        super().__init__(allowed_dirs=allowed_dirs)
        self._confirm = confirm_callback
        self._render = render_diff

    def execute(self, **params: Any) -> ToolResult:
        file_path = params.get("path", "")
        if not file_path:
            return ToolResult(tool_name="file_write", content="No path provided.",
                              success=False)
        content = params.get("content")
        if content is None:
            return ToolResult(tool_name="file_write", content="No content provided.",
                              success=False)
        mode = params.get("mode", "write")
        path = Path(file_path)

        from openjarvis.security.file_policy import is_sensitive_file
        if is_sensitive_file(path):
            return ToolResult(tool_name="file_write",
                              content=f"Access denied: {file_path} is sensitive.",
                              success=False)
        if not self._is_path_allowed(path):
            return ToolResult(tool_name="file_write",
                              content=f"Access denied: {file_path} is outside "
                                      "allowed directories.", success=False)

        old = ""
        if path.exists() and path.is_file():
            try:
                old = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                old = ""
        new = (old + content) if mode == "append" else content
        if new == old:
            return ToolResult(tool_name="file_write",
                              content=f"No changes to {file_path}.", success=True)

        diff = "".join(difflib.unified_diff(
            old.splitlines(keepends=True), new.splitlines(keepends=True),
            fromfile=f"a/{path.name}", tofile=f"b/{path.name}"))
        try:
            self._render(str(path), diff or f"(new file) {path.name}\n")
        except Exception:
            pass
        try:
            ok = self._confirm(f"Write changes to {file_path}?")
        except Exception:
            ok = False
        if not ok:
            return ToolResult(tool_name="file_write",
                              content=f"Write to {file_path} cancelled by user.",
                              success=False)
        return super().execute(**params)


def git_info(workdir) -> Optional[dict]:
    """Return {'branch','dirty'} for a git repo, else None. Never raises."""
    try:
        def g(*a):
            return subprocess.run(["git", *a], cwd=str(workdir), capture_output=True,
                                  text=True, timeout=2).stdout.strip()
        if g("rev-parse", "--is-inside-work-tree") != "true":
            return None
        return {"branch": g("rev-parse", "--abbrev-ref", "HEAD") or "(detached)",
                "dirty": bool(g("status", "--porcelain"))}
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        return None


def git_diff(workdir) -> Optional[str]:
    """Return the uncommitted diff (vs HEAD) for a git repo, else None."""
    try:
        for args in (["diff", "HEAD"], ["diff"]):
            r = subprocess.run(["git", "-C", str(workdir), *args],
                               capture_output=True, text=True, timeout=8)
            if r.returncode == 0:
                return r.stdout
        return None
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        return None
