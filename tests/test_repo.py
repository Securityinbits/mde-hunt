"""Release checks: spec-valid SKILL.md, docs match the CLI, locks current, nothing secret tracked."""
import re
import subprocess

import pytest

from conftest import ROOT, SCRIPTS, uv_run

SKILL = (ROOT / "SKILL.md").read_text(encoding="utf-8")
RUNNERS = ["mde_hunt.py", "adx_query.py"]


def frontmatter() -> dict:
    block = SKILL.split("---", 2)[1]
    return dict(re.findall(r"^([a-z-]+):[ \t]*(.+)$", block, re.M))


def test_skill_md_follows_agent_skills_spec():
    """agentskills.io/specification: name, description, compatibility limits; body under 500 lines."""
    fm = frontmatter()
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", fm["name"]) and len(fm["name"]) <= 64
    assert fm["name"] == ROOT.name, "name must match the skill's folder name"
    assert 0 < len(fm["description"]) <= 1024 and not re.search(r"[<>]", fm["description"])
    assert len(fm.get("compatibility", "")) <= 500
    assert len(SKILL.splitlines()) < 500


@pytest.mark.parametrize("script", RUNNERS)
def test_every_flag_is_documented(script):
    """The agent only knows the flags SKILL.md describes."""
    help_text = uv_run(SCRIPTS / script, "--help").stdout
    flags = set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", help_text)) - {"--help"}
    assert flags and not {f for f in flags if f not in SKILL}


@pytest.mark.parametrize("script", RUNNERS)
def test_lock_files_are_current(script):
    r = subprocess.run(["uv", "lock", "--check", "--script", str(SCRIPTS / script)],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr


def git(*args):
    r = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)
    if r.returncode == 128:
        pytest.skip("not a git checkout")
    return r


def test_local_files_are_gitignored():
    for path in [".env", ".envrc", "LOCAL.md", ".leak-patterns", "results/rows.csv"]:
        assert git("check-ignore", "-q", path).returncode == 0, f"{path} is not gitignored"


def test_tracked_files_hold_no_ids_or_hosts():
    """Safety net for CI and clones, where the local pre-commit leak guard does not exist."""
    guid = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
    adx_host = re.compile(r"https://[a-z0-9-]+\.[a-z0-9-]+\.kusto\.windows\.net")
    for name in git("ls-files").stdout.split():
        text = (ROOT / name).read_text(encoding="utf-8", errors="replace")
        assert not guid.search(text), f"GUID in {name}"
        assert not adx_host.search(text), f"real ADX host in {name}"
