"""Shared fixtures. Run: uv run --with pytest --with httpx --with tabulate pytest -q tests/"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))


def uv_run(script: Path, *args, stdin: str = "", env: dict | None = None):
    return subprocess.run(["uv", "run", "--quiet", str(script), *args], input=stdin,
                          capture_output=True, text=True, env=env, timeout=300)


@pytest.fixture
def cli(tmp_path):
    """Run a copied runner with no .env and no lane settings, so the user's own config never leaks in."""
    (tmp_path / "scripts").mkdir()
    for f in SCRIPTS.glob("*.py*"):
        shutil.copy(f, tmp_path / "scripts" / f.name)

    def run(script, *args, stdin=""):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("MDE_", "ADX_"))}
        return uv_run(tmp_path / "scripts" / script, *args, stdin=stdin, env=env)
    return run
