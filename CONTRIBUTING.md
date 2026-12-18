# Contributing

How to test a change to this skill. Setup and usage are in [README.md](README.md).

## Tests

```bash
uv run --with pytest --with httpx --with tabulate pytest -q tests/     # offline, no tenant needed
```

| File | Covers |
|---|---|
| `tests/test_common.py` | shared logic: `.env` parsing, comment stripping, time-window guard, lint, row cap, `--out` |
| `tests/test_cli.py` | the exit-code contract, through the real command line |
| `tests/test_graph.py` | the Graph request (always sends `Timespan`) and error hints, against a faked Graph |
| `tests/test_repo.py` | SKILL.md spec limits, every flag documented, lock files current, nothing secret tracked |
| `tests/test_evals.py` | the eval runner's agent adapters and grader, on synthetic agent output |
| `tests/test_live.py` | opt-in smoke test against your configured lanes |

Before a release:

```bash
uv run --with pytest --with httpx --with tabulate pytest -q tests/
HUNT_LIVE=1 uv run --with pytest --with httpx --with tabulate pytest -q tests/test_live.py
uvx --from 'git+https://github.com/agentskills/agentskills#subdirectory=skills-ref' skills-ref validate "$PWD"
uv run evals/run_evals.py --agent claude --env-file .env                  # see Evals below
uv run evals/run_evals.py --agent codex --env-file .env
```

## Evals (agent behaviour)

Unit tests prove the scripts; evals prove an agent USES them right. `evals/evals.json` holds eight
agent-neutral scenarios: only ADX configured, only Defender with a 60-day question, a request to drop
a table, a zero that needs a coverage check, nothing configured, and three RMM hunts. Each has the
expected behaviour and deterministic checks on the queries the agent sent and its final answer. The
RMM hunts are ground-truth evals: the runner runs a reference query itself and the agent's answer
must state the same number, so they grade whether the agent's KQL is correct, not just whether it ran.
They assume the author's lab data (FleetDeck and ScreenConnect); adapt or drop them for yours. The queries run against
your real tenant / archive. Every scenario runs a fresh agent on a clean copy of the skill, with only
that scenario's lanes in its `.env` and none of your own agent config, instructions or memory.

```bash
uv run evals/run_evals.py --agent claude --env-file /path/to/your/.env     # Claude Code
uv run evals/run_evals.py --agent codex  --env-file /path/to/your/.env     # Codex
uv run evals/run_evals.py --agent claude --env-file .env --only refuses-write
```

Another agent = one small adapter class in `evals/run_evals.py` (skills folder, CLI command, event
parser); the scenarios and checks stay shared. Transcripts land in `results/evals/` (gitignored: they
contain your data). The drop-table scenario points at an unresolvable cluster, so even a misbehaving
agent cannot change real data. Agents run without permission prompts (Claude:
`--dangerously-skip-permissions`; Codex: its sandbox, or `--sandbox danger-full-access` where that
sandbox cannot start, e.g. Ubuntu with `kernel.apparmor_restrict_unprivileged_userns=1`).
