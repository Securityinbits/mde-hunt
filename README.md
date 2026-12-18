# mde-hunt: let your AI agent run your KQL

An [Agent Skill](https://agentskills.io/) for detection engineers. Your agent (Claude Code, Codex, or
any client of the open Agent Skills format) writes the KQL, small deterministic Python scripts run it,
and you read the rows. No copy-paste into a portal, no MCP server in the middle.

![Claude Code hunting a live Defender tenant for RMM tools, including renamed binaries](assets/demo-claude-code.gif)

*Claude Code, one prompt: "Hunt for RMM tools that ran on our devices in the last 30 days, including
renamed binaries." It discovers tools from the binaries' company / product metadata rather than a
hand-typed list, so FleetDeck droppers renamed to lure names still count.*

> [!IMPORTANT]
> **Human in the loop: you are the analyst, the agent is your fast pair of hands.** The KQL is written
> by your agent's model, not by the skill. The scripts make every run safe and honest (explicit time
> window, no silent truncation, read-only, lint), and the skill pushes the agent to discover from the
> data and validate before it reports. A model can still pick the wrong field or a too-narrow filter.
> So read the query that ran (it is always on screen), never trust a result blindly, above all a
> zero, and re-check anything you will ship as a detection. Fast on everyday and intermediate hunts;
> on complex ones, expect to steer the query. Always verify the output.

Two lanes, each works alone:

- **Defender Advanced Hunting** (`mde_hunt.py`): your live Microsoft Defender XDR tenant, via
  Microsoft Graph `runHuntingQuery`.
- **ADX archive** (`adx_query.py`): an Azure Data Explorer database holding exported Defender tables,
  for history older than your tenant keeps, or as your only lane.

Built for, and used in, a home detection lab: it is how the KQL in the
[Security-in-bits](https://newsletter.securityinbits.com) newsletter gets run on real telemetry.

## Quick start: let your agent set it up

Paste this into Claude Code or Codex:

```text
Set up the mde-hunt skill from https://github.com/Securityinbits/mde-hunt
Clone it into your skills folder, read its README, and check that uv is installed.
Create .env from .env.example, but do not ask me for the secret in chat:
tell me which values to get, and I will fill in .env myself.
Then run --doctor and fix what it reports.
```

What you still do yourself:

- **Defender lane:** create the [Entra app](#defender-lane-entra-app-read-only) and have an admin grant consent.
- **ADX lane:** run `az login`.
- **Either lane:** paste the values into `.env`.

## Why scripts, and what the skill adds

- **Short, readable scripts, no MCP server in the middle.** Read them before you give them a secret. They
  decide lane status, the time window, the read-only guard, the output cap and lint, with fixed exit
  codes. The model only interprets results.
- **No silent clipping or truncation.** Graph searches 30 days unless told otherwise, even when your query
  asks for 60. The runner reads the query's own time literals (`ago(60d)`, `let lookback = 60d`,
  `datetime(...)`) and refuses a query that reaches past the window, telling you the `--timespan` to use.
  Advanced Hunting also returns at most 100,000 rows without saying so. A result of exactly that size
  exits `4` (TRUNCATED), so it is never reported as complete.
- **Validation, not just execution:** a per-leg split of OR conditions, a recall PASS/FAIL against
  your known-true event, and a final verbatim re-run of the query exactly as it will be published.
- **Reading a zero:** `--coverage` shows events per table per day, so an empty window is not mistaken
  for a clean result.
- **Read-only on both lanes, results untrusted.** Graph hunting cannot write. On ADX every request sets
  Kusto's `request_readonly` option and only `.show` management commands are allowed. Results are treated
  as untrusted data, so text planted in a command line cannot steer the agent.
- **Auditable.** The exact query that ran is on screen; rows come back as a table, JSON or CSV. Optional:
  set `HUNT_AUDIT_LOG` and every run appends one JSON line: script, arguments, the query text, whether it
  was sent, and the exit code. Never the results or a secret.

## Requirements

- An agent that loads Agent Skills, e.g. [Claude Code](https://docs.claude.com/en/docs/claude-code/overview)
  or [Codex](https://developers.openai.com/codex/skills)
- [`uv`](https://docs.astral.sh/uv/) (the scripts declare their own dependencies, PEP 723, with lock files)
- At least one of:
  - a Microsoft Defender XDR tenant you own or are authorised to query (commercial cloud: the runner
    calls `graph.microsoft.com` and `login.microsoftonline.com`; GCC High / sovereign clouds are not
    supported)
  - an ADX database of exported Defender tables, plus the Azure CLI (`az login`)

## Install

Clone into your agent's skills folder (the folder name must stay `mde-hunt`):

```bash
git clone https://github.com/Securityinbits/mde-hunt.git ~/.claude/skills/mde-hunt   # Claude Code
git clone https://github.com/Securityinbits/mde-hunt.git ~/.agents/skills/mde-hunt   # Codex
cd ~/.claude/skills/mde-hunt      # or ~/.agents/skills/mde-hunt for Codex
cp .env.example .env              # gitignored: uncomment and fill only the lane(s) you use
```

Project-scoped instead: `.claude/skills/mde-hunt` (Claude Code) or `.agents/skills/mde-hunt` (Codex)
inside the project. Using both agents: clone once and symlink the other path to it (Codex follows
symlinked skill folders).

### Defender lane: Entra app (read-only)

The runner calls Microsoft Graph
[`security/runHuntingQuery`](https://learn.microsoft.com/en-us/graph/api/security-security-runhuntingquery)
(the older `api.security.microsoft.com/api/advancedhunting/run` API is being retired). Permission steps
follow Microsoft's
[Configure an app to access a web API](https://learn.microsoft.com/en-us/entra/identity-platform/quickstart-configure-app-access-web-apis):

1. Entra ID > App registrations > New registration.
2. API permissions > Add a permission > **Microsoft Graph** > **Application permissions**.
3. **ThreatHunting.Read.All** > Add permissions.
4. **Grant admin consent for <your tenant>**.
5. Certificates & secrets > new client secret. Copy the value now, it is shown once.
6. Put the tenant ID, application (client) ID and secret into `.env`.

### ADX lane

`az login`, then set `ADX_CLUSTER_URI` and `ADX_DATABASE` in `.env`. The skill expects tables with the
same names and columns as Advanced Hunting. Building that archive (Defender export + ingest) is a
separate project and not part of this repo.

### Check

```bash
uv run scripts/mde_hunt.py --doctor      # exit 0 = works, 3 = not configured, 1 = broken (reason printed)
uv run scripts/adx_query.py --doctor
```

Then ask your agent a hunting question. It runs the doctor, picks the lane and runs the query itself.

Same skill, same prompt, in Codex:

![Codex running the same RMM hunt through the mde-hunt scripts](assets/demo-codex.png)

## Usage (what the agent runs)

```bash
uv run scripts/mde_hunt.py -f query.kql --timespan P90D
uv run scripts/mde_hunt.py --coverage 7 --tables DeviceProcessEvents
uv run scripts/adx_query.py -f older-query.kql
```

[SKILL.md](SKILL.md) has the full flag list and the exit codes.

## Your environment: LOCAL.md (optional)

The skill works without it. To give the agent facts about your environment (device naming, test users,
tables you do not collect), copy `LOCAL.example.md` to `LOCAL.md` (gitignored), fill in what helps and
delete the rest. The skill reads it first.

## Troubleshooting

- `token error 400` / `401`: wrong tenant ID, client ID or secret, or the secret expired.
- `query error 403` ("Missing application roles"): the permission is missing, was added as Delegated
  instead of Application, or admin consent was not granted.
- `query error 429`: the Advanced Hunting quota. Narrow the time window and `project` fewer columns.
- ADX TLS handshake stalls on very new OpenSSL builds: point `ADX_OPENSSL_CONF` in `.env` at an OpenSSL
  config that limits the key-exchange groups to classical ones. Seen on one machine.

## Contributing

Tested with 63 offline tests and 8 agent evals: see [CONTRIBUTING.md](CONTRIBUTING.md).

## Safety

Read-only by design. Use it only against tenants and clusters you own or are authorised to query.
`.env`, `LOCAL.md` and `results/` are gitignored. Never commit them.

**AI-assisted, human-validated.** The code and the skill were built with AI-assisted development,
then reviewed, tested and run on a real lab tenant by a human. Mistakes are still possible: always verify the output before you act on it. Provided as-is, without warranty (see
`LICENSE`).

## Licence

MIT. See `LICENSE`.
