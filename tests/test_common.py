"""hunt_common: pure functions, no network."""
import io
import json
import os
import sys
from datetime import datetime, timezone

import pytest

import hunt_common as hc

NOW = datetime(2026, 10, 18, tzinfo=timezone.utc)


def test_load_env_formats_and_precedence(tmp_path, monkeypatch):
    for v in ("MDE_TENANT", "MDE_CLIENT", "MDE_SECRET"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("MDE_CLIENT", "preset")
    f = tmp_path / ".env"
    f.write_text("# c\nexport MDE_TENANT=t1\nMDE_CLIENT=overridden\nMDE_SECRET='s p'  # x\n")
    hc.load_env(f)
    assert (os.environ["MDE_TENANT"], os.environ["MDE_CLIENT"], os.environ["MDE_SECRET"]) == \
        ("t1", "preset", "s p")


def test_strip_comments_keeps_strings():
    q = 'DeviceNetworkEvents | where RemoteUrl has "http://x" and Timestamp > ago(60d) // note'
    assert hc.strip_comments(q).endswith("ago(60d) ")
    assert hc.strip_comments('where FolderPath has @"C:\\Temp\\" // c') == 'where FolderPath has @"C:\\Temp\\" '


@pytest.mark.parametrize("query,days", [
    ("T | where Timestamp > ago(45d)", 45),
    ("T | where Timestamp > ago(36h)", 1.5),
    ("T | where Timestamp between (datetime(2026-08-19) .. now())", 60),
    ("T // ago(90d)\n| take 1", 0),
    ("T | where Timestamp > ago(60days)", 60),                       # long unit names
    ("let lookback = 60d;\nT | where Timestamp > ago(lookback)", 60),  # let-bound span
    ("T | where Timestamp > now(-60d)", 60),
    ('T | where Timestamp > todatetime("2026-08-19")', 60),
    ('T | where ProcessCommandLine has "sleep 90d" and Timestamp > ago(1d)', 1),  # string ignored
    ("T | where Timestamp > ago(1d) | take 100", 1),                 # plain numbers ignored
])
def test_lookback_days(query, days):
    assert hc.lookback_days(query, NOW) == days


def test_window_guard():
    with pytest.raises(SystemExit) as e:
        hc.check_window("T | where Timestamp > ago(60d)", 30)
    assert e.value.code == hc.EXIT_USAGE
    hc.check_window("T | where Timestamp > ago(60d)", 61)  # wide enough: no exit


@pytest.mark.parametrize("bad", ["30", "P1M", "2024-02-01T08:00:00Z/P30D", "p30d"])
def test_timespan_must_be_whole_days(bad):
    with pytest.raises(SystemExit) as e:
        hc.timespan_days(bad)
    assert e.value.code == hc.EXIT_USAGE


def test_lint():
    bad = hc.lint("DeviceProcessEvents | project FileName", "mde")
    assert [f.split(":")[0] for f in bad] == ["SCOPE", "DETECTION-COLUMNS"]
    good = "DeviceProcessEvents | where Timestamp > ago(1d)\n| project Timestamp, DeviceId, ReportId"
    assert hc.lint(good, "mde") == []
    assert hc.lint("DeviceProcessEvents | where Timestamp > ago(1d)", "adx") == []


@pytest.mark.parametrize("query,expected", [
    ("DeviceInfo | take 1", None),
    (".show tables", ".show"),
    ("  .drop table DeviceInfo", ".drop"),
    ("// sneaky\n.create-merge table T (a:int)", ".create-merge"),
])
def test_mgmt_command(query, expected):
    assert hc.mgmt_command(query) == expected


def test_stdout_cap(capsys):
    hc.emit([{"n": i} for i in range(250)], "json", None, 200)
    cap = capsys.readouterr()
    assert len(json.loads(cap.out)) == 200
    assert "showing 200 of 250" in cap.err and "[250 rows]" in cap.err
    hc.emit([{"n": i} for i in range(250)], "json", None, 0)  # 0 = no cap
    assert len(json.loads(capsys.readouterr().out)) == 250


@pytest.mark.parametrize("name", ["rows.csv", "rows.json"])
def test_out_writes_every_row(tmp_path, name):
    rows = [{"n": i} for i in range(250)]
    out = tmp_path / "results" / name
    hc.emit(rows, "table", str(out), 200)  # format follows the extension, cap does not apply
    text = out.read_text()
    assert (len(json.loads(text)) if name.endswith(".json") else text.count("\n") - 1) == 250


def test_read_query_dash_means_stdin(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("DeviceInfo | take 1"))
    a = type("A", (), {"file": None, "query": ["-"]})()
    assert hc.read_query(a) == "DeviceInfo | take 1"


def test_truncation_flag():
    assert hc.check_truncation([{}] * 99_999, 100_000) == hc.EXIT_OK
    assert hc.check_truncation([{}] * 100_000, 100_000) == hc.EXIT_TRUNCATED


def test_coverage_tables():
    assert "union withsource=Table DeviceProcessEvents,Device*Events " in \
        hc.coverage_query(7, "DeviceProcessEvents,Device*Events")
    with pytest.raises(SystemExit) as e:
        hc.coverage_query(7, "DeviceInfo | take 1")
    assert e.value.code == hc.EXIT_USAGE
