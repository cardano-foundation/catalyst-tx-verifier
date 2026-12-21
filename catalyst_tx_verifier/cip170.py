"""CIP-0170 attestations (§5.3 "valid signed attestations carrying your declared identifier").

What the chain shows, and what this module checks, for an ATTEST or ATTEST_TX record:

1. authority: an AUTH_BEGIN for the same signer comes earlier in chain order, with no AUTH_END for
   the same signer and schema in between. A later AUTH_BEGIN restores authority;
2. credential: the leaf credential in the AUTH_BEGIN's `c` names that signer as issuee, the schema
   in `s` and, for an `attestation_issuer` entry, the declared schema and issuer;
3. digest (ATTEST): `d` is the digest of the raw CBOR of the metadatum at the declared label.
   ATTEST_TX carries no digest: the leaf credential must grant label 170 instead.

None of this is signature verification: anyone can write a credential that names an issuer. Whether
the issuer signed it, and whether the signer anchored the attestation, can only be established
against KERI key event logs, which are not chain data. That is the optional second step:

    enforce = False (default)  the on-chain checks decide, and the result is provisional
    enforce = True             the attestation and its AUTH_BEGIN also need a positive verdict for
                               (tx, signer) in the verdicts file an external KERI verifier produced;
                               an AUTH_END with a negative verdict is ignored

AUTH_BEGIN / AUTH_END establish or remove authority and CLAIM_TX claims an earlier transaction;
none of them is an attestation of the transaction that carries it, so none counts.

CESR primitives, digests and ACDC credentials are read with keripy, the KERI reference
implementation.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import cbor2
from keri.core.coring import Diger
from keri.core.serdering import SerderACDC

from .models.base import ConfigError
from .models.chain import Tx
from .models.enums import AttestationReason as Why
from .models.enums import IdentifierKind
from .models.project import Entry

ATTESTATION_TYPES = ("ATTEST", "ATTEST_TX")
TX_LABEL = 170  # the label a credential must grant for ATTEST_TX
_ACDC = re.compile(rb'\{"v":"ACDC')
_HEX = re.compile(r"[0-9a-fA-F]+")


@dataclass(frozen=True)
class Authority:
    """An AUTH_BEGIN or AUTH_END record of one signer."""

    tx: str
    order: tuple
    begin: bool
    schema: str  # `s` of the record
    flaw: Why | None = None  # AUTH_BEGIN: why its credential gives no authority to anyone
    credential: str | None = None  # the leaf credential: its SAID, issuer and granted labels
    issuer: str | None = None
    labels: tuple | None = None  # None: the schema lists no labels


def load_verdicts(path: Path | None) -> dict:
    """{tx_hash: {signer AID: true|false}} from an external KERI verifier. The transaction is an
    ATTEST / ATTEST_TX (the attestation's signature), an AUTH_BEGIN (the credential's) or an AUTH_END."""
    if path is None:
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {h.lower(): dict(v) for h, v in data.items()}


def record(tx: Tx, label: str) -> dict | None:
    """The transaction's CIP-0170 record, decoded from the on-chain bytes: only they tell a byte
    string from a text string."""
    raw = tx.metadata_cbor.get(label)
    if raw is None:
        if label in tx.metadata:
            raise ConfigError(
                f"transaction {tx.hash}: the facts hold no raw bytes for metadata label {label} "
                "(facts format 1, or a backend that returned none): extract again"
            )
        return None
    try:
        rec = cbor2.loads(bytes.fromhex(raw))
    except (cbor2.CBORDecodeError, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def _leaf(chunks, signer: str) -> SerderACDC | Why:
    """The first credential issued to the signer in a `c` stream (qb2 or qb64b, in chunks of bytes)."""
    chunks = chunks if isinstance(chunks, list) else [chunks]
    if chunks in ([], [None]):
        return Why.UNREADABLE_CREDENTIAL  # no `c` at all
    if not all(isinstance(c, bytes) for c in chunks):
        return Why.CREDENTIAL_NOT_BYTES
    stream = b"".join(chunks)
    # JSON credentials only: CBOR and MGPK ones are reported unreadable (needs a CESR stream parser)
    for found in _ACDC.finditer(stream):
        try:
            acdc = SerderACDC(raw=stream[found.start() :])  # checks the size and the SAID
        except Exception:  # untrusted bytes: whatever fails to parse is not a credential
            continue
        if acdc.issuee == signer:
            return acdc
    return Why.UNREADABLE_CREDENTIAL


def _authority(tx: Tx, rec: dict) -> Authority:
    begin = rec["t"] == "AUTH_BEGIN"
    base = dict(tx=tx.hash, order=tx.order, begin=begin, schema=rec["s"])
    if not begin:
        return Authority(**base)
    leaf = _leaf(rec.get("c"), rec["i"])
    if isinstance(leaf, Why):
        return Authority(**base, flaw=leaf)
    labels = leaf.attrib.get("labels")  # the CIP's reference schema: a list of label numbers
    return Authority(
        **base,
        flaw=None if leaf.schema == rec["s"] else Why.WRONG_SCHEMA,
        credential=leaf.said,
        issuer=leaf.issuer,
        labels=tuple(labels) if isinstance(labels, list) else None,
    )


def timeline(txs: list, label: str) -> dict[str, list[Authority]]:
    """Every signer's authority records, in chain order. Transactions that failed on chain did nothing."""
    out: dict = {}
    for tx in sorted(txs, key=lambda t: t.order):
        rec = record(tx, label) if tx.valid else None
        if (
            rec
            and rec.get("t") in ("AUTH_BEGIN", "AUTH_END")
            and isinstance(rec.get("i"), str)
            and isinstance(rec.get("s"), str)
        ):
            out.setdefault(rec["i"], []).append(_authority(tx, rec))
    return out


def _mismatch(a: Authority, entry: Entry) -> Why | None:
    if entry.credential_schema and a.schema != entry.credential_schema:
        return Why.WRONG_SCHEMA
    if entry.kind == IdentifierKind.ATTESTATION_ISSUER and a.issuer != entry.value:
        return Why.WRONG_ISSUER
    return None


def standing(
    events: list, signer: str, order: tuple, entry: Entry, enforce: bool, verdicts: dict
) -> tuple[Authority | None, Why | None]:
    """The AUTH_BEGIN that gives the signer authority at a chain position, or why none does."""

    def verdict(a: Authority):
        return verdicts.get(a.tx.lower(), {}).get(signer)

    grants: dict[str, Authority] = {}  # the standing AUTH_BEGIN per schema
    why = Why.NO_AUTH_BEGIN  # why there is none
    for a in events:
        if a.order >= order:
            break
        if not a.begin:  # an AUTH_END ends the authority of the same signer and schema, no other
            if a.schema in grants and not (enforce and verdict(a) is False):
                del grants[a.schema]
                why = Why.REVOKED
            continue
        flaw = a.flaw or _mismatch(a, entry)
        if flaw is None and enforce and verdict(a) is not True:
            flaw = Why.NOT_VERIFIED
        if flaw is None:
            grants[a.schema] = a
        elif flaw != Why.WRONG_SCHEMA or why == Why.NO_AUTH_BEGIN:
            # the latest AUTH_BEGIN that failed says why; one under another schema only if nothing else does
            why = flaw
    if grants:
        return max(grants.values(), key=lambda a: a.order), None
    return None, why


def _version(rec: dict) -> tuple:
    try:
        return tuple(int(part) for part in rec["v"]["v"].split("."))
    except (KeyError, TypeError, ValueError, AttributeError):
        return ()


def signers(rec: dict) -> list[str]:
    """The signers of a well-formed ATTEST / ATTEST_TX record, else []."""
    names = rec.get("i")
    if rec.get("t") == "ATTEST":  # data attestation: one signer, digest and KEL sequence number
        hex_number = isinstance(rec.get("s"), str) and _HEX.fullmatch(rec["s"])
        names = [names] if isinstance(rec.get("d"), str) and hex_number else []
    elif not isinstance(names, list):
        names = [names]
    if rec.get("t") == "ATTEST_TX" and (_version(rec) < (1, 1) or len(set(map(str, names))) < len(names)):
        return []
    return names if names and all(isinstance(n, str) and n for n in names) else []


def _digest(d: str, raw: bytes) -> Why | None:
    try:
        diger = Diger(qb64=d)
    except Exception:  # not a digest primitive keripy knows
        return Why.UNSUPPORTED_DIGEST
    if diger.qb64 != d:  # keripy reads the primitive and ignores what follows it
        return Why.UNSUPPORTED_DIGEST
    return None if diger.verify(ser=raw) else Why.DIGEST_MISMATCH


def _covers(tx: Tx, rec: dict, grant: Authority, entry: Entry, reencoded: bool = False) -> Why | None:
    """Does the granting credential cover what the record attests, and is the digest right?"""
    if rec["t"] == "ATTEST_TX":
        return None if TX_LABEL in (grant.labels or ()) else Why.NO_TX_AUTHORITY
    label = entry.attested_label
    if label is None:
        return None  # a declared signer whose attested data is not declared: nothing on chain to digest
    if grant.labels is not None and label not in grant.labels:
        return Why.LABEL_NOT_GRANTED
    raw = tx.metadata_cbor.get(str(label))
    if raw is None:
        return Why.NO_ATTESTED_LABEL
    flaw = _digest(rec["d"], bytes.fromhex(raw))
    return Why.DIGEST_UNVERIFIABLE if reencoded and flaw == Why.DIGEST_MISMATCH else flaw


def ours(signer: str, events: dict, entry: Entry) -> bool:
    """Is this signer the project's: the declared one, or one whose credential names the declared
    issuer? Sharing the schema is not enough: another project may use it too."""
    if entry.kind == IdentifierKind.ATTESTATION:
        return signer == entry.value
    return any(a.issuer == entry.value for a in events.get(signer, ()))


def _one(
    tx: Tx,
    rec: dict,
    signer: str,
    entry: Entry,
    events: dict,
    enforce: bool,
    verdicts: dict,
    reencoded: bool = False,
) -> Why | None:
    """One signer of a well-formed record: None when its attestation passes."""
    grant, flaw = standing(events.get(signer, ()), signer, tx.order, entry, enforce, verdicts)
    if grant is None:
        return flaw  # standing says why no AUTH_BEGIN gives authority
    flaw = _covers(tx, rec, grant, entry, reencoded)
    if flaw is None and enforce and verdicts.get(tx.hash.lower(), {}).get(signer) is not True:
        return Why.NOT_VERIFIED
    return flaw


def check(
    tx: Tx,
    entry: Entry,
    label: str,
    events: dict,
    enforce: bool,
    verdicts: dict,
    reencoded: bool = False,
) -> tuple[list[str], Why | None, bool]:
    """A transaction against one attestation entry -> (the signers whose attestation passes, why
    none does, whether the record is one of the project's). `reencoded`: the facts' metadata bytes
    are a re-encoding, so a failed digest is unverifiable rather than wrong."""
    rec = record(tx, label)
    if label in tx.metadata_cbor and not (rec and isinstance(rec.get("t"), str)):
        return [], Why.MALFORMED_RECORD, False  # bytes at the label that are no record: said, not dropped
    if rec is None or rec["t"] not in ATTESTATION_TYPES:
        return [], None, False  # an authority record, a claim, or a type of a later version
    names = signers(rec)
    if not names:
        claimed = rec.get("i")
        return [], Why.MALFORMED_RECORD, ours(claimed if isinstance(claimed, str) else "", events, entry)
    mine = [n for n in names if ours(n, events, entry)]
    if entry.kind == IdentifierKind.ATTESTATION:
        names = mine  # another signer's record is not this entry's attestation
    flaws = {n: _one(tx, rec, n, entry, events, enforce, verdicts, reencoded) for n in names}
    passed = [n for n, flaw in flaws.items() if flaw is None]
    if passed or not names:
        return passed, None, bool(mine)
    first = mine[0] if mine else names[0]  # the project's own signer explains the rejection, if there is one
    return [], flaws[first], bool(mine)
