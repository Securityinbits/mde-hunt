"""Opt-in live smoke test against YOUR configured lanes. Run before every release:

    HUNT_LIVE=1 uv run --with pytest --with httpx --with tabulate pytest -q tests/test_live.py

Uses the skill's real .env. A lane that is not configured is skipped, a broken one fails.
"""
import json
import os

import pytest

from conftest import SCRIPTS, uv_run

pytestmark = pytest.mark.skipif(os.environ.get("HUNT_LIVE") != "1", reason="set HUNT_LIVE=1")


@pytest.mark.parametrize("script,query", [
    ("mde_hunt.py", "DeviceInfo | where Timestamp > ago(30d) | take 1"),
    ("adx_query.py", "DeviceInfo | take 1"),
])
def test_lane_answers(script, query):
    doctor = uv_run(SCRIPTS / script, "--doctor")
    if doctor.returncode == 3:
        pytest.skip(doctor.stdout.strip())
    assert doctor.returncode == 0, doctor.stderr
    r = uv_run(SCRIPTS / script, "--json", query)
    assert r.returncode == 0, r.stderr
    assert isinstance(json.loads(r.stdout), list)
