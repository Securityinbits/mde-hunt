# /// script
# requires-python = ">=3.11"
# dependencies = ["azure-kusto-data>=4.6", "tabulate>=0.9"]
# ///
"""Run read-only KQL against an Azure Data Explorer (ADX) archive of Defender tables.

Auth: your `az login` session (Entra), no secrets on disk.
Config (env or the skill's .env): ADX_CLUSTER_URI, ADX_DATABASE. Optional ADX_OPENSSL_CONF:
  an OpenSSL config applied to this script only (for TLS stalls on very new OpenSSL builds).

Read-only on two layers: every request carries Kusto's `request_readonly` option (the cluster
refuses writes), and no management command other than `.show` is sent at all.

Row cap: Kusto fails a result over 500,000 rows / 64 MB loudly (E_QUERY_RESULT_SET_TOO_LARGE,
exit 1), so unlike the Graph lane nothing is cut short silently. Timestamps come back in the
same ISO-8601 Z form as the Graph lane.

Usage (same flags as mde_hunt.py):
  uv run adx_query.py "DeviceProcessEvents | take 5"
  uv run adx_query.py ".show tables details"
  uv run adx_query.py -f query.kql [--json | --csv] [--out results/rows.csv] [--max-rows N]
  uv run adx_query.py --lint -f query.kql
  uv run adx_query.py --coverage 90
  uv run adx_query.py --doctor
"""
import argparse
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hunt_common as hc  # noqa: E402

hc.load_env()
# Must be in place before the azure imports below pull in ssl.
if os.environ.get("ADX_OPENSSL_CONF"):
    os.environ["OPENSSL_CONF"] = os.environ["ADX_OPENSSL_CONF"]

from azure.kusto.data import (  # noqa: E402
    ClientRequestProperties,
    KustoClient,
    KustoConnectionStringBuilder,
)
from azure.kusto.data.exceptions import KustoError  # noqa: E402

def iso(value):
    """Kusto datetimes -> the same ISO-8601 Z form the Graph lane returns."""
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return value


def require_settings(database: str | None) -> None:
    hc.require_env(("ADX_CLUSTER_URI",), "adx")
    if not database:
        hc.die("adx lane not configured: ADX_DATABASE unset and no --database given",
               hc.EXIT_NOT_CONFIGURED)


def run(query: str, database: str | None) -> list[dict]:
    command = hc.mgmt_command(query)
    if command and command != ".show":
        hc.die(f"refused {command}: only .show management commands are allowed (read-only tool)",
               hc.EXIT_USAGE)
    require_settings(database)
    hc.mark_sent()
    props = ClientRequestProperties()
    props.set_option("request_readonly", True)  # the cluster itself refuses any write
    client = KustoClient(
        KustoConnectionStringBuilder.with_az_cli_authentication(os.environ["ADX_CLUSTER_URI"]))
    try:
        if command:
            result = client.execute_mgmt(database, query, props)
        else:
            result = client.execute_query(database, query, props)
    except KustoError as e:
        hint = ""
        if "Unknown function" in str(e):
            hint = ("\nAdvanced Hunting-only functions (e.g. SeenBy, FileProfile) do not exist in "
                    "ADX. Rewrite the query without them.")
        hc.die(f"adx: Kusto error: {e}{hint}")
    except Exception as e:  # a missing or expired az token surfaces here
        hc.die(f"adx: {e}\nIf this is an auth error: run `az login` and retry.")
    return [{k: iso(v) for k, v in row.to_dict().items()} for row in result.primary_results[0]]


def doctor(database: str | None) -> int:
    missing = hc.missing_env(("ADX_CLUSTER_URI",)) + ([] if database else ["ADX_DATABASE"])
    if missing:
        print(f"adx: not configured ({', '.join(missing)} unset)")
        return hc.EXIT_NOT_CONFIGURED
    run("print ok=1", database)  # exits 1 with the reason on any failure
    print(f"adx: configured, az login OK, database {database} reachable")
    return hc.EXIT_OK


def main() -> None:
    p = argparse.ArgumentParser(description="Run read-only KQL against an ADX archive.")
    hc.add_common_args(p)
    p.add_argument("--database", default=os.environ.get("ADX_DATABASE"),
                   help="database name (default ADX_DATABASE)")
    a = p.parse_args()

    if a.doctor:
        sys.exit(doctor(a.database))
    kql = hc.coverage_query(a.coverage, a.tables) if a.coverage else hc.read_query(a)
    if a.lint:
        sys.exit(hc.run_lint(kql, "adx"))
    hc.emit(run(kql, a.database), a.fmt or "table", a.out, a.max_rows)


if __name__ == "__main__":
    hc.run_main(main, "adx_query.py")
