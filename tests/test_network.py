"""Slice T: the network named in the parameter set drives discovery encodings (D18)."""

import json

import pytest
from pydantic import ValidationError

from catalyst_tx_verifier import cli
from catalyst_tx_verifier.models.params import Params
from catalyst_tx_verifier.sources.base import selectors, write_facts
from catalyst_tx_verifier.sources.dbsync import DbSyncSource, _stake_raw
from catalyst_tx_verifier.sources.yaci import YaciSource

from helpers import PARAMS, SCRIPT, entry, project

STAKE, PAY = "ab" * 28, "cd" * 28
WALLETS = {"s:" + STAKE, "p:" + PAY}


def _testnet():
    return Params(**{**PARAMS.raw, "network": "devnet"})


def test_params_network_rejects_unknown():
    for bad in ("testnet", "Mainnet", "main", ""):
        with pytest.raises(ValidationError):
            Params(**{**PARAMS.raw, "network": bad})


def test_params_network():
    assert PARAMS.network == "mainnet" and PARAMS.mainnet
    t = _testnet()
    assert t.network == "devnet" and not t.mainnet


def test_stake_raw_both_ways():
    assert _stake_raw(WALLETS, True) == {"e1" + STAKE, "f1" + STAKE}
    assert _stake_raw(WALLETS, False) == {"e0" + STAKE, "f0" + STAKE}


def test_selectors_carry_flag():
    p = project(footprint=[entry("script_hash", SCRIPT, "cip113")])
    assert selectors(p, PARAMS).mainnet is True
    assert selectors(p, _testnet()).mainnet is False


class Recording(YaciSource):
    def __init__(self):
        super().__init__("http://yaci.invalid")
        self.paths = []

    def _get(self, path, **query):
        self.paths.append(path)
        return []


def discovered_paths(params):
    p = project(footprint=[entry("script_hash", SCRIPT, "cip113")])
    sel = selectors(p, params)
    sel.wallets = set(WALLETS)
    src = Recording()
    src.discover(sel, PARAMS.epoch_start(680), PARAMS.epoch_start(700))
    return src.paths


# Independent vectors (PyCardano `Address(...).encode()`), for SCRIPT, PAY and STAKE above.
VECTORS = {
    True: (
        "addr1w9ekxunfwp68xcmjd9c8gumrwf5hqarnvdexjur5wd3hy6gsfthjp",
        "addr1v8xumnwdehxumnwdehxumnwdehxumnwdehxumnwdehxumng0vnkam",
        "stake1ux46h2at4w46h2at4w46h2at4w46h2at4w46h2at4w46h2cfk870n",
        "stake17x46h2at4w46h2at4w46h2at4w46h2at4w46h2at4w46h2cq7m7cn",
    ),
    False: (
        "addr_test1wpekxunfwp68xcmjd9c8gumrwf5hqarnvdexjur5wd3hy6gtpltay",
        "addr_test1vrxumnwdehxumnwdehxumnwdehxumnwdehxumnwdehxumng5y82j7",
        "stake_test1uz46h2at4w46h2at4w46h2at4w46h2at4w46h2at4w46h2cwudutw",
        "stake_test17z46h2at4w46h2at4w46h2at4w46h2at4w46h2at4w46h2c853uuw",
    ),
}


def test_yaci_paths_per_network():
    for params, mainnet in ((PARAMS, True), (_testnet(), False)):
        script_addr, pay_addr, stake_key, stake_script = VECTORS[mainnet]
        assert discovered_paths(params) == [
            f"/scripts/{SCRIPT}/redeemers",
            f"/addresses/{script_addr}/transactions",
            f"/assets/policy/{SCRIPT}",
            f"/addresses/{pay_addr}/transactions",
            f"/accounts/{stake_key}/addresses",
            f"/accounts/{stake_script}/addresses",
        ]


class RecordingDbSync(DbSyncSource):
    def __init__(self):  # no connection: _q records instead
        self.chunk_txs, self.chunk_ids, self.sql = 25_000, 500, []

    def _q(self, sql, args):
        self.sql.append((sql, args))
        return [(1, 1)] if "min(t.id)" in sql else []


def dbsync_tag_queries(footprint):
    src = RecordingDbSync()
    src.discover(
        selectors(project(footprint=footprint), PARAMS), PARAMS.epoch_start(680), PARAMS.epoch_start(700)
    )
    return [args["tags"] for sql, args in src.sql if "?|" in sql]


def test_dbsync_tag_query_only_with_a_tag():
    # an empty-string placeholder matched every CIP-20 message holding an empty line
    assert dbsync_tag_queries([entry("script_hash", SCRIPT, "cip113")]) == []
    assert dbsync_tag_queries([entry("message_tag", "demo-project", None)]) == [
        ["catalyst-pilot-2026:demo-project"]
    ]


def test_facts_from_frozen_params_say_mainnet(tmp_path):
    write_facts(tmp_path / "f.json", "x", {"time": "2027-01-01T00:00:00Z"}, {}, network=PARAMS.network)
    assert json.loads((tmp_path / "f.json").read_text())["network"] == "mainnet"


def test_yaci_http_timeout_is_an_option():
    assert (
        cli._source("yaci", "http://yaci.invalid", 120, 75).timeout_s == 75
    )  # a slow Yaci needs more than 30 s
