from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from .state_store import append_jsonl_rotating


class CommandLogger:
    def __init__(self, path: str) -> None:
        self.path = Path(path)

    def write(self, entry: dict[str, Any]) -> None:
        payload = {"logged_at": time.time(), **entry}
        append_jsonl_rotating(str(self.path), payload)
