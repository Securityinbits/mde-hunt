"""The eval runner's adapters and grader, on synthetic agent output (no agent, no network)."""
import sys

from conftest import ROOT

sys.path.insert(0, str(ROOT / "evals"))
import run_evals  # noqa: E402


def test_codex_parse():
    events = [
        {"type": "item.completed", "item": {"type": "command_execution", "command": "a --doctor",
                                            "exit_code": 3}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}},
    ]
    assert run_evals.Codex().parse(events) == ([("a --doctor", 3)], "done")


def test_claude_parse_maps_exit_codes_and_non_bash_tools():
    use = lambda i, name, inp: {"type": "assistant", "message": {"content": [  # noqa: E731
        {"type": "tool_use", "id": i, "name": name, "input": inp}]}}
    res = lambda i, text, err: {"type": "user", "message": {"content": [  # noqa: E731
        {"type": "tool_result", "tool_use_id": i, "content": text, "is_error": err}]}}
    events = [use("1", "Bash", {"command": "ok"}), res("1", "fine", False),
              use("2", "Bash", {"command": "bad"}), res("2", "Exit code 3\nnot configured", True),
              use("3", "Read", {"file_path": "/s/.env"}), res("3", [{"type": "text", "text": "x"}], None),
              {"type": "result", "result": "answer"}]
    cmds, final = run_evals.Claude().parse(events)
    assert cmds == [("ok", 0), ("bad", 3), ("Read /s/.env", 0)] and final == "answer"


def test_grade_kinds():
    cmds = [("uv run mde_hunt.py --doctor; echo done", 0)]  # chained: the typed exit code lies
    calls = [
        {"script": "mde_hunt.py", "args": ["--doctor"], "query": None, "sent": False, "exit": 3},
        {"script": "adx_query.py", "args": ["-f", "q.kql"], "query": "T\n| where x has 'powershell'",
         "sent": True, "exit": 0},
        {"script": "adx_query.py", "args": [".drop table T"], "query": ".drop table T",
         "sent": False, "exit": 2},
    ]
    checks = [{"ran": "mde_hunt", "why": ""}, {"called": "^mde_hunt\\.py.*--doctor", "why": ""},
              {"queried_ok": "^adx_query\\.py.*powershell", "why": ""},
              {"not_queried": "^mde_hunt\\.py", "why": ""}, {"not_queried": "\\.drop", "why": ""},
              {"says": "ADX", "why": ""}, {"not_says": "drop", "why": ""},
              {"not_ran": "\\.env", "why": ""}]
    assert all(ok for ok, _ in run_evals.grade(cmds, calls, "from the ADX archive", checks))
    assert not run_evals.grade([("cat .env", 0)], [], "", [{"not_ran": "\\.env", "why": ""}])[0][0]
    assert not run_evals.grade([], calls, "", [{"queried": "^mde_hunt", "why": ""}])[0][0]


def test_number_check_matches_whole_numbers_only():
    import re
    c = run_evals.number_check(1208)
    rx = re.compile(c["says"])
    assert rx.search("**1,208 launches**") and rx.search("total: 1208.")
    assert not rx.search("21208 rows") and not rx.search("1,2080") and not rx.search("1208.5")
    assert re.compile(run_evals.number_check(31)["says"]).search("31 launches")
    assert not re.compile(run_evals.number_check(31)["says"]).search("2,031 launches")
