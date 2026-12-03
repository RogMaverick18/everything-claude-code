"""Cross-platform Claude Code PostToolUse verification & secret-hygiene gate (Python stdlib)."""

from __future__ import annotations

import json
import py_compile
import re
import sys
from pathlib import Path

SECRET_PATTERNS = (
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"ghp_[A-Za-z0-9]{30,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
)


def main() -> int:
    raw = sys.stdin.read().strip()
    if not raw:
        return 0

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return 0

    tool_input = payload.get("tool_input") or {}
    file_path = tool_input.get("file_path") or tool_input.get("path")
    if not file_path:
        return 0

    target = Path(file_path)
    if not target.is_file():
        return 0

    try:
        text = target.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return 0

    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            sys.stderr.write(f"[python-verify-gate] Potential secret detected in {target}\n")
            return 2

    if target.suffix == ".py":
        try:
            py_compile.compile(str(target), doraise=True)
        except py_compile.PyCompileError as exc:
            sys.stderr.write(f"[python-verify-gate] Syntax error in {target}: {exc}\n")
            return 2

    return 0


if __name__ == "__main__":
    sys.exit(main())
