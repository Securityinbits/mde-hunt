"""mde_hunt.py against a faked Graph: request shape and error messages (no network)."""
import json

import httpx
import pytest

import mde_hunt


class Resp:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, json.dumps(body)

    def json(self):
        return self._body


@pytest.fixture
def graph(monkeypatch):
    """Fake httpx.post: token call -> `token`, query call -> `query`. Records every request."""
    for v in mde_hunt.CREDS:
        monkeypatch.setenv(v, "test-value")
    state = {"token": Resp(200, {"access_token": "t"}), "query": None, "calls": []}

    def post(url, **kw):
        state["calls"].append((url, kw))
        if state.get("raise"):
            raise state["raise"]
        return state["token"] if "login.microsoftonline.com" in url else state["query"]
    monkeypatch.setattr(mde_hunt.httpx, "post", post)
    return state


def test_sends_timespan_and_strips_odata(graph):
    graph["query"] = Resp(200, {"results": [{"n": 1, "n@odata.type": "#Int64"}]})
    assert mde_hunt.run_query("DeviceInfo | count", "P30D") == [{"n": 1}]
    url, kw = graph["calls"][-1]
    assert url == mde_hunt.URL and kw["json"] == {"Query": "DeviceInfo | count", "Timespan": "P30D"}


@pytest.mark.parametrize("which,status,hint", [
    ("token", 401, "MDE_SECRET"),
    ("query", 403, "ThreatHunting.Read.All"),
    ("query", 429, "quota"),
    ("query", 500, "query error 500"),
])
def test_errors_exit_1_with_a_hint(graph, capsys, which, status, hint):
    graph["query"] = Resp(200, {"results": []})
    graph[which] = Resp(status, {"error": "x"})
    with pytest.raises(SystemExit) as e:
        mde_hunt.run_query("DeviceInfo | count", "P30D")
    assert e.value.code == 1 and hint in capsys.readouterr().err


@pytest.mark.parametrize("exc,hint", [
    (httpx.ConnectError("refused"), "network error"),
    (httpx.ReadTimeout("slow"), "no answer"),
])
def test_network_failures_exit_1_cleanly(graph, capsys, exc, hint):
    graph["raise"] = exc
    with pytest.raises(SystemExit) as e:
        mde_hunt.run_query("DeviceInfo | count", "P30D")
    assert e.value.code == 1 and hint in capsys.readouterr().err


def test_query_timeout_covers_the_10_minute_service_limit(graph):
    graph["query"] = Resp(200, {"results": []})
    mde_hunt.run_query("DeviceInfo | count", "P30D")
    assert graph["calls"][-1][1]["timeout"] >= 600
