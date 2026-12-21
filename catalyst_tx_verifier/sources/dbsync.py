"""cardano-db-sync backend (read-only Postgres, standard schema).

How it reads:
- It connects to the host and port in the environment, in a read-only session, and nothing else.
- One run = one bounded extraction. Every statement runs under a statement timeout; discovery
  walks the window in tx-id chunks; detail is fetched in small id chunks.
- A timeout or a lost connection stops the run with DbSyncStopped. It never retries.

Written against the documented schema (tx_out.payment_cred / address_has_script /
stake_address_id; `consumed_by_tx_id` is not relied on). Check one project with known activity
before trusting an extraction from a new instance.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

from ..models.chain import Output, Selectors, Tx
from ..settings import DbSyncSettings
from .base import ChainSource, SourceError, metadatum_value

log = logging.getLogger(__name__)


def _block(block_no: int, block_hash: str, time: datetime) -> dict:
    return {
        "block_no": block_no,
        "hash": block_hash,
        "time": time.replace(tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


class DbSyncStopped(SourceError):
    pass


def _conninfo() -> dict:
    s = DbSyncSettings()
    info = {"host": s.host, "port": s.port, "dbname": s.name, "user": s.user, "connect_timeout": 10}
    return {**info, "password": s.password} if s.password else info


def _stake_raw(wallets, mainnet: bool) -> set[str]:
    """Reward-address bytes (hex) of the `s:` wallets, key and script header."""
    headers = ("e1", "f1") if mainnet else ("e0", "f0")
    return {p + k[2:] for k in wallets if k.startswith("s:") for p in headers}


def _b(hexes) -> list:
    return [bytes.fromhex(h) for h in sorted(hexes)] or [b""]


def _chunks(items: list, size: int):
    for i in range(0, len(items), size):
        yield items[i : i + size]


_OUT_COLS = """o.id, encode(st.hash, 'hex'), o.index, o.address, encode(o.payment_cred, 'hex'),
       o.address_has_script, encode(sa.hash_raw, 'hex'), o.value, d.value"""
_OUT_JOINS = """JOIN tx st ON st.id = o.tx_id
       LEFT JOIN stake_address sa ON sa.id = o.stake_address_id
       LEFT JOIN datum d ON d.id = o.inline_datum_id"""


class DbSyncSource(ChainSource):
    name = "cardano-db-sync"

    def __init__(self, statement_timeout_s: int = 120, chunk_txs: int = 25_000, chunk_ids: int = 500):
        try:
            import psycopg
        except ImportError as e:
            raise SourceError("install the db-sync extra: uv sync --extra dbsync") from e
        self._psycopg = psycopg
        self.chunk_txs, self.chunk_ids = chunk_txs, chunk_ids
        try:
            self.conn = psycopg.connect(**_conninfo(), autocommit=True)
            with self.conn.cursor() as cur:
                cur.execute(f"SET statement_timeout = '{int(statement_timeout_s)}s'")
                cur.execute("SET max_parallel_workers_per_gather = 0")
                cur.execute("SET default_transaction_read_only = on")
        except psycopg.Error as e:
            raise DbSyncStopped(f"cannot reach db-sync: {e}") from e

    def _q(self, sql: str, args: dict) -> list:
        try:
            with self.conn.cursor() as cur:
                cur.execute(sql, args)
                return cur.fetchall()
        except self._psycopg.Error as e:
            raise DbSyncStopped(
                f"query stopped ({type(e).__name__}): it timed out or the connection dropped. "
                "Not retrying; check the connection and run again."
            ) from e

    def tip(self) -> dict:
        (row,) = self._q(
            "SELECT block_no, encode(hash, 'hex'), time FROM block WHERE block_no IS NOT NULL "
            "ORDER BY id DESC LIMIT 1",
            {},
        )
        return _block(*row)

    def block(self, block_no: int) -> dict:
        rows = self._q(
            "SELECT block_no, encode(hash, 'hex'), time FROM block WHERE block_no = %(n)s",
            {"n": block_no},
        )
        if not rows:
            raise SourceError(f"block {block_no} is not in db-sync")
        return _block(*rows[0])

    def _tx_range(self, start: datetime, end: datetime):
        s, e = (t.astimezone(timezone.utc).replace(tzinfo=None) for t in (start, end))
        ((lo, hi),) = self._q(
            """WITH w AS (SELECT min(id) AS a, max(id) AS b FROM block WHERE time >= %(s)s AND time < %(e)s)
               SELECT min(t.id), max(t.id) FROM tx t, w WHERE t.block_id BETWEEN w.a AND w.b""",
            {"s": s, "e": e},
        )
        return lo, hi

    def discover(self, sel: Selectors, start: datetime, end: datetime) -> set:
        log.info(
            f"db-sync: resolving tx id range for {start:%Y-%m-%d} → {end:%Y-%m-%d}",
            extra={"event": "dbsync_range", "period_start": start.isoformat(), "period_end": end.isoformat()},
        )
        lo, hi = self._tx_range(start, end)
        if lo is None:
            log.info("db-sync: no blocks in range", extra={"event": "dbsync_range_empty"})
            return set()
        log.info(
            f"db-sync: scanning tx ids {lo}–{hi}",
            extra={"event": "dbsync_scan", "tx_id_lo": lo, "tx_id_hi": hi},
        )
        scripts, policies = _b(sel.scripts), _b(sel.policies)
        stake = _b(_stake_raw(sel.wallets, sel.mainnet))
        pay = _b({k[2:] for k in sel.wallets if k.startswith("p:")})
        stake_ids = [
            r[0] for r in self._q("SELECT id FROM stake_address WHERE hash_raw = ANY(%(h)s)", {"h": stake})
        ] or [-1]
        queries = [
            # a declared script ran (Plutus redeemer)
            "SELECT DISTINCT tx_id FROM redeemer WHERE tx_id BETWEEN %(a)s AND %(b)s AND script_hash = ANY(%(scripts)s)",
            # an output was created at a declared script or address
            "SELECT DISTINCT tx_id FROM tx_out o WHERE o.tx_id BETWEEN %(a)s AND %(b)s "
            "AND (o.payment_cred = ANY(%(scripts)s) OR o.address = ANY(%(addresses)s))",
            # an output at a declared script or address was spent, or an own wallet paid (A4.2)
            "SELECT DISTINCT ti.tx_in_id FROM tx_in ti JOIN tx_out o ON o.tx_id = ti.tx_out_id AND o.index = ti.tx_out_index "
            "WHERE ti.tx_in_id BETWEEN %(a)s AND %(b)s AND (o.payment_cred = ANY(%(scripts)s) "
            "OR o.address = ANY(%(addresses)s) OR o.payment_cred = ANY(%(pay)s) OR o.stake_address_id = ANY(%(stake_ids)s))",
            # a declared policy minted or burned
            "SELECT DISTINCT mm.tx_id FROM ma_tx_mint mm JOIN multi_asset ma ON ma.id = mm.ident "
            "WHERE mm.tx_id BETWEEN %(a)s AND %(b)s AND (ma.policy = ANY(%(policies)s) OR ma.policy = ANY(%(scripts)s))",
            # a declared policy's token was paid out
            "SELECT DISTINCT o.tx_id FROM ma_tx_out mto JOIN multi_asset ma ON ma.id = mto.ident "
            "JOIN tx_out o ON o.id = mto.tx_out_id WHERE ma.policy = ANY(%(policies)s) AND o.tx_id BETWEEN %(a)s AND %(b)s",
            # a CIP-0170 record (label 170 carries only attestation records)
            "SELECT DISTINCT tx_id FROM tx_metadata WHERE tx_id BETWEEN %(a)s AND %(b)s AND key = ANY(%(labels)s)",
        ]
        if sel.tags:  # no placeholder: `?| ['']` would match every CIP-20 message with an empty line
            # the message tag: exact element of the CIP-20 msg list, filtered in the database so a
            # busy label never pulls the network's messages
            queries.append(
                "SELECT DISTINCT tx_id FROM tx_metadata WHERE tx_id BETWEEN %(a)s AND %(b)s "
                "AND key = %(tag_label)s AND (json -> 'msg') ?| %(tags)s"
            )
        args = {
            "scripts": scripts,
            "policies": policies,
            "addresses": sorted(sel.addresses) or [""],
            "pay": pay,
            "stake_ids": stake_ids,
            "labels": [int(x) for x in sel.labels] or [-1],
            "tag_label": int(sel.tag_label),
            "tags": sorted(sel.tags),
        }
        ids: set = set()
        chunks = list(range(lo, hi + 1, self.chunk_txs))
        for i, a in enumerate(chunks, 1):
            window = {**args, "a": a, "b": min(a + self.chunk_txs - 1, hi)}
            for sql in queries:
                ids.update(r[0] for r in self._q(sql, window))
            log.info(
                f"db-sync: discover chunk {i}/{len(chunks)} ({len(ids)} tx id(s) so far)",
                extra={
                    "event": "dbsync_discover_chunk",
                    "chunk": i,
                    "chunks": len(chunks),
                    "tx_ids": len(ids),
                },
            )
        return self._hashes(ids)

    def discover_authority(self, sel: Selectors, start: datetime, end: datetime) -> set:
        """One bounded statement per tx-id chunk of the period before delivery."""
        lo, hi = self._tx_range(start, end)
        if lo is None:
            return set()
        args = {
            "label": int(next(iter(sel.labels))),
            "schemas": sorted(sel.authority_schemas) or [""],
            "signers": sorted(sel.authority_signers) or [""],
        }
        ids: set = set()
        chunks = list(range(lo, hi + 1, self.chunk_txs))
        for i, a in enumerate(chunks, 1):
            ids.update(
                r[0]
                for r in self._q(
                    "SELECT DISTINCT tx_id FROM tx_metadata WHERE tx_id BETWEEN %(a)s AND %(b)s AND key = %(label)s "
                    "AND json ->> 't' IN ('AUTH_BEGIN', 'AUTH_END') "
                    "AND (json ->> 's' = ANY(%(schemas)s) OR json ->> 'i' = ANY(%(signers)s))",
                    {**args, "a": a, "b": min(a + self.chunk_txs - 1, hi)},
                )
            )
            log.info(
                f"db-sync: authority chunk {i}/{len(chunks)} ({len(ids)} tx id(s) so far)",
                extra={
                    "event": "dbsync_authority_chunk",
                    "chunk": i,
                    "chunks": len(chunks),
                    "tx_ids": len(ids),
                },
            )
        return self._hashes(ids)

    def _hashes(self, ids: set) -> set:
        hashes: set[str] = set()
        id_parts = list(_chunks(sorted(ids), self.chunk_ids))
        for i, part in enumerate(id_parts, 1):
            hashes.update(
                r[0] for r in self._q("SELECT encode(hash, 'hex') FROM tx WHERE id = ANY(%(i)s)", {"i": part})
            )
            log.info(
                f"db-sync: resolving hashes {i}/{len(id_parts)}",
                extra={"event": "dbsync_resolve_hashes", "chunk": i, "chunks": len(id_parts)},
            )
        return hashes

    def network_fees(self, first: date, last: date) -> dict:
        """One bounded statement per UTC day: that day's block-id range, then its transactions' fees."""
        out, day = {}, first
        days = (last - first).days + 1
        n = 0
        while day <= last:
            s = datetime(day.year, day.month, day.day)
            ((fee,),) = self._q(
                """WITH w AS (SELECT min(id) AS a, max(id) AS b FROM block WHERE time >= %(s)s AND time < %(e)s)
                   SELECT coalesce(sum(t.fee), 0) FROM tx t, w WHERE t.block_id BETWEEN w.a AND w.b""",
                {"s": s, "e": s + timedelta(days=1)},
            )
            out[day.isoformat()] = int(fee)
            day += timedelta(days=1)
            n += 1
            if n == days or n % 30 == 0:
                log.info(
                    f"db-sync: network fees {n}/{days} day(s)",
                    extra={"event": "dbsync_network_fees", "day_n": n, "days": days},
                )
        return out

    def fetch(self, hashes: list, sel: Selectors) -> list:
        out = []
        parts = list(_chunks(list(hashes), self.chunk_ids))
        total = len(hashes)
        for i, part in enumerate(parts, 1):
            out.extend(self._fetch(part))
            log.info(
                f"db-sync: fetched {len(out)}/{total} transaction(s) (chunk {i}/{len(parts)})",
                extra={
                    "event": "dbsync_fetch_chunk",
                    "fetched": len(out),
                    "total": total,
                    "chunk": i,
                    "chunks": len(parts),
                },
            )
        return out

    def _fetch(self, hashes: list) -> list:
        rows = self._q(
            "SELECT t.id, encode(t.hash, 'hex'), t.fee, t.size, t.valid_contract, b.time, t.block_index, b.block_no "
            "FROM tx t JOIN block b ON b.id = t.block_id WHERE t.hash = ANY(%(h)s)",
            {"h": _b(hashes)},
        )
        ids = [r[0] for r in rows]
        if not ids:
            return []
        outputs = self._outputs(ids)
        mints, scripts, withdrawals, metadata, raw = self._extras({"i": ids})

        def order(os_):
            return tuple(sorted(os_, key=lambda o: (o.tx, o.ix)))

        return [
            Tx(
                hash=tx_hash,
                time=time.replace(tzinfo=timezone.utc),
                fee=int(fee),
                valid=bool(valid),
                size=size,
                inputs=order(outputs["in"].get(tid, [])),
                reference_inputs=order(outputs["ref"].get(tid, [])),
                outputs=order(outputs["out"].get(tid, [])),
                mint=mints.get(tid, {}),
                scripts=frozenset(scripts.get(tid, ())),
                withdrawals=tuple(withdrawals.get(tid, [])),
                metadata=metadata.get(tid, {}),
                metadata_cbor=raw.get(tid, {}),
                block_no=block_no,
                block_index=int(block_index),
            )
            for tid, tx_hash, fee, size, valid, time, block_index, block_no in rows
        ]

    def _outputs(self, ids: list) -> dict:
        """{"out" | "in" | "ref": {tx id: [Output]}}: what the transactions create, spend and read."""
        i = {"i": ids}
        rows = {
            "out": self._q(
                f"SELECT o.tx_id, {_OUT_COLS} FROM tx_out o {_OUT_JOINS} WHERE o.tx_id = ANY(%(i)s)", i
            ),
            "in": self._q(
                f"SELECT ti.tx_in_id, {_OUT_COLS} FROM tx_in ti JOIN tx_out o ON o.tx_id = ti.tx_out_id "
                f"AND o.index = ti.tx_out_index {_OUT_JOINS} WHERE ti.tx_in_id = ANY(%(i)s)",
                i,
            ),
            "ref": self._q(
                f"SELECT ti.tx_in_id, {_OUT_COLS} FROM reference_tx_in ti JOIN tx_out o ON o.tx_id = ti.tx_out_id "
                f"AND o.index = ti.tx_out_index {_OUT_JOINS} WHERE ti.tx_in_id = ANY(%(i)s)",
                i,
            ),
        }
        assets = self._assets(sorted({r[1] for data in rows.values() for r in data}))

        def build(row) -> Output:
            _, oid, src, index, address, pay, has_script, stake_raw, value, datum = row
            return Output(
                tx=src,
                ix=index,
                pay=pay,
                pay_script=bool(has_script),
                stake=stake_raw[-56:] if stake_raw else None,
                lovelace=int(value),
                assets=assets.get(oid, {}),
                datum=datum,
                address=address,
            )

        grouped: dict = {key: {} for key in rows}
        for key, data in rows.items():
            for row in data:
                grouped[key].setdefault(row[0], []).append(build(row))
        return grouped

    def _assets(self, out_ids: list) -> dict:
        assets: dict = {}
        for part in _chunks(out_ids, self.chunk_ids * 4):
            for oid, policy, name, qty in self._q(
                "SELECT mto.tx_out_id, encode(ma.policy, 'hex'), encode(ma.name, 'hex'), mto.quantity "
                "FROM ma_tx_out mto JOIN multi_asset ma ON ma.id = mto.ident WHERE mto.tx_out_id = ANY(%(i)s)",
                {"i": part},
            ):
                assets.setdefault(oid, {}).setdefault(policy, {})[name] = int(qty)
        return assets

    def _extras(self, i: dict) -> tuple[dict, dict, dict, dict, dict]:
        """Per transaction id: mint, redeemer scripts, withdrawals, metadata as JSON and as bytes."""
        mints: dict = {}
        for tid, policy, name, qty in self._q(
            "SELECT mm.tx_id, encode(ma.policy, 'hex'), encode(ma.name, 'hex'), mm.quantity "
            "FROM ma_tx_mint mm JOIN multi_asset ma ON ma.id = mm.ident WHERE mm.tx_id = ANY(%(i)s)",
            i,
        ):
            mints.setdefault(tid, {}).setdefault(policy, {})[name] = int(qty)
        scripts: dict = {}
        for tid, script in self._q(
            "SELECT tx_id, encode(script_hash, 'hex') FROM redeemer WHERE tx_id = ANY(%(i)s) AND script_hash IS NOT NULL",
            i,
        ):
            scripts.setdefault(tid, set()).add(script)
        withdrawals: dict = {}
        for tid, stake_raw, is_script in self._q(
            "SELECT w.tx_id, encode(sa.hash_raw, 'hex'), sa.script_hash IS NOT NULL FROM withdrawal w "
            "JOIN stake_address sa ON sa.id = w.addr_id WHERE w.tx_id = ANY(%(i)s)",
            i,
        ):
            withdrawals.setdefault(tid, []).append({"cred": stake_raw[-56:], "script": bool(is_script)})
        metadata: dict = {}
        raw: dict = {}
        for tid, key, value, entry in self._q(
            "SELECT tx_id, key, json, bytes FROM tx_metadata WHERE tx_id = ANY(%(i)s)", i
        ):
            metadata.setdefault(tid, {})[str(key)] = value
            # db-sync re-encodes the metadatum (definite lengths, shortest integers): a transaction
            # encoded otherwise shows a digest mismatch (tx_cbor.bytes holds the original)
            raw.setdefault(tid, {})[str(key)] = metadatum_value(bytes(entry)).hex()
        return mints, scripts, withdrawals, metadata, raw
