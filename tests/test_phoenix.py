"""The platform, against a stub server on localhost: fetching the cohort, sending the leaderboard."""

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from catalyst_tx_verifier import cli, phoenix
from catalyst_tx_verifier.models.base import ConfigError
from catalyst_tx_verifier.sources.base import SourceError

TOKEN = "s3cret-token"
COHORT = [
    {
        "proposalId": "p1",
        "title": "One",
        "requestedAmount": 50000,
        "awardAmount": 50000,
        "fundingStatus": "onboarded",
        "fundingEffectiveAt": 1790000000000,
    }
]


@pytest.fixture
def stub(monkeypatch):
    """A server answering each request with the next (status, body) of `answers`; `seen` records them."""
    answers, seen = [], []

    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append((self.command, self.path, dict(self.headers), body))
            status, doc = answers.pop(0)
            if status is None:  # the connection drops before any answer
                self.close_connection = True
                return
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(doc).encode())

        do_GET = do_PUT = _answer

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("PHOENIX_URL", f"http://127.0.0.1:{server.server_port}/")
    monkeypatch.setenv("PHOENIX_CAMPAIGN_ID", "camp-1")
    monkeypatch.setenv("PHOENIX_TOKEN", TOKEN)
    yield answers, seen
    server.shutdown()


def test_cohort_is_saved_as_served(stub, tmp_path, capsys):
    answers, seen = stub
    answers.append((200, COHORT))
    assert cli.main(["cohort", "--out", str(tmp_path / "cohort.json")]) == 0
    assert seen[0][:2] == ("GET", "/v1/campaigns/camp-1/funded") and "Authorization" not in seen[0][2]
    funded, sha = phoenix.read_cohort(tmp_path / "cohort.json")
    assert (funded[0].proposal_id, funded[0].award_ada, funded[0].onboarded) == ("p1", 50_000, True) and len(
        sha
    ) == 64
    answers.append((200, {"items": COHORT}))  # the list inside an envelope
    assert len(phoenix.parse_cohort(phoenix.fetch_cohort(), "served")) == 1
    answers.append((200, {"unexpected": 1}))  # never saved: export could not read it
    assert (
        cli.main(["cohort", "--out", str(tmp_path / "bad.json")]) == 1
        and not (tmp_path / "bad.json").exists()
    )


def test_the_campaign_id_is_one_path_segment(stub, monkeypatch):
    answers, seen = stub
    monkeypatch.setenv("PHOENIX_CAMPAIGN_ID", "camp 1/../x")
    answers.append((200, COHORT))
    phoenix.fetch_cohort()
    assert seen[0][1] == "/v1/campaigns/camp%201%2F..%2Fx/funded"


def test_publish_sends_the_file_as_it_is_and_logs_the_warnings(stub, tmp_path, capsys, caplog):
    answers, seen = stub
    file = tmp_path / "lb.json"
    file.write_bytes(b'{"schema": 1, "provenance": {"code_sha": "%s"},\n "projects": []}\n' % (b"b0" * 20))
    answers.append((200, {"created": True, "warnings": ["award_ada differs for p1"]}))
    with caplog.at_level(logging.WARNING):
        assert cli.main(["publish", "--file", str(file)]) == 0
    method, path, headers, body = seen[0]
    assert (method, path) == ("PUT", "/v1/integrations/campaigns/camp-1/leaderboard")
    assert body == file.read_bytes() and headers["Authorization"] == f"Bearer {TOKEN}"
    assert headers["Content-Type"] == "application/json"
    assert "award_ada differs for p1" in caplog.text and "leaderboard stored" in capsys.readouterr().out
    answers.append((200, {"created": False, "warnings": []}))
    assert cli.main(["publish", "--file", str(file)]) == 0 and "already stored" in capsys.readouterr().out
    answers.append((200, ["not", "an", "object"]))  # stored all the same: the status said so
    assert phoenix.publish(file.read_bytes()) == {}


def test_publish_refuses_a_file_that_names_no_commit(stub, tmp_path, capsys):
    answers, seen = stub
    file = tmp_path / "lb.json"
    for text in (
        "not json",
        "[]",
        "{}",
        '{"provenance": null}',
        '{"provenance": {"code_sha": "unknown"}}',
        '{"provenance": {"code_sha": 7}}',
    ):
        file.write_text(text)
        assert cli.main(["publish", "--file", str(file)]) == 1
        assert "not sent" in capsys.readouterr().err
    assert seen == []  # nothing reached the platform


def test_publish_retries_only_what_is_temporary(stub, tmp_path, capsys, caplog):
    answers, seen = stub
    answers += [(503, {}), (None, None), (502, {}), (200, {"created": True})]  # None: a dropped connection
    assert phoenix.publish(b"{}", pause_s=0) == {"created": True} and len(seen) == 4  # the same bytes again
    assert "Remote end closed connection" in caplog.text
    answers += [(500, {})] * 3
    with pytest.raises(SourceError, match="HTTP 500 after 3 attempts"):
        phoenix.publish(b"{}", pause_s=0, attempts=3)
    file = tmp_path / "lb.json"
    file.write_text(json.dumps({"provenance": {"code_sha": "b0" * 20 + "-dirty"}}))
    for status, meaning in (
        (401, "missing or wrong token"),
        (404, "unknown campaign"),
        (413, "file too large"),
        (409, "data_as_of is older"),
        (422, "unknown proposal_id"),
    ):
        del seen[:]
        answers.append((status, {"error": "refused", "echo": f"Bearer {TOKEN}"}))
        assert cli.main(["publish", "--file", str(file)]) == 1 and len(seen) == 1  # final: sent once
        err = capsys.readouterr().err
        assert f"error: publish: HTTP {status}" in err and meaning in err and "refused" in err
        assert "Bearer ***" in err and TOKEN not in err
    assert TOKEN not in caplog.text


def test_publish_needs_its_settings_and_a_file_that_fits(stub, tmp_path, monkeypatch, capsys):
    _, seen = stub
    big = tmp_path / "big.json"
    big.write_bytes(b" " * (4 * 1024 * 1024 + 1))
    assert cli.main(["publish", "--file", str(big)]) == 1 and "not sent" in capsys.readouterr().err
    monkeypatch.setenv("PHOENIX_TOKEN", "")
    assert cli.main(["publish", "--file", str(tmp_path / "big.json")]) == 1
    monkeypatch.setenv("PHOENIX_TOKEN", TOKEN)
    for url in (
        "file:///etc/passwd",
        "http://example.org",
        "http://localhost.example.org",
        "http://api.platform.svc.cluster.local.example.org",
        "http://api.platform.svc.cluster.local@example.org",
        "http://svc.cluster.local",
    ):  # the token, in the clear
        monkeypatch.setenv("PHOENIX_URL", url)
        assert cli.main(["cohort", "--out", str(tmp_path / "c.json")]) == 1
        assert cli.main(["publish", "--file", str(tmp_path / "c2.json")]) == 2  # no such file: nothing read
        (tmp_path / "small.json").write_text(json.dumps({"provenance": {"code_sha": "b0" * 20}}))
        assert cli.main(["publish", "--file", str(tmp_path / "small.json")]) == 1
        assert capsys.readouterr().err.count("set PHOENIX_URL to an https address") == 2
    assert seen == []


def test_plain_http_is_for_a_service_in_the_same_cluster(monkeypatch):
    monkeypatch.setenv("PHOENIX_CAMPAIGN_ID", "c1")
    monkeypatch.setenv("PHOENIX_URL", "http://api.platform.svc.cluster.local:8080")
    assert phoenix._base()[1] == "http://api.platform.svc.cluster.local:8080/v1"


def test_a_cohort_that_cannot_be_followed_is_refused(stub, monkeypatch):
    with pytest.raises(ConfigError, match="saved: not JSON"):
        phoenix.parse_cohort(b"<html>", "saved")
    with pytest.raises(ConfigError, match="saved: a proposal is listed twice"):
        phoenix.parse_cohort(json.dumps(COHORT * 2).encode(), "saved")
    monkeypatch.setenv("PHOENIX_TOKEN", "")
    with pytest.raises(ConfigError, match="set PHOENIX_TOKEN"):
        phoenix.publish(b"{}")
    monkeypatch.setenv("PHOENIX_CAMPAIGN_ID", "")
    with pytest.raises(ConfigError, match="set PHOENIX_CAMPAIGN_ID"):
        phoenix.fetch_cohort()
    assert stub[1] == []  # nothing was sent
