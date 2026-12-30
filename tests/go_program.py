"""Running the real backup program (backup/) from a test.

A test that needs it is marked `needs_program`, and is skipped unless RUNLOG_BACKUP_BIN names a
built binary. CI builds one first; backup/README.md has the two commands.
"""

import os
import subprocess
from pathlib import Path

import pytest

BIN = os.environ.get("RUNLOG_BACKUP_BIN")

needs_program = pytest.mark.skipif(
    not BIN, reason="RUNLOG_BACKUP_BIN is not set: build backup/ and point it at the binary"
)


def program(*args: str) -> subprocess.CompletedProcess:
    """Run the real program with only the settings it is given: nothing from the environment."""
    return subprocess.run(
        [str(Path(BIN).resolve()), *args],
        capture_output=True,
        text=True,
        env={"PATH": os.environ.get("PATH", "")},
        timeout=60,
    )


def back_up(data_dir: Path, destination: Path) -> None:
    """Back up a data folder (the database and data/raw/) into `destination`."""
    result = program("run", "--data", str(data_dir), "--to", str(destination))
    assert result.returncode == 0, result.stderr


def restore(source: Path, data_dir: Path) -> None:
    """Fill an empty data folder from the newest backup in `source`."""
    result = program("restore", "--from", str(source), "--to", str(data_dir))
    assert result.returncode == 0, result.stderr
