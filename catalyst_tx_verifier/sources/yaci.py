"""Yaci Store backend, through its Blockfrost-compatible REST API.

Yaci Store 3.x serves the Blockfrost API shape under /api/v1/blockfrost when its `blockfrost`
profile is enabled. Set YACI_URL to that base, for example
http://localhost:8080/api/v1/blockfrost. The same code works against any server that speaks the
Blockfrost API (YACI_PROJECT_ID is sent as the project_id header when set).

Differences from db-sync, handled here:
- the API has no mint endpoint: the mint is derived as outputs minus inputs per asset, which is
  exact because a valid transaction conserves value;
- metadata cannot be filtered by content: the message tag is checked on the transactions found
  through the project's other identifiers, and an integration identified by its tag alone needs
  the db-sync backend;
- inline datums come as CBOR: their JSON form is fetched from /scripts/datum/{hash}, only for the
  outputs whose datum the rules read.

The Blockfrost profile is beta in Yaci Store 3.x: compare one project's facts with a db-sync
extraction before relying on it.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from pycardano import Address, Network, ScriptHash, VerificationKeyHash

from ..address import parse_address
from ..models.chain import Assets, Output, Selectors, Tx
from ..settings import YaciSettings
from .base import ChainSource, SourceError, metadatum_value

log = logging.getLogger(__name__)


def _block(b: dict) -> dict:
    """A Blockfrost block in tip()'s shape."""
    when = datetime.fromtimestamp(b["time"], tz=timezone.utc)
    return {"block_no": b["height"], "hash": b["hash"], "time": when.strftime("%Y-%m-%dT%H:%M:%SZ")}


class YaciSource(ChainSource):
    name = "yaci-store"

    def __init__(self, base_url: str | None = None, timeout_s: int = 30, pause_s: float = 0.0):
        settings = YaciSettings()
        self.base = (base_url or settings.url).rstrip("/")
        if not self.base:
            raise SourceError("set YACI_URL to the Blockfrost-compatible base URL of your Yaci Store")
        self.headers = {"Accept": "application/json", "User-Agent": "catalyst-tx-verifier"}
        if settings.project_id:
            self.headers["project_id"] = settings.project_id
        self.timeout_s, self.pause_s = timeout_s, pause_s

    def _get(self, path: str, **query):
        url = f"{self.base}{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        if self.pause_s:
            time.sleep(self.pause_s)
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, headers=self.headers), timeout=self.timeout_s
            ) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise SourceError(f"{path}: HTTP {e.code}") from e
        except (urllib.error.URLError, TimeoutError) as e:
            raise SourceError(f"{path}: {e}") from e

    def _pages(self, path: str, stop=None, **query):
        """Newest first; stops at an empty page or when `stop(row)` is true."""
        page = 1
        while True:
            rows = self._get(path, page=page, count=100, order="desc", **query) or []
            for row in rows:
                if stop and stop(row):
                    return
                yield row
            if len(rows) < 100:
                return
            page += 1

    def tip(self) -> dict:
        return _block(self._get("/blocks/latest"))

    def block(self, block_no: int) -> dict:
        if (b := self._get(f"/blocks/{block_no}")) is None:
            raise SourceError(f"block {block_no} is not in Yaci Store")
        return _block(b)

    def discover(self, sel: Selectors, start: datetime, end: datetime) -> set:
        if sel.tags and not (sel.scripts or sel.policies or sel.addresses or sel.labels):
            raise SourceError("a project identified by its message tag alone needs the db-sync backend")
        window = (start.timestamp(), end.timestamp())
        network = Network.MAINNET if sel.mainnet else Network.TESTNET
        found: set = set()
        scripts = sorted(sel.scripts)
        for i, script in enumerate(scripts, 1):
            log.info(
                f"yaci: script {i}/{len(scripts)} {script[:8]}… ({len(found)} so far)",
                extra={
                    "event": "yaci_script",
                    "chunk": i,
                    "chunks": len(scripts),
                    "found": len(found),
                    "script": script,
                },
            )
            for row in self._pages(f"/scripts/{script}/redeemers"):  # every execution
                found.add(row["tx_hash"])
            self._by_address(
                Address(ScriptHash(bytes.fromhex(script)), network=network).encode(), window, found
            )
        for address in sorted(sel.addresses):
            log.info(
                f"yaci: address {address[:24]}… ({len(found)} so far)",
                extra={"event": "yaci_address", "found": len(found), "address": address},
            )
            self._by_address(address, window, found)
        self._by_policies(sorted(sel.policies | sel.scripts), window, found)
        for label in sorted(sel.labels):
            log.info(
                f"yaci: metadata label {label} ({len(found)} so far)",
                extra={"event": "yaci_label", "found": len(found), "label": label},
            )
            for row in self._pages(f"/metadata/txs/labels/{label}"):
                found.add(row["tx_hash"])
        self._by_wallets(sorted(sel.wallets), network, window, found)
        return found

    def _in_window(self, path: str, window: tuple, found: set) -> None:
        """Rows of a newest-first listing whose block time is inside the window."""
        lo, hi = window
        for row in self._pages(path, stop=lambda r: r.get("block_time", lo) < lo):
            if row.get("block_time", lo) < hi:
                found.add(row["tx_hash"])

    def _by_address(self, address: str, window: tuple, found: set) -> None:
        self._in_window(f"/addresses/{address}/transactions", window, found)

    def _by_policies(self, policies: list, window: tuple, found: set) -> None:
        for i, policy in enumerate(policies, 1):
            log.info(
                f"yaci: policy {i}/{len(policies)} {policy[:8]}… ({len(found)} so far)",
                extra={
                    "event": "yaci_policy",
                    "chunk": i,
                    "chunks": len(policies),
                    "found": len(found),
                    "policy": policy,
                },
            )
            for asset in self._pages(f"/assets/policy/{policy}"):
                self._in_window(f"/assets/{asset['asset']}/transactions", window, found)

    def _by_wallets(self, wallets: list, network: Network, window: tuple, found: set) -> None:
        """Own wallets: transfers that fund users (A4.2)."""
        for i, key in enumerate(wallets, 1):
            log.info(
                f"yaci: own wallet {i}/{len(wallets)} ({len(found)} so far)",
                extra={"event": "yaci_wallet", "chunk": i, "chunks": len(wallets), "found": len(found)},
            )
            cred = bytes.fromhex(key[2:])
            if key.startswith("s:"):
                for hash_type in (VerificationKeyHash, ScriptHash):
                    stake = Address(staking_part=hash_type(cred), network=network).encode()
                    for a in self._pages(f"/accounts/{stake}/addresses"):
                        self._by_address(a["address"], window, found)
            else:
                self._by_address(Address(VerificationKeyHash(cred), network=network).encode(), window, found)

    def fetch(self, hashes: list, sel: Selectors) -> list:
        txs = []
        total = len(hashes)
        for i, h in enumerate(hashes, 1):
            t = self._tx(h, sel)
            if t is not None:
                txs.append(t)
            if i == total or i % 25 == 0:
                log.info(
                    f"yaci: fetched {i}/{total} transaction(s)",
                    extra={"event": "yaci_fetch", "fetched": i, "total": total},
                )
        return txs

    def _output(self, raw: dict, tx_hash: str, sel: Selectors) -> Output:
        parsed = parse_address(raw["address"])
        lovelace = 0
        assets: Assets = {}
        for a in raw["amount"]:
            if a["unit"] == "lovelace":
                lovelace = int(a["quantity"])
            else:
                assets.setdefault(a["unit"][:56], {})[a["unit"][56:]] = int(a["quantity"])
        datum = None
        if raw.get("inline_datum") and raw.get("data_hash") and parsed.pay in sel.datum_scripts:
            datum = (self._get(f"/scripts/datum/{raw['data_hash']}") or {}).get("json_value")
        return Output(
            tx=raw.get("tx_hash", tx_hash),
            ix=int(raw["output_index"]),
            pay=parsed.pay,
            pay_script=parsed.pay_script,
            stake=parsed.stake,
            lovelace=lovelace,
            assets=assets,
            datum=datum,
            address=raw["address"],
        )

    def _metadata(self, tx_hash: str) -> tuple[dict, dict]:
        """Per label: the metadata as JSON, and the CBOR of its value as hex."""
        metadata = {
            str(m["label"]): m["json_metadata"] for m in (self._get(f"/txs/{tx_hash}/metadata") or [])
        }
        # Yaci Store re-encodes each label's CBOR: a multi-key map can come back with its keys in
        # another order than on chain, so a digest over these bytes may fail (README, Chain sources)
        raw = {}
        for m in (self._get(f"/txs/{tx_hash}/metadata/cbor") or []) if metadata else []:
            # Blockfrost sends `metadata`; Yaci Store 0.1.30 only the older `cbor_metadata`, \x-prefixed in Blockfrost
            hexed = m.get("metadata") or (m.get("cbor_metadata") or "").removeprefix("\\x")
            if hexed:  # the value, or Blockfrost's {label: value}: either way the value is kept
                raw[str(m["label"])] = metadatum_value(bytes.fromhex(hexed), int(m["label"])).hex()
        return metadata, raw

    def _tx(self, tx_hash: str, sel: Selectors) -> Tx | None:
        head = self._get(f"/txs/{tx_hash}")
        if head is None:
            return None
        utxos = self._get(f"/txs/{tx_hash}/utxos") or {"inputs": [], "outputs": []}
        valid = bool(head.get("valid_contract", True))
        # a failed transaction consumes its collateral; a valid one never touches it
        ins = [i for i in utxos["inputs"] if not i.get("reference") and bool(i.get("collateral")) != valid]
        refs = [i for i in utxos["inputs"] if i.get("reference")]
        outs = [o for o in utxos["outputs"] if bool(o.get("collateral")) != valid]
        inputs = tuple(self._output(i, tx_hash, sel) for i in ins)
        outputs = tuple(self._output(o, tx_hash, sel) for o in outs)
        mint: dict = {}
        if valid:
            for sign, group in ((1, outputs), (-1, inputs)):
                for o in group:
                    for policy, names in o.assets.items():
                        for name, qty in names.items():
                            mint.setdefault(policy, {})[name] = mint.get(policy, {}).get(name, 0) + sign * qty
            mint = {p: {n: q for n, q in names.items() if q} for p, names in mint.items()}
            mint = {p: names for p, names in mint.items() if names}
        scripts = (
            {r["script_hash"] for r in (self._get(f"/txs/{tx_hash}/redeemers") or [])}
            if head.get("redeemer_count", 1)
            else set()
        )
        withdrawals = []
        if head.get("withdrawal_count", 1):
            for w in self._get(f"/txs/{tx_hash}/withdrawals") or []:
                parsed = parse_address(w["address"])
                withdrawals.append({"cred": parsed.stake, "script": parsed.stake_script})
        metadata, raw = self._metadata(tx_hash)
        return Tx(
            hash=tx_hash,
            time=datetime.fromtimestamp(head["block_time"], tz=timezone.utc),
            fee=int(head["fees"]),
            valid=valid,
            size=head.get("size"),
            inputs=tuple(sorted(inputs, key=lambda o: (o.tx, o.ix))),
            reference_inputs=tuple(
                sorted((self._output(r, tx_hash, sel) for r in refs), key=lambda o: (o.tx, o.ix))
            ),
            outputs=tuple(sorted(outputs, key=lambda o: (o.tx, o.ix))),
            mint=mint,
            scripts=frozenset(scripts),
            withdrawals=tuple(withdrawals),
            metadata=metadata,
            metadata_cbor=raw,
            block_no=head.get("block_height"),
            block_index=int(head.get("index", 0)),
        )
