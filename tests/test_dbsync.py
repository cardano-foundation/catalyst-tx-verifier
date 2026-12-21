"""The db-sync backend without a database: canned rows, typed as psycopg returns them (numeric
columns as Decimal, timestamps without a time zone, bytea as bytes), and a stand-in for psycopg.

These check what the Python does with the rows. Whether the SQL fits the live schema needs a
database with that schema.
"""

import sys
import types
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import cbor2
import pytest
from pycardano import Address, ScriptHash, VerificationKeyHash

from catalyst_tx_verifier import cli
from catalyst_tx_verifier.models.chain import Output, Tx
from catalyst_tx_verifier.sources.base import SourceError, selectors
from catalyst_tx_verifier.sources.dbsync import DbSyncSource, DbSyncStopped

from helpers import DELIVERY, PARAMS, POLICY, SCRIPT, STORE, TEAM, USDM, day, entry, h, project

TAG = {"msg": ["catalyst-pilot-2026:demo"]}
WALLET_PAY, WALLET_STAKE, USER_PAY = h("wallet-pay"), h("wallet-stake"), h("user-pay")
BLOCK_TIME = datetime(2027, 1, 20, 8, 30)  # db-sync's block.time has no time zone: it is UTC


def addr(pay, stake=None, script=False):
    part = ScriptHash if script else VerificationKeyHash
    staking = VerificationKeyHash(bytes.fromhex(stake)) if stake else None
    return Address(part(bytes.fromhex(pay)), staking).encode()


# statement fragment -> table of canned rows; the first fragment found in a statement wins
TABLES = [
    ("FROM tx t JOIN block b", "tx"),
    ("FROM reference_tx_in", "ref"),
    ("FROM tx_in ti", "in"),
    ("FROM tx_out o", "out"),
    ("FROM ma_tx_out", "assets"),
    ("FROM ma_tx_mint", "mint"),
    ("FROM redeemer", "redeemer"),
    ("FROM withdrawal", "withdrawal"),
    ("FROM tx_metadata", "metadata"),
]


class Canned(DbSyncSource):
    """No connection: `_q` answers from canned rows, keeping those the statement asks for."""

    def __init__(self, chunk_ids=500, **tables):
        self.chunk_txs, self.chunk_ids, self.tables, self.sql = 25_000, chunk_ids, tables, []

    def _q(self, sql, args):
        self.sql.append((sql, args))
        table = next(name for fragment, name in TABLES if fragment in sql)
        rows = self.tables.get(table, [])
        if "h" in args:  # by transaction hash
            wanted = {bytes(b).hex() for b in args["h"]}
            return [r for r in rows if r[1] in wanted]
        return [r for r in rows if r[0] in args["i"]]  # by transaction or output id

    def statements(self, table):
        return [args for sql, args in self.sql if next(n for f, n in TABLES if f in sql) == table]


def out_row(tx_id, out_id, src, ix, address, pay, script=False, stake=None, lovelace=2_000_000, datum=None):
    """tx_out joined as `_outputs` reads it: the stake address comes as its 29 raw bytes."""
    raw = ("e1" + stake) if stake else None
    return (tx_id, out_id, src, ix, address, pay, script, raw, Decimal(lovelace), datum)


T1, T2 = h("t1", 64), h("t2", 64)
SRC_A, SRC_B, SRC_R = h("src-a", 64), h("src-b", 64), h("src-r", 64)
WALLET = addr(WALLET_PAY, WALLET_STAKE)


def rows():
    """T1: valid, with a bit of everything; T2: failed, with nothing but an input and an output."""
    tag_entry = cbor2.dumps({674: TAG})  # db-sync's tx_metadata.bytes: the one-entry map {label: value}
    return dict(
        tx=[
            (7, T1, Decimal(180_000), 420, True, BLOCK_TIME, 3, 1234),
            (8, T2, Decimal(250_000), 300, False, BLOCK_TIME + timedelta(minutes=1), 0, 1235),
        ],
        # the inputs come out of order: the transaction sorts them by (tx, ix)
        **{
            "in": [
                out_row(7, 101, SRC_B, 1, WALLET, WALLET_PAY, stake=WALLET_STAKE, lovelace=5_000_000),
                out_row(7, 100, SRC_A, 0, addr(SCRIPT, script=True), SCRIPT, script=True, datum={"int": 1}),
                out_row(8, 105, SRC_A, 1, WALLET, WALLET_PAY, stake=WALLET_STAKE),
            ]
        },
        ref=[out_row(7, 102, SRC_R, 0, addr(STORE, script=True), STORE, script=True, datum={"int": 42})],
        out=[
            out_row(7, 104, T1, 1, addr(USER_PAY), USER_PAY, lovelace=1_200_000),
            out_row(7, 103, T1, 0, WALLET, WALLET_PAY, stake=WALLET_STAKE, lovelace=3_000_000),
            out_row(8, 106, T2, 0, WALLET, WALLET_PAY, stake=WALLET_STAKE),
        ],
        assets=[
            (103, POLICY, "6e616d6531", Decimal(10)),
            (103, POLICY, "6e616d6532", Decimal(1)),
            (101, USDM, "", Decimal(500)),
        ],
        mint=[(7, POLICY, "6e616d6531", Decimal(10)), (7, POLICY, "6f6c64", Decimal(-1))],
        redeemer=[(7, SCRIPT)],
        withdrawal=[(7, "f1" + h("rewards"), True)],
        metadata=[(7, Decimal(674), TAG, tag_entry)],
    )


def output(src, ix, address, pay, script=False, stake=None, lovelace=2_000_000, assets=None, datum=None):
    return Output(
        tx=src,
        ix=ix,
        pay=pay,
        pay_script=script,
        stake=stake,
        lovelace=lovelace,
        assets=assets or {},
        datum=datum,
        address=address,
    )


def test_rows_become_chain_neutral_transactions():
    full, failed = Canned(**rows()).fetch([T1, T2], selectors(project(), PARAMS))
    assert full == Tx(
        hash=T1,
        time=BLOCK_TIME.replace(tzinfo=timezone.utc),
        fee=180_000,
        valid=True,
        size=420,
        inputs=(
            output(SRC_A, 0, addr(SCRIPT, script=True), SCRIPT, script=True, datum={"int": 1}),
            output(
                SRC_B, 1, WALLET, WALLET_PAY, stake=WALLET_STAKE, lovelace=5_000_000, assets={USDM: {"": 500}}
            ),
        ),
        reference_inputs=(output(SRC_R, 0, addr(STORE, script=True), STORE, script=True, datum={"int": 42}),),
        outputs=(
            output(
                T1,
                0,
                WALLET,
                WALLET_PAY,
                stake=WALLET_STAKE,
                lovelace=3_000_000,
                assets={POLICY: {"6e616d6531": 10, "6e616d6532": 1}},
            ),
            output(T1, 1, addr(USER_PAY), USER_PAY, lovelace=1_200_000),  # no stake key: none
        ),
        mint={POLICY: {"6e616d6531": 10, "6f6c64": -1}},  # a burn is a negative mint
        scripts=frozenset([SCRIPT]),
        withdrawals=({"cred": h("rewards"), "script": True},),
        metadata={"674": TAG},
        metadata_cbor={"674": cbor2.dumps(TAG).hex()},  # the value, without its {label: ...} wrapper
        block_no=1234,
        block_index=3,
    )
    assert full.time.tzinfo == timezone.utc and type(full.fee) is int
    assert (failed.valid, failed.mint, failed.scripts, failed.metadata, failed.metadata_cbor) == (
        False,
        {},
        frozenset(),
        {},
        {},
    )
    assert [o.ref for o in failed.inputs + failed.outputs] == [(SRC_A, 1), (T2, 0)]


def test_detail_is_fetched_in_small_chunks():
    many = [(i, h(f"many{i}", 64), Decimal(1), 1, True, BLOCK_TIME, 0, 1) for i in range(5)]
    outs = [out_row(0, 200 + i, h("many0", 64), i, WALLET, WALLET_PAY) for i in range(9)]
    src = Canned(chunk_ids=2, tx=many, out=outs)
    fetched = src.fetch([r[1] for r in many], selectors(project(), PARAMS))
    assert sorted(t.hash for t in fetched) == sorted(r[1] for r in many)
    assert [len(a["h"]) for a in src.statements("tx")] == [2, 2, 1]
    # outputs' assets in chunks four times as large: the first chunk's nine outputs take two
    assert [len(a["i"]) for a in src.statements("assets")] == [8, 1]


def test_unknown_hashes_are_left_out_without_further_queries():
    src = Canned(**rows())
    assert [t.hash for t in src.fetch([T1, h("unknown", 64)], selectors(project(), PARAMS))] == [T1]
    src = Canned(**rows())
    assert src.fetch([h("unknown", 64)], selectors(project(), PARAMS)) == []
    assert len(src.sql) == 1  # the transaction lookup only


class Discovering(DbSyncSource):
    """Discovery without a connection: every statement answers the ids of `hits` it names."""

    def __init__(self, hits, tx_range=(10, 60)):
        self.chunk_txs, self.chunk_ids, self.sql, self.hits, self.range = 25, 2, [], hits, tx_range

    def _q(self, sql, args):
        self.sql.append((sql, args))
        if "min(t.id)" in sql:
            return [self.range]
        if "FROM stake_address" in sql:
            return [(5,)]
        if "FROM tx WHERE id" in sql:
            return [(h(f"tx{i}", 64),) for i in args["i"]]
        ids = next((ids for fragment, ids in self.hits.items() if fragment in sql), [])
        return [(i,) for i in ids if args["a"] <= i <= args["b"]]


def test_discovery_walks_the_period_in_tx_id_chunks_and_resolves_hashes_in_small_ones():
    hits = {
        "FROM redeemer": [12],
        "FROM tx_out o WHERE": [40],
        "FROM tx_in ti": [12, 55],  # found twice, listed once
        "FROM ma_tx_mint": [60],
        "FROM ma_tx_out": [33],
    }
    src = Discovering(hits)
    sel = selectors(project(footprint=[entry("script_hash", SCRIPT, "cip113")]), PARAMS)
    found = src.discover(sel, DELIVERY, day(30))
    assert found == {h(f"tx{i}", 64) for i in (12, 33, 40, 55, 60)}
    windows = sorted({(a["a"], a["b"]) for _, a in src.sql if "a" in a})
    assert windows == [(10, 34), (35, 59), (60, 60)]
    assert [a["i"] for sql, a in src.sql if "FROM tx WHERE id" in sql] == [[12, 33], [40, 55], [60]]
    stake_lookup = next(a for sql, a in src.sql if "FROM stake_address" in sql)
    team = TEAM[2:]
    assert set(stake_lookup["h"]) >= {bytes.fromhex("e1" + team), bytes.fromhex("f1" + team)}
    args = next(a for sql, a in src.sql if "FROM redeemer" in sql)
    assert args["stake_ids"] == [5] and args["scripts"] == [bytes.fromhex(SCRIPT)]
    assert args["policies"] == [b""] and args["labels"] == [-1]  # nothing declared: matches nothing


def test_a_period_without_blocks_ends_discovery_at_once():
    src = Discovering({}, tx_range=(None, None))
    sel = selectors(project(footprint=[entry("script_hash", SCRIPT, "cip113")]), PARAMS)
    assert src.discover(sel, DELIVERY, day(1)) == set()
    assert src.discover_authority(sel, DELIVERY - timedelta(days=30), DELIVERY) == set()
    assert len(src.sql) == 2  # the range lookups only
    # the period is passed in UTC, without a time zone, as block.time holds it
    assert src.sql[0][1] == {"s": datetime(2027, 1, 15), "e": datetime(2027, 1, 16, 12)}


def test_the_tip_is_the_last_block_with_a_number():
    class Tip(DbSyncSource):
        def __init__(self):
            pass

        def _q(self, sql, args):
            assert "block_no IS NOT NULL" in sql
            return [(1234, "ab" * 32, datetime(2027, 2, 10, 12))]

    assert Tip().tip() == {"block_no": 1234, "hash": "ab" * 32, "time": "2027-02-10T12:00:00Z"}


# --- the connection, with a stand-in for psycopg ----------------------------------


class FakeError(Exception):
    pass


@pytest.fixture
def psycopg(monkeypatch):
    """A psycopg stand-in: `connected` records connect's arguments and every statement run."""
    state = types.SimpleNamespace(kwargs=None, statements=[], fail_connect=False, fail_on=None)

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, args=None):
            state.statements.append(sql)
            if state.fail_on and state.fail_on in sql:
                raise FakeError("canceling statement due to statement timeout")

        def fetchall(self):
            return [(1,)]

    class Connection:
        def cursor(self):
            return Cursor()

    def connect(**kwargs):
        state.kwargs = kwargs
        if state.fail_connect:
            raise FakeError("connection refused")
        return Connection()

    monkeypatch.setitem(sys.modules, "psycopg", types.SimpleNamespace(connect=connect, Error=FakeError))
    for key, value in dict(HOST="db.local", PORT="6543", NAME="dbsync", USER="ro", PASSWORD="").items():
        monkeypatch.setenv(f"DBSYNC_{key}", value)
    return state


def test_the_session_is_read_only_and_every_statement_is_bounded(psycopg, monkeypatch):
    DbSyncSource(statement_timeout_s=7)
    assert psycopg.kwargs == {
        "host": "db.local",
        "port": 6543,
        "dbname": "dbsync",
        "user": "ro",
        "connect_timeout": 10,
        "autocommit": True,
    }  # no password set: none sent
    assert psycopg.statements == [
        "SET statement_timeout = '7s'",
        "SET max_parallel_workers_per_gather = 0",
        "SET default_transaction_read_only = on",
    ]
    monkeypatch.setenv("DBSYNC_PASSWORD", "pw")
    DbSyncSource()
    assert psycopg.kwargs["password"] == "pw" and psycopg.statements[-3] == "SET statement_timeout = '120s'"


def test_a_lost_connection_stops_the_run_and_is_never_retried(psycopg):
    psycopg.fail_connect = True
    with pytest.raises(DbSyncStopped, match="cannot reach db-sync"):
        DbSyncSource()
    psycopg.fail_connect, psycopg.fail_on = False, "SET default_transaction_read_only"
    with pytest.raises(DbSyncStopped, match="cannot reach db-sync"):
        DbSyncSource()
    psycopg.fail_on = None
    src = DbSyncSource()
    assert src._q("SELECT 1", {}) == [(1,)]
    psycopg.fail_on = "SELECT"
    before = len(psycopg.statements)
    with pytest.raises(DbSyncStopped, match="Not retrying; check the connection and run again"):
        src._q("SELECT 1", {})
    assert len(psycopg.statements) == before + 1  # one attempt
    assert issubclass(DbSyncStopped, SourceError)  # the command line ends with exit code 1


def test_without_the_extra_the_backend_says_how_to_install_it(monkeypatch, tmp_path, capsys):
    monkeypatch.setitem(sys.modules, "psycopg", None)  # import psycopg raises ImportError
    with pytest.raises(SourceError, match="uv sync --extra dbsync"):
        DbSyncSource()
    projects = tmp_path / "projects"
    (projects / "p").mkdir(parents=True)
    doc = (cli.TOOL / "projects" / "example-project" / "project.yaml").read_text()
    (projects / "p" / "project.yaml").write_text(
        doc.replace("m1_delivery: null", 'm1_delivery: "2027-01-15"')
    )
    argv = ["--projects", str(projects), "extract", "--source", "dbsync", "--out", str(tmp_path / "f.json")]
    assert cli.main(argv) == 1
    assert "error: install the db-sync extra: uv sync --extra dbsync" in capsys.readouterr().err
