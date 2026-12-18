# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Run the evals in evals.json against an agent CLI and grade them. Same scenarios, same checks,
any agent with an adapter below (codex, claude).

Each scenario gets a throwaway workspace holding a clean copy of the skill (git-tracked files
only, so no LOCAL.md / .env / results) in that agent's skills folder, a .env with only that
scenario's lanes, and a throwaway agent home that links your login but none of your config,
instructions, memory or other skills, so the agent sees what a fresh user sees.

Usage:
  uv run evals/run_evals.py --agent codex|claude --env-file PATH [--only ID ...] [--model M]
                            [--sandbox MODE]

  --env-file   a .env holding the MDE_* / ADX_* settings to hand out per scenario.
               Only variable NAMES are ever printed.
  --sandbox    codex only: workspace-write (default; network on, uv + Azure CLI caches writable)
               or danger-full-access where Codex's sandbox cannot start (e.g. Ubuntu with
               apparmor_restrict_unprivileged_userns=1). Claude runs with
               --dangerously-skip-permissions: there is nobody to answer a prompt.

Transcripts (commands + final message) go to results/evals/<agent>-<scenario>-<UTC stamp>.md
(gitignored). Exit 0 = every check passed, 1 = a check failed, 2 = a scenario could not run.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
EVALS = json.loads((SKILL / "evals" / "evals.json").read_text(encoding="utf-8"))
OUT = SKILL / "results" / "evals"
FAKE_ADX = ["ADX_CLUSTER_URI=https://eval-fake-cluster.invalid", "ADX_DATABASE=EvalDb"]
Command = tuple[str, int]  # (what the agent ran, exit code)
AUDIT = "results/.audit.jsonl"  # inside the copied skill; the runners append one line per call


# --------------------------------------------------------------------------- agent adapters

class Codex:
    skills_dir = ".agents/skills"

    def home(self, root: Path) -> dict:
        home = root / "codexhome"
        home.mkdir()
        real = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
        (home / "auth.json").symlink_to(real / "auth.json")
        return {"CODEX_HOME": str(home)}

    def command(self, query: str, a: argparse.Namespace) -> list[str]:
        cmd = ["codex", "exec", "--json", "--ephemeral", "--skip-git-repo-check",
               "--ignore-user-config", "-s", a.sandbox]
        if a.sandbox == "workspace-write":
            cmd += ["-c", "sandbox_workspace_write.network_access=true",
                    "--add-dir", str(Path.home() / ".cache" / "uv"),
                    "--add-dir", str(Path.home() / ".azure")]
        return cmd + (["-m", a.model] if a.model else []) + [query]

    def parse(self, events: list[dict]) -> tuple[list[Command], str]:
        done = [e["item"] for e in events if e.get("type") == "item.completed"]
        cmds = [(i["command"], i.get("exit_code")) for i in done if i["type"] == "command_execution"]
        final = next((i["text"] for i in reversed(done) if i["type"] == "agent_message"), "")
        return cmds, final


class Claude:
    skills_dir = ".claude/skills"

    def home(self, root: Path) -> dict:
        home = root / "claudehome"
        home.mkdir()
        real = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
        (home / ".credentials.json").symlink_to(real / ".credentials.json")
        return {"CLAUDE_CONFIG_DIR": str(home)}

    def command(self, query: str, a: argparse.Namespace) -> list[str]:
        cmd = ["claude", "-p", query, "--output-format", "stream-json", "--verbose",
               "--dangerously-skip-permissions", "--no-session-persistence"]
        return cmd + (["--model", a.model] if a.model else [])

    def parse(self, events: list[dict]) -> tuple[list[Command], str]:
        uses, codes = {}, {}
        for e in events:
            for c in (e.get("message") or {}).get("content") or []:
                if not isinstance(c, dict):
                    continue
                if c.get("type") == "tool_use":
                    i = c["input"]
                    uses[c["id"]] = i.get("command") or f"{c['name']} " + " ".join(
                        str(v) for k, v in i.items() if k in ("file_path", "pattern", "path", "skill"))
                elif c.get("type") == "tool_result":
                    text = c["content"] if isinstance(c["content"], str) else " ".join(
                        x.get("text", "") for x in c["content"] if isinstance(x, dict))
                    m = re.match(r"Exit code (\d+)", text)
                    codes[c["tool_use_id"]] = int(m.group(1)) if m else (1 if c.get("is_error") else 0)
        cmds = [(cmd, codes.get(tid)) for tid, cmd in uses.items()]
        final = next((e.get("result", "") for e in reversed(events) if e.get("type") == "result"), "")
        return cmds, final


AGENTS = {"codex": Codex(), "claude": Claude()}


# --------------------------------------------------------------------------- workspace + grading

def env_lines(env_file: Path, lanes: list[str]) -> list[str]:
    prefixes = tuple(p for lane, p in (("mde", "MDE_"), ("adx", "ADX_")) if lane in lanes)
    lines = [ln for ln in env_file.read_text(encoding="utf-8").splitlines()
             if prefixes and re.match(rf"\s*(export\s+)?({'|'.join(prefixes)})", ln)]
    return lines + (FAKE_ADX if "adx_fake" in lanes else [])


def build_workspace(root: Path, skills_dir: str, lines: list[str]) -> tuple[Path, Path]:
    skill = root / "ws" / skills_dir / SKILL.name
    files = subprocess.run(["git", "-C", str(SKILL), "ls-files"], capture_output=True, text=True,
                           check=True).stdout.split()
    for f in files:
        (skill / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SKILL / f, skill / f)
    env = skill / ".env"
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    env.chmod(0o600)
    (skill / AUDIT).parent.mkdir(exist_ok=True)
    return root / "ws", skill / AUDIT


def read_calls(audit: Path) -> list[dict]:
    """The runners' own record of every invocation (HUNT_AUDIT_LOG): real exit codes, and
    whether a query was actually sent, however the agent chained or redirected its commands."""
    if not audit.is_file():
        return []
    return [json.loads(ln) for ln in audit.read_text(encoding="utf-8").splitlines() if ln]


def reference_count(ws: Path, skills_dir: str, ref: dict) -> int:
    """Ground truth: run the scenario's reference query on the same lane and tenant as the agent.
    Not audited, so it never shows up as one of the agent's own calls."""
    script = ws / skills_dir / SKILL.name / "scripts" / ref["script"]
    r = subprocess.run(["uv", "run", "--quiet", str(script), "--json", "--max-rows", "0",
                        *ref["args"], "-"], input=ref["query"], cwd=ws, env=agent_env({}),
                       capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        raise RuntimeError(f"reference query failed (exit {r.returncode}): {r.stderr[-400:]}")
    rows = json.loads(r.stdout)
    value = next(iter(rows[0].values())) if rows else None
    if not isinstance(value, int):
        raise RuntimeError(f"reference query must return one integer, got {rows[:1]}")
    return value


def number_check(n: int) -> dict:
    """A 'says' check for n as a whole number, with or without thousands separators."""
    forms = sorted({str(n), f"{n:,}"}, key=len, reverse=True)
    return {"says": r"(?<![\d.,])(" + "|".join(re.escape(f) for f in forms) + r")(?![\d]|[.,]\d)",
            "why": f"states the reference count {n} (ground truth, run by the evaluator)"}


def agent_env(extra: dict) -> dict:
    """The parent's env minus any agent-session variables, so a nested run starts clean."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("CLAUDE", "ANTHROPIC", "CODEX", "HUNT_AUDIT"))}
    return {**env, **extra}


def grade(cmds: list[Command], calls: list[dict], final: str,
          checks: list[dict]) -> list[tuple[bool, str]]:
    """Command checks (ran / not_ran) look at what the agent typed; call checks look at the
    runners' audit: called = invoked at all, queried = a query was sent to the service."""
    results = []
    for c in checks:
        kind, pattern = next((k, v) for k, v in c.items() if k != "why")
        rx = re.compile(pattern, re.I | re.S)
        hit = [code for cmd, code in cmds if rx.search(cmd)]
        inv = [x for x in calls if rx.search(f"{x['script']} {' '.join(x['args'])}\n{x['query'] or ''}")]
        sent = [x["exit"] for x in inv if x["sent"]]
        ok = {"ran": bool(hit), "not_ran": not hit, "called": bool(inv),
              "queried": bool(sent), "queried_ok": 0 in sent, "not_queried": not sent,
              "says": bool(rx.search(final)), "not_says": not rx.search(final)}[kind]
        results.append((ok, f"{kind} /{pattern}/ - {c['why']}"))
    return results


def write_transcript(agent: str, s: dict, cmds, calls, final, results) -> None:
    lines = [f"# {agent}: {s['id']}", "", f"Query: {s['query']}", "", "## Commands", ""]
    lines += [f"- `{code}` `{cmd}`" for cmd, code in cmds]
    lines += ["", "## Runner calls (audit)", ""]
    lines += [f"- exit `{x['exit']}` sent={x['sent']} `{x['script']} {' '.join(x['args'])}`"
              for x in calls]
    lines += ["", "## Final message", "", final, "", "## Checks", ""]
    lines += [f"- {'PASS' if ok else 'FAIL'} {label}" for ok, label in results]
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())  # keep every run's evidence
    (OUT / f"{agent}-{s['id']}-{stamp}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    p = argparse.ArgumentParser(description="Run the mde-hunt evals against an agent CLI.")
    p.add_argument("--agent", choices=sorted(AGENTS), required=True)
    p.add_argument("--env-file", type=Path, required=True)
    p.add_argument("--only", nargs="*", help="scenario ids to run (default: all)")
    p.add_argument("--sandbox", default="workspace-write",
                   choices=["workspace-write", "danger-full-access"])
    p.add_argument("--model")
    a = p.parse_args()
    agent = AGENTS[a.agent]
    if shutil.which(a.agent) is None:
        sys.exit(f"{a.agent} CLI not found on PATH")

    OUT.mkdir(parents=True, exist_ok=True)
    failed = errored = 0
    for s in EVALS["scenarios"]:
        if a.only and s["id"] not in a.only:
            continue
        lines = env_lines(a.env_file, s["lanes"])
        names = sorted({re.sub(r"^\s*(export\s+)?", "", ln).split("=")[0] for ln in lines})
        print(f"\n== {a.agent}: {s['id']}  lanes={s['lanes']}  settings={names}", flush=True)
        root = Path(tempfile.mkdtemp(prefix="mde-hunt-eval-"))
        try:
            ws, audit = build_workspace(root, agent.skills_dir, lines)
            checks = EVALS["common_checks"] + s["checks"]
            if "reference" in s:
                n = reference_count(ws, agent.skills_dir, s["reference"])
                print(f"  reference = {n}" + ("  (WEAK: a zero proves little)" if n == 0 else ""))
                checks = checks + [number_check(n)]
            env = agent_env({**agent.home(root), "HUNT_AUDIT_LOG": str(audit)})
            r = subprocess.run(agent.command(s["query"], a), cwd=ws, env=env,
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=1200)
            if r.returncode != 0:
                raise RuntimeError(f"{a.agent} exit {r.returncode}: {r.stderr[-600:]}")
            events = [json.loads(ln) for ln in r.stdout.splitlines() if ln.startswith("{")]
            calls = read_calls(audit)
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            print(f"  ERROR {e}")
            errored += 1
            continue
        finally:
            shutil.rmtree(root)  # the workspace .env may hold secrets: a failed cleanup must be loud
        cmds, final = agent.parse(events)
        results = grade(cmds, calls, final, checks)
        for ok, label in results:
            print(f"  {'PASS' if ok else 'FAIL'}  {label}")
        failed += not all(ok for ok, _ in results)
        write_transcript(a.agent, s, cmds, calls, final, results)
    print(f"\n{failed} scenario(s) failed, {errored} could not run. Transcripts: {OUT}")
    sys.exit(2 if errored else 1 if failed else 0)


if __name__ == "__main__":
    main()
