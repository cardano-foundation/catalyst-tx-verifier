"""The Yaci Store backend against a stub server on localhost that answers in the Blockfrost API's
shapes. Paged listings are served 100 rows a page, as asked; a path without a route is a 404."""

import json
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import cbor2
import pytest
from pycardano import Address, Network, ScriptHash, VerificationKeyHash

from catalyst_tx_verifier.models.chain import Output, Selectors, Tx
from catalyst_tx_verifier.sources.base import SourceError
from catalyst_tx_verifier.sources.yaci import YaciSource

from helpers import POLICY, REQ, SCRIPT, STORE, h

BASE = "/api/v1/blockfrost"
TAG = {"msg": ["catalyst-pilot-2026:demo"]}
WALLET_PAY, WALLET_STAKE, USER_PAY = h("wallet-pay"), h("wallet-stake"), h("user-pay")
T = h("t", 64)
SRC_A, SRC_B, SRC_C, SRC_R = (h(f"src-{x}", 64) for x in "abcr")


def addr(pay, stake=None, script=False):
    part = ScriptHash if script else VerificationKeyHash
    staking = VerificationKeyHash(bytes.fromhex(stake)) if stake else None
    return Address(part(bytes.fromhex(pay)), staking).encode()


WALLET = addr(WALLET_PAY, WALLET_STAKE)
REWARDS = Address(staking_part=ScriptHash(bytes.fromhex(h("rewards"))), network=Network.MAINNET).encode()


@pytest.fixture
def server():
    """`routes` maps a path below the base to its JSON answer, or to a status code; `seen` records
    each request's path, query and headers."""
    routes, seen = {}, []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            query = dict(urllib.parse.parse_qsl(url.query))
            path = url.path.removeprefix(BASE)
            seen.append((path, query, self.headers))  # names compared without case, as HTTP does
            answer = routes.get(path, 404)
            if callable(answer):
                answer = answer()
            status, body = (answer, {"status_code": answer}) if isinstance(answer, int) else (200, answer)
            if "page" in query and isinstance(body, list):
                size, page = int(query["count"]), int(query["page"])
                body = body[(page - 1) * size : page * size]
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()  # quick shutdown
    yield routes, seen, YaciSource(f"http://127.0.0.1:{httpd.server_port}{BASE}/")
    httpd.shutdown()


def lovelace(n, **assets):
    return [{"unit": "lovelace", "quantity": str(n)}] + [
        {"unit": unit, "quantity": str(q)} for unit, q in assets.items()
    ]


def utxo(address, amount, index, src=None, collateral=False, reference=False, datum_hash=None):
    row = {
        "address": address,
        "amount": amount,
        "output_index": index,
        "data_hash": datum_hash,
        "inline_datum": "d87980" if datum_hash else None,
        "collateral": collateral,
        "reference_script_hash": None,
    }
    return {**row, "tx_hash": src, "reference": reference} if src else row


def route_tx(routes, valid=True, redeemers=1, withdrawals=1, metadata=True):
    """T: a wallet input, a request input whose datum the rules read, a reference input whose
    datum they don't, and collateral both ways; tokens minted and burned between in and out."""
    routes[f"/txs/{T}"] = {
        "hash": T,
        "block_height": 1234,
        "block_time": 1_800_000_000,
        "index": 3,
        "fees": "180000",
        "size": 420,
        "valid_contract": valid,
        "redeemer_count": redeemers,
        "withdrawal_count": withdrawals,
    }
    old, kept, new = POLICY + "6f6c64", POLICY + "6e616d6531", POLICY + "6e616d6532"
    routes[f"/txs/{T}/utxos"] = {
        "hash": T,
        "inputs": [
            utxo(WALLET, lovelace(5_000_000, **{kept: 4, old: 1}), 1, SRC_B),
            utxo(addr(REQ, script=True), lovelace(2_000_000), 0, SRC_A, datum_hash="dd" * 32),
            utxo(WALLET, lovelace(9_000_000, **{kept: 7}), 0, SRC_C, collateral=True),
            utxo(
                addr(STORE, script=True), lovelace(1_500_000), 0, SRC_R, reference=True, datum_hash="ee" * 32
            ),
        ],
        "outputs": [
            utxo(WALLET, lovelace(3_000_000, **{kept: 14, new: 1}), 0),
            utxo(addr(USER_PAY), lovelace(1_200_000), 1),
            utxo(WALLET, lovelace(8_750_000), 2, collateral=True),  # collateral return
        ],
    }
    routes["/scripts/datum/" + "dd" * 32] = {"json_value": {"constructor": 0, "fields": []}}
    routes["/scripts/datum/" + "ee" * 32] = {"json_value": {"int": 42}}
    routes[f"/txs/{T}/redeemers"] = [{"tx_index": 0, "purpose": "spend", "script_hash": REQ}]
    routes[f"/txs/{T}/withdrawals"] = [{"address": REWARDS, "amount": "0"}]
    routes[f"/txs/{T}/metadata"] = [{"label": "674", "json_metadata": TAG}] if metadata else []
    routes[f"/txs/{T}/metadata/cbor"] = [{"label": "674", "metadata": cbor2.dumps({674: TAG}).hex()}]


def output(src, ix, address, n, assets=None, datum=None):
    return Output(tx=src, ix=ix, address=address, lovelace=n, assets=assets or {}, datum=datum)


def paths(seen):
    return [p for p, _, _ in seen]


def test_a_transaction_from_the_blockfrost_answers(server):
    routes, seen, src = server
    route_tx(routes)
    (t,) = src.fetch([T], Selectors(datum_scripts={REQ}))
    assert t == Tx(
        hash=T,
        time=datetime(2027, 1, 15, 8, tzinfo=timezone.utc),
        fee=180_000,
        valid=True,
        size=420,
        # the collateral input and the collateral return are left out of a valid transaction
        inputs=(
            output(SRC_A, 0, addr(REQ, script=True), 2_000_000, datum={"constructor": 0, "fields": []}),
            output(SRC_B, 1, WALLET, 5_000_000, {POLICY: {"6e616d6531": 4, "6f6c64": 1}}),
        ),
        reference_inputs=(output(SRC_R, 0, addr(STORE, script=True), 1_500_000),),  # datum not read
        outputs=(
            output(T, 0, WALLET, 3_000_000, {POLICY: {"6e616d6531": 14, "6e616d6532": 1}}),
            output(T, 1, addr(USER_PAY), 1_200_000),
        ),
        # no mint endpoint: outputs minus inputs, per asset
        mint={POLICY: {"6e616d6531": 10, "6e616d6532": 1, "6f6c64": -1}},
        scripts=frozenset([REQ]),
        withdrawals=({"cred": h("rewards"), "script": True},),
        metadata={"674": TAG},
        metadata_cbor={"674": cbor2.dumps(TAG).hex()},
        block_no=1234,
        block_index=3,
    )
    assert t.inputs[1].stake == WALLET_STAKE and t.inputs[0].pay_script
    assert "/scripts/datum/" + "dd" * 32 in paths(seen) and "/scripts/datum/" + "ee" * 32 not in paths(seen)


def test_a_failed_transaction_keeps_only_its_collateral(server):
    routes, seen, src = server
    route_tx(routes, valid=False, redeemers=0, withdrawals=0, metadata=False)
    (t,) = src.fetch([T], Selectors())
    assert [o.ref for o in t.inputs] == [(SRC_C, 0)] and [o.ref for o in t.outputs] == [(T, 2)]
    assert t.mint == {}  # a failed transaction mints nothing, whatever its collateral holds
    assert (t.scripts, t.withdrawals, t.metadata, t.metadata_cbor) == (frozenset(), (), {}, {})
    asked = paths(seen)
    assert f"/txs/{T}/redeemers" not in asked and f"/txs/{T}/withdrawals" not in asked
    assert f"/txs/{T}/metadata/cbor" not in asked  # no metadata: no bytes to ask for


def test_an_unknown_transaction_is_left_out(server):
    routes, _, src = server
    route_tx(routes)
    assert [t.hash for t in src.fetch([h("unknown", 64), T], Selectors())] == [T]


def rows(n, newest=1000):
    return [{"tx_hash": h(f"r{i}", 64), "block_time": newest - i} for i in range(n)]


def test_listings_are_read_page_by_page(server):
    routes, seen, src = server
    routes["/scripts/s/redeemers"] = rows(230)
    assert len(list(src._pages("/scripts/s/redeemers"))) == 230
    assert [q for _, q, _ in seen] == [{"page": str(p), "count": "100", "order": "desc"} for p in (1, 2, 3)]
    seen.clear()
    routes["/scripts/s/redeemers"] = rows(100)
    assert len(list(src._pages("/scripts/s/redeemers"))) == 100
    assert len(seen) == 2  # a full page may have a next one: the empty second page ends it


def test_a_listing_is_read_only_back_to_the_start_of_the_period(server):
    routes, seen, src = server
    routes["/addresses/a/transactions"] = rows(250)  # block times 1000 down to 751
    found: set = set()
    src._in_window("/addresses/a/transactions", (850, 950), found)
    assert found == {h(f"r{i}", 64) for i in range(51, 151)}  # 949 down to 850: the end is outside
    assert [q["page"] for _, q, _ in seen] == ["1", "2"]  # page 2 reaches 849: page 3 is never asked


def test_discovery_follows_every_kind_of_identifier(server):
    routes, _, src = server
    script_addr = addr(SCRIPT, script=True)
    own_stake = Address(staking_part=VerificationKeyHash(bytes.fromhex(WALLET_STAKE))).encode()
    own_enterprise, shop = addr(USER_PAY), addr(h("shop"))
    window = [{"tx_hash": h(name, 64), "block_time": when} for name, when in (("late", 2000), ("in", 1500))]
    routes.update(
        {
            f"/scripts/{SCRIPT}/redeemers": [{"tx_hash": h("ran", 64)}],  # every execution, whenever
            f"/addresses/{script_addr}/transactions": [{**r, "tx_hash": r["tx_hash"] + "-s"} for r in window],
            f"/assets/policy/{POLICY}": [{"asset": POLICY + "01", "quantity": "1"}],
            f"/assets/{POLICY}01/transactions": [{**r, "tx_hash": r["tx_hash"] + "-p"} for r in window],
            "/metadata/txs/labels/170": [{"tx_hash": h("record", 64)}],
            f"/accounts/{own_stake}/addresses": [{"address": WALLET}],
            f"/addresses/{WALLET}/transactions": [{**r, "tx_hash": r["tx_hash"] + "-w"} for r in window],
            f"/addresses/{own_enterprise}/transactions": [
                {**r, "tx_hash": r["tx_hash"] + "-e"} for r in window
            ],
            f"/addresses/{shop}/transactions": [{**r, "tx_hash": r["tx_hash"] + "-a"} for r in window],
        }
    )
    sel = Selectors(
        scripts={SCRIPT},
        policies={POLICY},
        addresses={shop},
        labels={"170"},
        wallets={"s:" + WALLET_STAKE, "p:" + USER_PAY},
    )
    start, end = (datetime.fromtimestamp(t, tz=timezone.utc) for t in (1000, 1800))
    in_window = h("in", 64)
    assert src.discover(sel, start, end) == {
        h("ran", 64),
        h("record", 64),
        *(in_window + suffix for suffix in ("-s", "-p", "-a", "-w", "-e")),
    }


def test_a_project_identified_by_its_tag_alone_needs_db_sync(server):
    _, seen, src = server
    with pytest.raises(SourceError, match="needs the db-sync backend"):
        src.discover(
            Selectors(tags={"catalyst-pilot-2026:demo"}),
            datetime.now(timezone.utc),
            datetime.now(timezone.utc),
        )
    assert seen == []


def test_the_tip_and_the_request_headers(server, monkeypatch):
    routes, seen, src = server
    routes["/blocks/latest"] = {"time": 1_800_000_000, "height": 99, "hash": "ab" * 32}
    assert src.tip() == {"block_no": 99, "hash": "ab" * 32, "time": "2027-01-15T08:00:00Z"}
    headers = seen[0][2]
    assert (headers["User-Agent"], headers["Accept"]) == ("catalyst-tx-verifier", "application/json")
    assert "project_id" not in headers
    monkeypatch.setenv("YACI_PROJECT_ID", "proj-1")
    YaciSource(src.base).tip()
    assert seen[1][2]["project_id"] == "proj-1"


def test_answers_that_are_not_data_stop_the_extraction(server, monkeypatch):
    routes, _, src = server
    assert src._get("/txs/missing") is None  # 404: not there
    routes["/txs/broken"] = 500
    with pytest.raises(SourceError, match="^/txs/broken: HTTP 500$"):
        src._get("/txs/broken")
    routes["/txs/slow"] = lambda: time.sleep(0.2) or {}
    with pytest.raises(SourceError, match="^/txs/slow: "):
        YaciSource(src.base, timeout_s=0.02)._get("/txs/slow")
    with pytest.raises(SourceError, match="^/blocks/latest: "):
        YaciSource("http://127.0.0.1:9/api").tip()  # nothing listens on the discard port
    monkeypatch.delenv("YACI_URL", raising=False)
    with pytest.raises(SourceError, match="set YACI_URL"):
        YaciSource()


def test_a_pause_before_each_request_when_asked(server, monkeypatch):
    routes, _, src = server
    routes["/blocks/latest"] = {"time": 1_800_000_000, "height": 99, "hash": "ab" * 32}
    pauses = []
    monkeypatch.setattr(time, "sleep", pauses.append)
    YaciSource(src.base, pause_s=0.25).tip()
    assert pauses == [0.25]
