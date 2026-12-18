# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.27", "tabulate>=0.9"]
# ///
"""Run a Defender Advanced Hunting (KQL) query via Microsoft Graph and print the rows.

Endpoint: POST https://graph.microsoft.com/v1.0/security/runHuntingQuery
  (learn.microsoft.com/en-us/graph/api/security-security-runhuntingquery)
Auth: MDE_TENANT, MDE_CLIENT, MDE_SECRET (env or the skill's .env) for an Entra app with
  Microsoft Graph -> Application -> ThreatHunting.Read.All, admin-consented. Read-only.

Window: every call sends an explicit Timespan (default P30D, or MDE_TIMESPAN, or --timespan).
The shorter of it and the query's own time filter wins, so a query whose time literals
(ago(60d), let lookback = 60d, datetime(...)) reach past the window is refused (exit 2)
instead of silently returning fewer days.

Row cap: Advanced Hunting returns at most 100,000 rows and says nothing. A result of exactly
that size is printed, then the script exits 4 (TRUNCATED) so nobody mistakes it for complete.

Usage:
  uv run mde_hunt.py "DeviceProcessEvents | take 5"
  uv run mde_hunt.py -f query.kql [--json | --csv] [--out results/rows.csv] [--max-rows N]
  uv run mde_hunt.py --timespan P90D -f older.kql
  uv run mde_hunt.py --lint -f query.kql
  uv run mde_hunt.py --coverage 7
  uv run mde_hunt.py --doctor
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hunt_common as hc  # noqa: E402

import httpx  # noqa: E402

CREDS = ("MDE_TENANT", "MDE_CLIENT", "MDE_SECRET")
SCOPE = "https://graph.microsoft.com/.default"
URL = "https://graph.microsoft.com/v1.0/security/runHuntingQuery"
PERMISSION = "Microsoft Graph -> Application -> ThreatHunting.Read.All (admin-consented)"
DEFAULT_TIMESPAN = "P30D"
ROW_CAP = 100_000      # Advanced Hunting returns at most 100,000 rows, silently (verified 2026-10-18)
QUERY_TIMEOUT = 660    # seconds: Advanced Hunting lets a query run up to 10 minutes


def post(url: str, timeout: float, **kw) -> httpx.Response:
    host = httpx.URL(url).host  # never echo the full URL: the token URL carries the tenant ID
    try:
        return httpx.post(url, timeout=timeout, **kw)
    except httpx.TimeoutException:
        hc.die(f"no answer from {host} within {timeout:.0f}s: narrow the query or its time window")
    except httpx.HTTPError as e:
        hc.die(f"network error calling {host}: {e}\nCheck connectivity and any HTTPS_PROXY setting.")


def get_token() -> str:
    hc.require_env(CREDS, "mde")
    r = post(
        f"https://login.microsoftonline.com/{os.environ['MDE_TENANT']}/oauth2/v2.0/token",
        30,
        data={
            "grant_type": "client_credentials",
            "client_id": os.environ["MDE_CLIENT"],
            "client_secret": os.environ["MDE_SECRET"],
            "scope": SCOPE,
        },
    )
    if r.status_code != 200:
        hc.die(f"token error {r.status_code}: {r.text}\n"
               "Check MDE_TENANT / MDE_CLIENT / MDE_SECRET (a wrong or expired secret fails here).")
    return r.json()["access_token"]


def clean_rows(rows: list[dict]) -> list[dict]:
    """Graph adds "<col>@odata.type" keys beside computed numbers; keep only the query's columns."""
    return [{k: v for k, v in row.items() if "@odata." not in k} for row in rows]


def run_query(kql: str, timespan: str) -> list[dict]:
    token = get_token()
    hc.mark_sent()
    r = post(
        URL,
        QUERY_TIMEOUT,
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json; charset=utf-8"},
        json={"Query": kql, "Timespan": timespan},
    )
    if r.status_code == 403:
        hc.die(f"query error 403: {r.text}\nThe Entra app needs {PERMISSION}.")
    if r.status_code == 429:
        hc.die(f"query error 429: {r.text}\nAdvanced Hunting quota hit: narrow the time window, "
               "project fewer columns, wait and retry.")
    if r.status_code != 200:
        hc.die(f"query error {r.status_code}: {r.text}")
    body = r.json()
    if "results" not in body:
        hc.die(f"unexpected response, no 'results' key: {str(body)[:400]}")
    return clean_rows(body["results"])


def doctor() -> int:
    missing = hc.missing_env(CREDS)
    if missing:
        print(f"mde: not configured ({', '.join(missing)} unset)")
        return hc.EXIT_NOT_CONFIGURED
    run_query("print ok=1", "P1D")  # exits 1 with the reason on any failure
    print("mde: configured, token OK, Graph runHuntingQuery OK")
    return hc.EXIT_OK


def main() -> None:
    hc.load_env()
    p = argparse.ArgumentParser(description="Run a Defender Advanced Hunting KQL query via Graph.")
    hc.add_common_args(p)
    p.add_argument("--timespan", default=os.environ.get("MDE_TIMESPAN", DEFAULT_TIMESPAN),
                   help="Graph window in whole days, e.g. P90D (default P30D or MDE_TIMESPAN)")
    a = p.parse_args()

    if a.doctor:
        sys.exit(doctor())
    if a.coverage:
        kql = hc.coverage_query(a.coverage, a.tables)
        a.timespan = f"P{max(a.coverage, hc.timespan_days(a.timespan))}D"
    else:
        kql = hc.read_query(a)
    if a.lint:
        sys.exit(hc.run_lint(kql, "mde"))
    hc.check_window(kql, hc.timespan_days(a.timespan))
    rows = run_query(kql, a.timespan)
    hc.emit(rows, a.fmt or "table", a.out, a.max_rows)
    sys.exit(hc.check_truncation(rows, ROW_CAP))


if __name__ == "__main__":
    hc.run_main(main, "mde_hunt.py")
