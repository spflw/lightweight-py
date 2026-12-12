"""Lightweight receipts use executor evidence, never a tool description or stdout as proof."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

_SIMPLE = re.compile(r"[a-zA-Z0-9 \t_./=+,:@-]+\Z")


def known_check(command: Any) -> bool:
    if not isinstance(command, str) or not _SIMPLE.fullmatch(command):
        return False
    words = command.split()
    if not words:
        return False
    head = words[0]
    if head == "pytest":
        return True
    if len(words) < 2:
        return False
    action = words[1]
    return ((head == "cargo" and action in {"test", "check", "clippy"})
            or (head in {"go", "npm"} and action == "test")
            or (head in {"python", "python3"} and words[1:3] in (["-m", "pytest"], ["-m", "unittest"]))
            or (head == "uv" and words[1:3] == ["run", "pytest"])
            or (head in {"ruff", "rustfmt"} and action == "--check")
            or (head == "ruff" and action == "check"))


def activity(name: str, args: dict) -> str | None:
    path = args.get("path") or "."
    if name == "read":
        offset, limit = args.get("offset"), args.get("limit")
        start = max(1, offset) if type(offset) is int else 1
        count = min(max(1, limit), 2000) if type(limit) is int else 200
        return f"Reading {path}:{start}–{start + count - 1}"
    if name == "edit":
        return f"Editing {path}"
    if name == "write":
        return f"Writing {path}"
    if name in {"find", "grep"}:
        return f"Searching {path} for {args.get('pattern') or '*'}"
    if name == "view_image":
        return f"Opening image {path}"
    return None


@dataclass
class Evidence:
    changes: int = 0
    passed: int = 0
    failed: int = 0
    timed_out: int = 0
    unknown: int = 0
    pending: bool = False

    def started(self, name: str, args: dict) -> None:
        self.pending = name == "bash" and known_check(args.get("command"))

    def ended(self, event: dict) -> None:
        name = event.get("name")
        if name in {"edit", "write"} and event.get("ok") is True and event.get("changed") is True:
            self.changes += 1
        if name != "bash" or not self.pending:
            return
        self.pending = False
        code = event.get("exit_code")
        if event.get("timed_out") is True:
            self.timed_out += 1
        elif type(code) is int and code != 0:
            self.failed += 1
        elif type(code) is int and code == 0 and event.get("ok") is True:
            self.passed += 1
        else:
            self.unknown += 1

    def receipt(self) -> str:
        parts = []
        if self.changes:
            parts.append(f"{self.changes} file change{'s' if self.changes != 1 else ''} via edit/write")
        checks = ((self.passed, "exited 0"), (self.failed, "failed"), (self.timed_out, "timed out"),
                  (self.unknown + self.pending, "outcome not observed"))
        for count, label in checks:
            if count:
                noun = "check" if count == 1 or label.startswith("outcome") else "checks"
                if count != 1 and label.startswith("outcome"):
                    label = "outcomes not observed"
                parts.append(f"{count} {noun} {label}")
        if not any(count for count, _ in checks):
            parts.append("no recognized checks observed")
        return " · ".join(parts)
