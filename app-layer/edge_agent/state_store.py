from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


def write_json_atomic(path: str, payload: dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    wrapped = {"written_at": time.time(), **payload}
    tmp.write_text(json.dumps(wrapped, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, target)


def read_json_file(path: str) -> dict[str, Any] | None:
    try:
        with Path(path).open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        return payload if isinstance(payload, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def read_jsonl_tail(path: str, limit: int = 20) -> list[dict[str, Any]]:
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []

    entries: list[dict[str, Any]] = []
    for line in lines[-max(limit, 0) :]:
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            entries.append(payload)
    return entries


def append_jsonl_rotating(
    path: str,
    payload: dict[str, Any],
    max_bytes: int = 262144,
    keep_lines: int = 1000,
) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        if target.exists() and target.stat().st_size >= max_bytes:
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_text("\n".join(lines[-max(keep_lines, 1) :]) + "\n", encoding="utf-8")
            os.replace(tmp, target)
    except OSError:
        pass
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
