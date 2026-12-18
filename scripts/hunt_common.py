"""Shared plumbing for mde_hunt.py and adx_query.py.

Config (.env), query input, output (table / JSON / CSV, row cap, --out), the time-window
guard, lint, the coverage query and the exit-code contract. Standard library only: each
runner declares its own third-party dependencies (PEP 723).
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = SKILL_DIR / ".env"
MAX_ROWS = 200

# Exit-code contract (full table in SKILL.md). Lint: 0 = clean, 1 = findings.
EXIT_OK = 0
EXIT_ERROR = 1           # auth, network, query or service error
EXIT_USAGE = 2           # bad arguments, empty query, window guard, refused command
EXIT_NOT_CONFIGURED = 3  # the lane's settings are missing
EXIT_TRUNCATED = 4       # rows were printed/written, but the service capped the result


def die(msg: str, code: int = EXIT_ERROR) -> None:
    print(msg, file=sys.stderr)
    sys.exit(code)


# --------------------------------------------------------------------------- audit

AUDIT_ENV = "HUNT_AUDIT_LOG"
_query: dict = {"text": None, "sent": False}  # this invocation's query, for the audit line


def run_main(main, script: str) -> None:
    """Run a runner's main(). With HUNT_AUDIT_LOG set, append one JSON line per call: script,
    arguments, the query text, whether it was sent to the service, and the real exit code.
    The eval runner grades on this, not on how an agent happened to write its shell command."""
    code = EXIT_OK
    try:
        main()
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (EXIT_OK if e.code is None else EXIT_ERROR)
        raise
    except BaseException:
        code = EXIT_ERROR
        raise
    finally:
        if os.environ.get(AUDIT_ENV):
            with open(os.environ[AUDIT_ENV], "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"script": script, "args": sys.argv[1:],
                                     "query": _query["text"], "sent": _query["sent"],
                                     "exit": code}) + "\n")


# --------------------------------------------------------------------------- config

def load_env(path: Path = ENV_FILE) -> None:
    """Load `NAME=value` / `export NAME=value` lines from the skill's .env. Set vars win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line)
        if m and not os.environ.get(m.group(1)):
            vals = shlex.split(m.group(2), comments=True)
            os.environ[m.group(1)] = vals[0] if vals else ""


def missing_env(names: tuple[str, ...]) -> list[str]:
    return [n for n in names if not os.environ.get(n)]


def require_env(names: tuple[str, ...], lane: str) -> None:
    missing = missing_env(names)
    if missing:
        die(f"{lane} lane not configured: {', '.join(missing)} unset (env or {ENV_FILE})",
            EXIT_NOT_CONFIGURED)


# --------------------------------------------------------------------------- KQL text

def strip_comments(kql: str, drop_strings: bool = False) -> str:
    """Drop // comments, leaving // inside string literals alone ("http://...").

    drop_strings=True also blanks string contents (the quotes stay), so text inside a
    string can never be mistaken for KQL.
    """
    lines = []
    for line in kql.splitlines():
        out, i, quote, verbatim = [], 0, None, False
        while i < len(line):
            c = line[i]
            if quote:
                if c == "\\" and not verbatim:
                    out.append("" if drop_strings else line[i:i + 2])
                    i += 2
                    continue
                if c == quote:
                    quote = None
                    out.append(c)
                elif not drop_strings:
                    out.append(c)
            elif c in "\"'":
                quote, verbatim = c, i > 0 and line[i - 1] == "@"
                out.append(c)
            elif line.startswith("//", i):
                break
            else:
                out.append(c)
            i += 1
        lines.append("".join(out))
    return "\n".join(lines)


# Any timespan literal counts (ago(60d), let lookback = 60d, now(-60d), 60days): a let-bound
# span can reach ago() indirectly, so every literal is treated as a possible look-back.
_SPAN = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)(days|day|d|hours|hour|hrs|hr|h|minutes|minute|min|m|"
                   r"seconds|second|sec|s)\b")
_DATETIME = re.compile(r"\b(?:to)?datetime\s*\(\s*['\"]?(\d{4}-\d{2}-\d{2})")
_UNIT_DAYS = {"d": 1.0, "h": 1 / 24, "m": 1 / 1440, "s": 1 / 86400}


def lookback_days(kql: str, now: datetime | None = None) -> float:
    """Furthest look-back the query's own timespan / datetime literals imply (0 if none)."""
    now = now or datetime.now(timezone.utc)
    days = [float(n) * _UNIT_DAYS[u[0]] for n, u in _SPAN.findall(strip_comments(kql, True))]
    for d in _DATETIME.findall(strip_comments(kql)):
        start = datetime.fromisoformat(d).replace(tzinfo=timezone.utc)
        days.append((now - start).total_seconds() / 86400)
    return max(days, default=0.0)


def timespan_days(timespan: str) -> int:
    m = re.fullmatch(r"P(\d+)D", timespan)
    if not m:
        die(f"--timespan must be whole days like P30D, got {timespan!r}", EXIT_USAGE)
    return int(m.group(1))


def check_window(kql: str, window_days: int) -> None:
    """Refuse a query that reaches past the window instead of returning a silently clipped result."""
    need = lookback_days(kql)
    if need > window_days:
        die(f"query's time literals reach back {need:.1f} days but the window is {window_days} "
            f"days, so older rows would be silently dropped. Re-run with --timespan "
            f"P{math.ceil(need) + 1}D.", EXIT_USAGE)


def check_truncation(rows: list[dict], cap: int) -> int:
    """A result exactly at the service's row cap is almost certainly cut short: say so, loudly."""
    if len(rows) < cap:
        return EXIT_OK
    print(f"TRUNCATED: {len(rows)} rows = the service cap of {cap}. The result is incomplete; "
          "aggregate in KQL (summarize / count) or narrow the time window.", file=sys.stderr)
    return EXIT_TRUNCATED


def lint(kql: str, lane: str) -> list[str]:
    q = strip_comments(kql)
    findings = []
    if not re.search(r"\bTimestamp\s*(>|>=|<|<=|between)|\bago\s*\(", q):
        findings.append("SCOPE: no Timestamp bound (Timestamp > ago(..) / between). The query "
                        "scans the whole window and the result is not reproducible.")
    if lane == "mde" and not (re.search(r"\bDeviceId\b", q) and re.search(r"\bReportId\b", q)):
        findings.append("DETECTION-COLUMNS: DeviceId and ReportId are not both referenced. Fine "
                        "for a hunt, but a custom detection rule needs both in its output.")
    return findings


def coverage_query(days: int, tables: str = "Device*") -> str:
    if not re.fullmatch(r"[A-Za-z0-9_*]+(,[A-Za-z0-9_*]+)*", tables):
        die(f"--tables takes table names or wildcards, comma-separated, got {tables!r}", EXIT_USAGE)
    _query["text"] = (f"union withsource=Table {tables} | where Timestamp > ago({days}d) "
                      "| summarize Events=count() by Table, Day=startofday(Timestamp) "
                      "| order by Table asc, Day asc")
    return _query["text"]


def mark_sent() -> None:
    """Called by a runner right before its network request."""
    _query["sent"] = True


def mgmt_command(query: str) -> str | None:
    """Return the management command name (".show", ".drop", ...) or None for a plain query."""
    q = strip_comments(query).lstrip()
    return q.split(None, 1)[0] if q.startswith(".") else None


# --------------------------------------------------------------------------- CLI + output

def positive_int(text: str) -> int:
    if not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"must be a whole number of days >= 1, got {text!r}")
    return int(text)


def add_common_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("query", nargs="*", help="query text (joined with spaces); '-' or none = stdin")
    p.add_argument("-f", "--file", help="read the query from this file")
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_const", const="json", dest="fmt")
    fmt.add_argument("--csv", action="store_const", const="csv", dest="fmt")
    p.add_argument("--out", help="write EVERY row to this file (.json/.csv picks the format)")
    p.add_argument("--max-rows", type=int, default=MAX_ROWS,
                   help=f"cap rows printed to stdout (default {MAX_ROWS}, 0 = no cap)")
    p.add_argument("--lint", action="store_true",
                   help="lint only, no run (exit 0 clean, 1 findings)")
    p.add_argument("--coverage", type=positive_int, metavar="DAYS",
                   help="events per table per day over the last DAYS days")
    p.add_argument("--tables", default="Device*",
                   help="tables for --coverage, comma-separated, wildcards ok (default Device*)")
    p.add_argument("--doctor", action="store_true",
                   help="check this lane's settings and connectivity (never prints a secret)")


def read_query(a: argparse.Namespace) -> str:
    if a.file:
        if not Path(a.file).is_file():
            die(f"query file not found: {a.file}", EXIT_USAGE)
        kql = Path(a.file).read_text(encoding="utf-8")
    elif a.query and a.query != ["-"]:
        kql = " ".join(a.query)
    else:
        kql = sys.stdin.read()
    _query["text"] = kql
    if not kql.strip():
        die("no query given (positional text, -f FILE, or stdin)", EXIT_USAGE)
    return kql


def run_lint(kql: str, lane: str) -> int:
    findings = lint(kql, lane)
    for f in findings:
        print(f"- {f}")
    print(f"[lint: {len(findings)} finding(s)]", file=sys.stderr)
    return 1 if findings else EXIT_OK


def write_rows(rows: list[dict], fmt: str, fh) -> None:
    if fmt == "json" or not rows:
        fh.write(json.dumps(rows, indent=2, default=str) + "\n")
    elif fmt == "csv":
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    else:
        from tabulate import tabulate  # both runners declare it

        cols = list(rows[0].keys())
        fh.write(tabulate([[r.get(c) for c in cols] for r in rows], headers=cols,
                          tablefmt="simple_grid") + "\n")


def emit(rows: list[dict], fmt: str, out: str | None, max_rows: int) -> None:
    """--out gets every row; stdout is capped at max_rows (0 = no cap) to spare the context."""
    if out:
        if fmt == "table":
            fmt = {".json": "json", ".csv": "csv"}.get(Path(out).suffix.lower(), "table")
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8", newline="") as fh:
            write_rows(rows, fmt, fh)
        print(f"[{len(rows)} rows written to {out}]", file=sys.stderr)
    else:
        shown = rows if max_rows <= 0 else rows[:max_rows]
        write_rows(shown, fmt, sys.stdout)
        if len(shown) < len(rows):
            print(f"[showing {len(shown)} of {len(rows)} rows: --out FILE for all, "
                  "--max-rows 0 to lift the cap]", file=sys.stderr)
    # Callers grep exactly "[N rows]" - keep that token unchanged.
    print(f"\n[{len(rows)} rows]", file=sys.stderr)
