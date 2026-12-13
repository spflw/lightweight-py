"""Verify the genuine standard-user token and run only offline Windows CLI fixtures."""
from __future__ import annotations

import csv
import importlib.metadata
import os
import subprocess
import sys
from pathlib import Path

EDITION = "lightweight"
BAD_IDENTITY, BAD_ENVIRONMENT, PRIVATE_STATE, FILE_LOCKS, JOB_TREE, SOURCE_CLI = range(40, 46)
TESTS = {
    "test_windows_private_state.py": PRIVATE_STATE,
    "test_filelocks.py": FILE_LOCKS,
    "test_windows_job_runtime.py": JOB_TREE,
}


def main() -> int:
    if sys.platform != "win32" or len(sys.argv) != 3:
        return BAD_IDENTITY
    expected_sid, bash = sys.argv[1:]
    if any(key.upper().startswith(("GITHUB_", "RUNNER_")) for key in os.environ):
        return BAD_ENVIRONMENT

    def identity(flag: str) -> list[list[str]]:
        whoami = Path(os.environ["SystemRoot"]) / "System32" / "whoami.exe"
        result = subprocess.run([str(whoami), flag, "/fo", "csv", "/nh"],
                                capture_output=True, check=True, timeout=10)
        return list(csv.reader(result.stdout.decode("utf-8", "replace").splitlines()))

    try:
        users = identity("/user")
        groups = {field for row in identity("/groups") for field in row if field.startswith("S-1-")}
        if (len(users) != 1 or expected_sid not in users[0] or not {"S-1-5-32-545", "S-1-16-8192"} <= groups
                or "S-1-5-32-544" in groups):
            return BAD_IDENTITY
    except Exception:
        return BAD_IDENTITY

    root = Path(__file__).resolve().parent
    for name, result in TESTS.items():
        try:
            subprocess.run([sys.executable, "-I", "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                            str(root / "tests" / name)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=100)
        except Exception:
            return result
    result = SOURCE_CLI
    try:
        sys.path.insert(0, str(root))
        from windows_smoke import SmokeStage, smoke

        def step(stage: SmokeStage) -> None:
            nonlocal result
            result = int(stage)

        smoke([sys.executable, "-I", "-B", "-m", "freehand"], EDITION,
              importlib.metadata.version("freehand-ai"), Path(bash), diagnostic=step,
              verified_windows_profile=True)
    except Exception:
        return result
    return 0


if __name__ == "__main__":
    sys.exit(main())
