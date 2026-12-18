"""The exit-code contract SKILL.md relies on, through the real command line (no network)."""
import json
import shutil

import pytest

from conftest import ROOT

import hunt_common as hc

GOOD = "DeviceInfo | where Timestamp > ago(1d) | project Timestamp, DeviceId, ReportId"

CASES = [  # script, args, stdin, exit code, text expected in the output
    ("adx_query.py", [".drop table DeviceInfo"], "", hc.EXIT_USAGE, "refused .drop"),
    ("mde_hunt.py", ["DeviceInfo | where Timestamp > ago(60d)"], "", hc.EXIT_USAGE, "--timespan P61D"),
    ("mde_hunt.py", ["--timespan", "P1M", "DeviceInfo"], "", hc.EXIT_USAGE, "whole days"),
    ("mde_hunt.py", [], "", hc.EXIT_USAGE, "no query given"),
    ("mde_hunt.py", ["--lint", GOOD], "", hc.EXIT_OK, "[lint: 0"),
    ("adx_query.py", ["--lint", "DeviceInfo"], "", 1, "SCOPE"),
    ("mde_hunt.py", ["DeviceInfo | take 1"], "", hc.EXIT_NOT_CONFIGURED, "not configured"),
    ("adx_query.py", ["DeviceInfo | take 1"], "", hc.EXIT_NOT_CONFIGURED, "not configured"),
    ("mde_hunt.py", ["--doctor"], "", hc.EXIT_NOT_CONFIGURED, "mde: not configured"),
    ("adx_query.py", ["--doctor"], "", hc.EXIT_NOT_CONFIGURED, "adx: not configured"),
    ("mde_hunt.py", ["--coverage", "0"], "", hc.EXIT_USAGE, "whole number of days"),
    ("mde_hunt.py", ["-f", "/nonexistent/q.kql"], "", hc.EXIT_USAGE, "query file not found"),
    ("mde_hunt.py", ["let lookback = 45d; T | where Timestamp > ago(lookback)"], "",
     hc.EXIT_USAGE, "--timespan P46D"),
]


@pytest.mark.parametrize("script,args,stdin,code,text", CASES,
                         ids=[f"{c[0]}:{c[3]}:{c[4]}" for c in CASES])
def test_exit_code_contract(cli, script, args, stdin, code, text):
    r = cli(script, *args, stdin=stdin)
    assert r.returncode == code, r.stderr
    assert text in r.stdout + r.stderr


@pytest.mark.parametrize("script", ["mde_hunt.py", "adx_query.py"])
def test_env_example_configures_nothing(cli, tmp_path, script):
    """Copying .env.example unchanged must leave every lane 'not configured', not 'broken'."""
    shutil.copy(ROOT / ".env.example", tmp_path / ".env")
    assert cli(script, "--doctor").returncode == hc.EXIT_NOT_CONFIGURED


def test_audit_log_records_real_calls(cli, tmp_path, monkeypatch):
    """HUNT_AUDIT_LOG: one line per call with the real exit code and whether a query was sent."""
    log = tmp_path / "audit.jsonl"
    monkeypatch.setenv("HUNT_AUDIT_LOG", str(log))
    cli("adx_query.py", ".drop table DeviceInfo")
    cli("mde_hunt.py", "--lint", "DeviceInfo")
    cli("mde_hunt.py", "DeviceInfo | take 1")
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    assert [(x["script"], x["exit"], x["sent"]) for x in lines] == [
        ("adx_query.py", hc.EXIT_USAGE, False),           # refused before any connection
        ("mde_hunt.py", 1, False),                        # lint finding, offline
        ("mde_hunt.py", hc.EXIT_NOT_CONFIGURED, False),   # stopped before sending
    ]
    assert lines[0]["query"] == ".drop table DeviceInfo"
