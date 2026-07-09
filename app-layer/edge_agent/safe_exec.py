from __future__ import annotations

import subprocess
from dataclasses import dataclass


@dataclass(frozen=True)
class CommandResult:
    argv: list[str]
    returncode: int
    stdout: str
    stderr: str
    skipped: bool = False


class SafeRunner:
    def __init__(self, dry_run: bool = True, timeout_sec: float = 5.0) -> None:
        self.dry_run = dry_run
        self.timeout_sec = timeout_sec

    def run(self, argv: list[str], allow_failure: bool = True) -> CommandResult:
        if not argv or any(not isinstance(part, str) or not part for part in argv):
            raise ValueError("argv must be a non-empty list of strings")

        if self.dry_run:
            return CommandResult(argv=argv, returncode=0, stdout="", stderr="", skipped=True)

        completed = subprocess.run(
            argv,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=self.timeout_sec,
        )
        if completed.returncode != 0 and not allow_failure:
            raise RuntimeError(
                f"command failed rc={completed.returncode}: {argv}: {completed.stderr.strip()}"
            )
        return CommandResult(
            argv=argv,
            returncode=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )

    def capture(self, argv: list[str]) -> CommandResult:
        previous = self.dry_run
        self.dry_run = False
        try:
            return self.run(argv, allow_failure=True)
        except (FileNotFoundError, subprocess.SubprocessError, OSError) as exc:
            return CommandResult(argv=argv, returncode=127, stdout="", stderr=str(exc))
        finally:
            self.dry_run = previous
