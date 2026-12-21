"""Chain backends and the facts file.

A backend answers five discovery questions and one fetch. `extract()` turns a project's
declaration into the transactions the rules need and nothing else. The result is written as a
facts file; counting reads only that file, so a count is reproducible without chain access.

Discovery covers the project's own identifiers only. Filters and feeds (a verified stablecoin
policy, a shared standard contract, an oracle's verification script) are shared by the whole
network and are checked inside each fetched transaction, never scanned for.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
from datetime import date, datetime, timedelta
from pathlib import Path

import cbor2

from ..models.base import parse_time
from ..models.chain import Selectors, Tx
from ..models.enums import ChargeMethod, IdentifierKind, Role
from ..models.params import Params
from ..models.project import Project
from ..schedule import build_schedule

FORMAT = 2  # 2: raw metadata bytes and block numbers; a format 1 file still reads, without them

log = logging.getLogger(__name__)


class SourceError(Exception):
    pass


def _identifier(e, params: Params) -> tuple[str, str]:
    """The selector field an identifier entry adds to, and the value."""
    return {
        IdentifierKind.SCRIPT_HASH: ("scripts", e.value),
        IdentifierKind.MINT_POLICY: ("policies", e.value),
        IdentifierKind.ASSET_POLICY: ("policies", e.value),
        IdentifierKind.ADDRESS: ("addresses", e.value),
        IdentifierKind.ATTESTATION: ("labels", params.identity.metadata_label),
        IdentifierKind.ATTESTATION_ISSUER: ("labels", params.identity.metadata_label),
        IdentifierKind.MESSAGE_TAG: ("tags", params.message_tag.prefix + e.value),
    }[e.kind]


def selectors(project: Project, params: Params) -> Selectors:
    s = Selectors(wallets=set(project.own), tag_label=params.message_tag.label, mainnet=params.mainnet)
    for e in project.footprint:
        if e.role == Role.IDENTIFIER:
            field, value = _identifier(e, params)
            getattr(s, field).add(value)
            if e.kind == IdentifierKind.ATTESTATION:
                s.authority_signers.add(e.value)
            elif e.kind == IdentifierKind.ATTESTATION_ISSUER:
                assert e.credential_schema is not None  # the entry's validator requires it
                s.authority_schemas.add(e.credential_schema)
        elif e.role == Role.STORED_PRICE:
            script = (
                e.value
                if e.kind == IdentifierKind.SCRIPT_HASH
                else e.pay
                if e.kind == IdentifierKind.ADDRESS
                else None
            )
            if script:
                s.context_scripts.add(script)
    if project.profile:
        s.scripts |= project.profile.request_scripts | project.profile.chain_scripts
        s.context_scripts |= project.profile.request_scripts | project.profile.chain_scripts
        if project.profile.charge.method == ChargeMethod.DATUM_FIELD:
            s.datum_scripts |= project.profile.request_scripts
    return s


class ChainSource:
    """Interface. Every method reads public chain data only."""

    name = "abstract"

    def tip(self) -> dict:  # {"time": iso, "block_no": int, "hash": hex}
        raise NotImplementedError

    def block(self, block_no: int) -> dict:
        """A block in tip()'s shape: `extract --until` ends there instead of at the tip."""
        raise NotImplementedError

    def discover(self, sel: Selectors, start: datetime, end: datetime) -> set:
        """Hashes of transactions in [start, end) touching the selectors."""
        raise NotImplementedError

    def discover_authority(self, sel: Selectors, start: datetime, end: datetime) -> set:
        """Hashes of the CIP-0170 AUTH_BEGIN / AUTH_END transactions in [start, end) that name a
        declared schema or signer. Nothing to add where `discover` lists a label's whole history."""
        return set()

    def fetch(self, hashes: list, sel: Selectors) -> list:
        """Full facts (Tx) for the given hashes."""
        raise NotImplementedError

    def network_fees(self, first: date, last: date) -> dict:
        """§11.1.8: network-wide fees per UTC day, first to last inclusive. -> {"YYYY-MM-DD": lovelace}"""
        raise NotImplementedError


def extract(source: ChainSource, project: Project, params: Params, until: datetime | None = None) -> list:
    """Transactions of one project from Milestone 1 delivery to the end of the retention period."""
    if project.delivery is None:
        return []
    sch = build_schedule(project.delivery, params)
    # the tip block itself is included: counting reads everything up to and including the tip
    end = min(sch.retention_end, until + timedelta(seconds=1)) if until else sch.retention_end
    sel = selectors(project, params)
    log.info(
        f"{project.slug}: discovering {sch.delivery:%Y-%m-%d} → {end:%Y-%m-%d} via {source.name}",
        extra={
            "event": "discover_start",
            "slug": project.slug,
            "source": source.name,
            "period_start": sch.delivery.isoformat(),
            "period_end": end.isoformat(),
        },
    )
    found = source.discover(sel, sch.delivery, end)
    since = params.identity.authority_from
    if (sel.authority_schemas or sel.authority_signers) and since < sch.delivery:
        # CIP-0170 authority may be established before Milestone 1 delivery
        found |= source.discover_authority(sel, since, sch.delivery)
    log.info(
        f"{project.slug}: discovered {len(found)} transaction(s); fetching",
        extra={"event": "discover_done", "slug": project.slug, "tx_count": len(found)},
    )
    # nothing at or past the end: Yaci lists a script's or label's whole history, and the authority
    # look-back runs to delivery, which an `extract --until` block may come before
    txs = {t.hash: t for t in source.fetch(sorted(found), sel) if t.time < end}
    # context: the transactions that created the requests / stored prices these ones read
    for round_i in range(2):
        missing = {
            o.tx
            for t in txs.values()
            for o in t.inputs + t.reference_inputs
            if o.pay in sel.context_scripts and o.tx not in txs
        }
        if not missing:
            break
        log.info(
            f"{project.slug}: fetching {len(missing)} context transaction(s) (round {round_i + 1})",
            extra={
                "event": "context_fetch",
                "slug": project.slug,
                "tx_count": len(missing),
                "round": round_i + 1,
            },
        )
        txs.update({t.hash: t for t in source.fetch(sorted(missing), sel)})
    return sorted(txs.values(), key=lambda t: t.order)


def metadatum_value(entry: bytes, label: int | None = None) -> bytes:
    """The CBOR of the metadatum value, from the one-entry map {label: value} that db-sync and
    Blockfrost store per label. With `label`, for a backend whose shape is not confirmed: bytes
    that are not that map for this label are the value itself."""
    stream, key = io.BytesIO(entry), None
    if stream.read(1) == b"\xa1":
        try:
            key = cbor2.CBORDecoder(stream).decode()
        except cbor2.CBORDecodeError:
            pass
    if label is None:
        if not isinstance(key, int):
            raise SourceError("metadata bytes are not a one-entry map {label: value}")
        return entry[stream.tell() :]
    # a value that is itself {label: ...} is taken for the wrapper
    return entry[stream.tell() :] if key == label else entry


# --- facts file -----------------------------------------------------------------


def write_facts(
    path: Path,
    source_name: str,
    tip: dict,
    projects: dict,
    network: str = "mainnet",
    network_fees: dict | None = None,
) -> None:
    doc = {
        "format": FORMAT,
        "network": network,
        "source": source_name,
        "tip": tip,
        "projects": {slug: [t.to_json() for t in txs] for slug, txs in sorted(projects.items())},
    }
    if network_fees is not None:
        doc["network_fees_by_day"] = dict(sorted(network_fees.items()))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, sort_keys=True, indent=1) + "\n", encoding="utf-8")


# Sources whose metadata bytes are not the transaction's own: a digest that fails over them proves nothing
REENCODED_METADATA = frozenset({"yaci-store"})


def read_facts(path: Path) -> tuple[dict, datetime, dict, str, dict, str]:
    """-> ({slug: [Tx]}, tip time, tip, sha256 of the file, network fees per day (may be empty), source)"""
    blob = Path(path).read_bytes()
    doc = json.loads(blob)
    if doc.get("format") not in (1, FORMAT):
        raise SourceError(f"{path}: unsupported facts format {doc.get('format')}")
    projects = {slug: [Tx.model_validate(t) for t in txs] for slug, txs in doc["projects"].items()}
    fees = {d: int(v) for d, v in (doc.get("network_fees_by_day") or {}).items()}
    return (
        projects,
        parse_time(doc["tip"]["time"]),
        doc["tip"],
        hashlib.sha256(blob).hexdigest(),
        fees,
        doc.get("source", ""),
    )
