"""Load the pinned Python baseline from local Git history for comparison tests."""

import atexit
import io
import os
import subprocess
import sys
import tarfile
import tempfile
from functools import lru_cache
from pathlib import Path

REVISION = "177a996d4b6c53ffa276c14eb065367fefad52f1"
REPO = Path(__file__).resolve().parents[2]


@lru_cache(maxsize=1)
def load_reference():
    # Partial clones must fail locally instead of starting a fetch. Ignore
    # replace refs so the benchmark always compares the published revision.
    cmd = [
        "git",
        "--no-replace-objects",
        "-C",
        str(REPO),
        "archive",
        "--format=tar",
        REVISION,
        "--",
        "*.py",
        "taskmgr.png",
        "LICENSE",
        "README.md",
    ]
    try:
        archive = subprocess.check_output(
            cmd,
            env=dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL=""),
            stderr=subprocess.PIPE,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(
            f"Historical comparisons require a local Git clone containing {REVISION}."
        ) from error

    tmp = tempfile.TemporaryDirectory(prefix="ctm-reference-")
    atexit.register(tmp.cleanup)
    root = Path(tmp.name)
    # Materialize only files in the root or tests directory. Do not follow
    # archived symlinks or let tar select a destination outside this tree.
    (root / "tests").mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive)) as members:
        for entry in members:
            if not entry.isfile():
                continue
            filename = Path(entry.name)
            if filename.parent not in (Path("."), Path("tests")):
                raise ValueError(f"Unexpected reference file {entry.name}")
            (root / filename).write_bytes(members.extractfile(entry).read())
    sys.path[:0] = [str(root), str(root / "tests")]
    return root
