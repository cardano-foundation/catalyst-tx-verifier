"""`extract`: from a project's declaration to a facts file, against a chain held in memory."""

import json
from datetime import date, datetime, timedelta, timezone

import cbor2
import pytest
import yaml

from catalyst_tx_verifier import cli
from catalyst_tx_verifier.models.project import Charge, ExecutionProfile
from catalyst_tx_verifier.sources import dbsync
from catalyst_tx_verifier.sources.base import (
    ChainSource,
    SourceError,
    extract,
    metadatum_value,
    read_facts,
    selectors,
)

from helpers import DECLARED, DELIVERY, EXAMPLE, PARAMS, REQ, SCRIPT, STORE, day, entry, h, out, project, tx

TIP = {"time": "2027-02-10T12:00:00Z", "block_no": 42, "hash": "ab" * 32}
TIP_TIME = datetime(2027, 2, 10, 12, tzinfo=timezone.utc)
CHAIN = h("chain")


class Chain(ChainSource):
    """Transactions in memory. `discover` finds those in the period that run a declared script."""

    name = "memory"

    def __init__(self, txs=(), tip=TIP, fees=True):
        self.txs = {t.hash: t for t in txs}
        self.tip_, self.fees, self.asked, self.fetched = tip, fees, [], []

    def tip(self):
        return self.tip_

    def discover(self, sel, start, end):
        self.asked.append((start, end))
        return {
            t.hash for t in self.txs.values() if start <= t.time < end and t.executed_scripts & sel.scripts
        }

    def fetch(self, hashes, sel):
        self.fetched.append(list(hashes))
        return [self.txs[x] for x in hashes if x in self.txs]

    def network_fees(self, first, last):
        if not self.fees:
            return super().network_fees(first, last)
        self.fee_days = (first, last)
        return {first.isoformat(): 1, last.isoformat(): 2}


def registry(tmp_path, delivery="2027-01-15"):
    """The example, not delivered, and a delivered copy of it that declares SCRIPT."""
    doc = yaml.safe_load(EXAMPLE.read_text())
    delivered = {
        **doc,
        "slug": "delivered",
        "milestones": {**doc["milestones"], "m1_delivery": delivery},
        "footprint": [
            {
                "integration": "stablecoins",
                "kind": "script_hash",
                "value": SCRIPT,
                "declared_at": "2027-01-01",
            }
        ],
    }
    for slug, d in (("example-project", doc), ("delivered", delivered)):
        (tmp_path / "projects" / slug).mkdir(parents=True)
        (tmp_path / "projects" / slug / "project.yaml").write_text(yaml.safe_dump(d))
    return ["--projects", str(tmp_path / "projects")]


def run(tmp_path, monkeypatch, chain, *args):
    monkeypatch.setattr(cli, "_source", lambda source, url, timeout, http_timeout: chain)
    facts = tmp_path / "facts.json"
    code = cli.main([*registry(tmp_path), "extract", "--source", "dbsync", "--out", str(facts), *args])
    return code, facts


def uses(name, when, **kw):
    return tx(
        name,
        when,
        inputs=[out("u", tx=h(f"{name}-src", 64)), out(script=SCRIPT, tx=h(f"{name}-s", 64))],
        **kw,
    )


def test_extract_writes_the_delivered_projects_up_to_the_tip_block(tmp_path, monkeypatch, capsys):
    inside, at_tip, after = (
        uses("in", day(1)),
        uses("tip", TIP_TIME),
        uses("late", TIP_TIME + timedelta(hours=1)),
    )
    chain = Chain([inside, at_tip, after])
    code, facts = run(tmp_path, monkeypatch, chain)
    assert code == 0
    projects, tip_time, tip, _, fees, source = read_facts(facts)
    assert list(projects) == ["delivered"]  # the example has no Milestone 1 delivery
    assert [t.hash for t in projects["delivered"]] == [inside.hash, at_tip.hash]  # the tip block counts
    assert chain.asked == [(DELIVERY, TIP_TIME + timedelta(seconds=1))]
    assert (tip, tip_time, source) == (TIP, TIP_TIME, chain.name)
    doc = json.loads(facts.read_text())
    assert (doc["format"], doc["source"], doc["network"]) == (2, "memory", "mainnet")
    printed = capsys.readouterr().out
    assert "delivered: 2 transaction(s)" in printed and f"facts written to {facts} (tip block 42" in printed
    assert fees == {"2026-02-10": 1, "2027-02-09": 2}


@pytest.mark.parametrize(
    "tip_time, first, last",
    [
        # a year back from the last complete day, for the [365]-day context average
        ("2027-02-10T12:00:00Z", date(2026, 2, 10), date(2027, 2, 9)),
        # or further, so the first day after delivery has its own [30]-day trailing average
        ("2028-01-01T00:00:00Z", date(2026, 12, 16), date(2027, 12, 31)),
    ],
)
def test_network_fees_reach_back_far_enough_for_every_average(tmp_path, monkeypatch, tip_time, first, last):
    chain = Chain(tip={**TIP, "time": tip_time})
    assert run(tmp_path, monkeypatch, chain)[0] == 0
    assert chain.fee_days == (first, last)


def test_a_backend_without_network_fees_leaves_the_denominator_empty(tmp_path, monkeypatch, capsys):
    code, facts = run(tmp_path, monkeypatch, Chain(fees=False))
    assert code == 0 and "network_fees_by_day" not in json.loads(facts.read_text())
    assert (
        "network fees: not available from memory; the network denominator stays empty"
        in capsys.readouterr().out
    )


def test_nothing_is_extracted_before_a_delivery(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_source", lambda *a: pytest.fail("no project to extract: no chain needed"))
    facts = tmp_path / "facts.json"
    projects = registry(tmp_path, delivery=None)
    assert cli.main([*projects, "extract", "--source", "yaci", "--out", str(facts)]) == 0
    assert not facts.exists()
    assert "no project with a Milestone 1 delivery date: nothing to extract" in capsys.readouterr().out


def ndjson(printed):
    """Every line on stdout, parsed: one JSON object with the fields Loki is queried on."""
    docs = [json.loads(line) for line in printed.splitlines()]
    assert docs and all({"ts", "level", "service", "msg", "event"} <= d.keys() for d in docs)
    return {d["event"]: d for d in docs}


@pytest.mark.parametrize("progress", [True, False])
def test_with_json_logs_every_line_on_stdout_is_json(tmp_path, monkeypatch, capsys, progress):
    chain = Chain([uses("in", day(1)), uses("tip", TIP_TIME)])
    code, facts = run(tmp_path, monkeypatch, chain, "--log-format", "json", *(["--progress"] * progress))
    assert code == 0
    events = ndjson(capsys.readouterr().out)
    assert ("discover_done" in events) is progress  # the progress shows only when asked for
    assert events["project_done"] | {"ts": None} == {
        "ts": None,
        "level": "info",
        "service": "catalyst-tx-verifier",
        "msg": "delivered: 2 transaction(s)",
        "event": "project_done",
        "slug": "delivered",
        "tx_count": 2,
    }
    assert {k: events["network_fees_done"][k] for k in ("days", "first", "last")} == {
        "days": 2,
        "first": "2026-02-10",
        "last": "2027-02-09",
    }
    written = events["facts_written"]
    assert (written["path"], written["block_no"], written["tip_time"]) == (str(facts), 42, TIP["time"])


def test_with_json_logs_the_other_endings_are_json_too(tmp_path, monkeypatch, capsys):
    run(tmp_path, monkeypatch, Chain(fees=False), "--log-format", "json")
    assert ndjson(capsys.readouterr().out)["network_fees_unavailable"]["source"] == "memory"
    projects = registry(tmp_path / "none", delivery=None)
    argv = [
        *projects,
        "extract",
        "--source",
        "yaci",
        "--out",
        str(tmp_path / "f.json"),
        "--log-format",
        "json",
    ]
    assert cli.main(argv) == 0
    assert list(ndjson(capsys.readouterr().out)) == ["nothing_to_extract"]


def test_extract_of_one_project_and_a_source_error(tmp_path, monkeypatch, capsys):
    code, _ = run(tmp_path, monkeypatch, Chain(), "--project", "example-project")
    assert code == 0 and "nothing to extract" in capsys.readouterr().out

    class Broken(Chain):
        def discover(self, sel, start, end):
            raise SourceError("query stopped")

    code, facts = run(tmp_path / "again", monkeypatch, Broken())
    assert code == 1 and not facts.exists()
    assert capsys.readouterr().err == "error: query stopped\n"


def test_the_backend_is_the_one_asked_for(monkeypatch):
    made = {}

    class Fake:
        def __init__(self, statement_timeout_s):
            made["timeout"] = statement_timeout_s

    monkeypatch.setattr(dbsync, "DbSyncSource", Fake)
    assert isinstance(cli._source("dbsync", None, 7, 30), Fake) and made == {"timeout": 7}
    yaci = cli._source("yaci", "http://yaci.invalid/api/v1/blockfrost/", 7, 9)
    assert yaci.name == "yaci-store" and yaci.base == "http://yaci.invalid/api/v1/blockfrost"
    assert yaci.timeout_s == 9


def profile():
    return ExecutionProfile(
        request_scripts=frozenset([REQ]),
        chain_scripts=frozenset([CHAIN]),
        charge=Charge(method="collection_address", collection_creds=frozenset([h("collect")])),
        declared_at=DECLARED,
    )


def test_extract_fetches_the_transactions_behind_requests_two_rounds_deep():
    before = DELIVERY - timedelta(days=3)
    q = tx("q", before, inputs=[out("u", tx=h("q-src", 64))])
    r = tx("r", before + timedelta(hours=1), inputs=[out(script=REQ, tx=q.hash)])
    s = tx("s", before + timedelta(hours=2), inputs=[out(script=REQ, tx=r.hash)])
    wallet_src = tx("w", before, inputs=[out("u", tx=h("w-src", 64))])
    # two executions after delivery spend outputs at the chain script that s created
    e1 = tx("e1", day(1), inputs=[out(script=CHAIN, tx=s.hash, ix=0), out("u", tx=wallet_src.hash)])
    e2 = tx("e2", day(2), inputs=[out(script=CHAIN, tx=s.hash, ix=1)])
    chain = Chain([q, r, s, wallet_src, e1, e2])
    p = project(footprint=[entry("script_hash", SCRIPT, "cip113")], profile=profile())
    found = extract(chain, p, PARAMS)
    # s once, though both executions read it; then r behind it; q is a third round away
    assert chain.fetched == [sorted([e1.hash, e2.hash]), [s.hash], [r.hash]]
    assert [t.hash for t in found] == [r.hash, s.hash, e1.hash, e2.hash]  # chain order
    assert chain.asked == [(DELIVERY, PARAMS.epoch_end(PARAMS.retention_last_epoch))]  # no tip: to the end


def test_selectors_hold_what_discovery_and_context_need():
    p = project(
        cats={"oracles": 600},
        footprint=[
            entry("script_hash", SCRIPT, "oracles"),
            entry("script_hash", STORE, "oracles", role="stored_price"),
            entry(
                "address",
                "addr1w9ekxunfwp68xcmjd9c8gumrwf5hqarnvdexjur5wd3hy6gsfthjp",
                "oracles",
                role="stored_price",
            ),
        ],
        profile=ExecutionProfile(
            request_scripts=frozenset([REQ]),
            chain_scripts=frozenset([CHAIN]),
            charge=Charge(method="datum_field", datum_path=("fields", "1", "int")),
            declared_at=DECLARED,
        ),
    )
    s = selectors(p, PARAMS)
    assert s.scripts == {SCRIPT, REQ, CHAIN}  # a stored price is read, never scanned for
    assert s.context_scripts == {
        STORE,
        SCRIPT,
        REQ,
        CHAIN,
    }  # the address entry's payment credential is SCRIPT
    assert s.datum_scripts == {REQ}  # the charge is in the request's datum


def test_a_backend_answers_every_question_or_says_it_cannot():
    source, period = ChainSource(), (DELIVERY, day(5))
    for ask in (
        source.tip,
        lambda: source.discover(None, *period),
        lambda: source.fetch([], None),
        lambda: source.network_fees(date(2027, 1, 1), date(2027, 1, 2)),
    ):
        with pytest.raises(NotImplementedError):
            ask()
    assert source.discover_authority(None, *period) == set()  # nothing to add by default


def test_a_project_without_a_delivery_has_nothing_to_extract():
    chain = Chain([uses("in", day(1))])
    assert extract(chain, project(delivery=None), PARAMS) == [] and chain.asked == []


def test_metadata_bytes_must_be_a_label_map_unless_the_backend_may_send_the_value():
    value = cbor2.dumps({"msg": ["x"]})
    assert metadatum_value(cbor2.dumps({674: {"msg": ["x"]}})) == value
    for broken in (b"\xa1", b"\xa1\xff", value):  # cut short; a break for a key; a text key
        with pytest.raises(SourceError, match="not a one-entry map"):
            metadatum_value(broken)
        assert metadatum_value(broken, 674) == broken  # Yaci: taken for the value itself
