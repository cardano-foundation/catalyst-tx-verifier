"""CIP-0170 (§5.3): authority followed on chain, the credential, the digest, and what stays provisional."""

import json
from datetime import timedelta

import cbor2
import pytest
from keri.core.coring import Diger
from keri.vc import proving

from catalyst_tx_verifier import cip170, leaderboard
from catalyst_tx_verifier.eligibility import Engine
from catalyst_tx_verifier.models.base import ConfigError
from catalyst_tx_verifier.models.chain import Tx
from catalyst_tx_verifier.models.enums import AttestationReason as Why
from catalyst_tx_verifier.models.results import LeaderboardEntry
from catalyst_tx_verifier.pipeline import count_project
from catalyst_tx_verifier.sources.base import (
    ChainSource,
    SourceError,
    extract,
    metadatum_value,
    read_facts,
    write_facts,
)
from catalyst_tx_verifier.sources.yaci import YaciSource
from catalyst_tx_verifier.sources.dbsync import DbSyncSource

from helpers import DELIVERY, PARAMS, day, entry, epoch_time, h, out, project, tx

# CIP-0170 "Digest computation" test vector: the metadatum at label 1447 as on chain, and the same
# value with its keys re-ordered, as a jsonb-backed API returns it
VECTOR = bytes.fromhex(
    "a36e63726564656e7469616c547970656a6d656d626572736869706d736368656d6156657273696f6e01"
    "68697373756564417474323032362d30382d32305430383a30303a30305a"
)
REORDERED = bytes.fromhex(
    "a368697373756564417474323032362d30382d32305430383a30303a30305a6d736368656d6156657273"
    "696f6e016e63726564656e7469616c547970656a6d656d62657273686970"
)
VECTOR_D = "EOpMIJmAaiP4cZgmDkg8rVtl8YU4dDYf_gxrK2sNdfOR"
PAYLOAD = {"credentialType": "membership", "schemaVersion": 1, "issuedAt": "2026-08-20T08:00:00Z"}  # VECTOR


def said(name: str) -> str:
    return Diger(ser=name.encode()).qb64


ISSUER, SCHEMA, ALICE, BOB = (said(n) for n in ("issuer", "schema", "alice", "bob"))
TAG = entry("message_tag", "demo")
ENTRY = entry("attestation_issuer", ISSUER, "cip170", credential_schema=SCHEMA, attested_label=1447)
STRICT = type(PARAMS)(
    **{**PARAMS.raw, "identity": {**PARAMS.raw["identity"], "enforce_attestation_verification": True}}
)
BEFORE = DELIVERY - timedelta(days=30)  # before Milestone 1 delivery and before the declaration date


def credential(signer, issuer=ISSUER, schema=SCHEMA, labels=None) -> list[bytes]:
    """A credential chain as AUTH_BEGIN carries it: the stream in chunks of at most 64 bytes."""
    data = {"dt": "2026-11-01T00:00:00.000000+00:00", **({"labels": labels} if labels is not None else {})}
    stream = proving.credential(
        schema=schema, issuer=issuer, recipient=signer, data=data, status=said("registry")
    ).raw
    stream += b"-IABEKtQ1lymrnrh3qv5S18PBzQ7ukHGFJ7EXkH7B22XEMIL0AAAAAAAAAAAAAAAAAAAAAAA"  # an attachment
    return [stream[i : i + 64] for i in range(0, len(stream), 64)]


def auth(name, signer=ALICE, when=BEFORE, t="AUTH_BEGIN", schema=SCHEMA, c=None, **kw):
    rec = {
        "t": t,
        "i": signer,
        "s": schema,
        "c": credential(signer) if c is None else c,
        "v": {"v": "1.0", "k": "KERI10", "a": "ACDC10"},
    }
    return tx(name, when, inputs=[out("carol")], metadata={"170": rec}, **kw)


def attest(name, signer=ALICE, when=None, payer="alice", d=VECTOR_D, payload=PAYLOAD, tag=False, **kw):
    metadata = {"170": {"t": "ATTEST", "i": signer, "d": d, "s": "1a", "v": {"v": "1.0"}}}
    if payload is not None:
        metadata["1447"] = payload
    if tag:
        metadata["674"] = {"msg": ["catalyst-pilot-2026:demo"]}
    return tx(name, when or day(1), inputs=[out(payer)], metadata=metadata, **kw)


def run(txs, footprint=(ENTRY,), params=PARAMS, verdicts=None, reencoded=False):
    return Engine(
        project(cats={"cip170": 300}, footprint=[*footprint, TAG]), params, None, verdicts, reencoded
    ).run(txs)


def outcome(txs, **kw) -> dict:
    """{tx name: "counts" or its rejection reason} for the named transactions that are judged."""
    res = run(txs, **kw)
    names = {t.hash: bytes.fromhex(t.hash[:4]).decode() for t in txs}
    out_ = {names[c.tx]: "counts" for c in res.credits}
    out_.update({names[r.tx]: r.reason for r in res.rejections if r.reason})
    return out_


def test_the_cip_digest_vector():
    assert cip170._digest(VECTOR_D, VECTOR) is None
    assert cip170._digest(VECTOR_D, REORDERED) == Why.DIGEST_MISMATCH  # what a JSON round trip would give
    assert cip170._digest("EIswjSN1u14y36RGf6TKm-z65R0rMMLjQHnjXofImTmZ", REORDERED) is None
    assert cip170._digest("not-a-digest", VECTOR) == Why.UNSUPPORTED_DIGEST
    assert cip170._digest(ALICE.replace("E", "D", 1), VECTOR) == Why.UNSUPPORTED_DIGEST  # a key, not a digest
    assert metadatum_value(bytes.fromhex("a11905a7") + VECTOR) == VECTOR  # db-sync's {1447: value}
    with pytest.raises(SourceError):
        metadatum_value(VECTOR)  # db-sync always wraps
    assert (
        cip170._digest(VECTOR_D + "trailing", VECTOR) == Why.UNSUPPORTED_DIGEST
    )  # the whole string, or nothing
    assert attest("a1").metadata_cbor["1447"] == VECTOR.hex()


def test_an_attestation_counts_after_auth_begin_with_the_declared_issuer_schema_and_digest():
    res = run([auth("b1"), attest("a1")])  # the AUTH_BEGIN is older than Milestone 1 and the declaration
    assert [(c.tx, c.wallet) for c in res.credits] == [(h("a1", 64), "s:" + h("alice"))]
    assert (
        res.rejections == []
    )  # an AUTH_BEGIN never counts, whoever paid for it; before delivery nothing is judged
    signer = res.signers[ALICE]
    assert (
        signer["auth_begin"] == [h("b1", 64)]
        and signer["attestations"] == [h("a1", 64)]
        and signer["credentials"]
    )


def test_each_rejection_has_its_own_reason():
    other = said("other-schema")
    cases = {
        "aa": ([], Why.NO_AUTH_BEGIN),
        "ab": ([auth("b1", when=day(2))], Why.NO_AUTH_BEGIN),  # later AUTH_BEGIN: nothing is retroactive
        "ac": ([auth("b1"), auth("e1", t="AUTH_END", when=day(0))], Why.REVOKED),
        "ad": ([auth("b1", schema=other, c=credential(ALICE, schema=other))], Why.WRONG_SCHEMA),
        "ae": (
            [auth("b1", c=credential(ALICE, schema=other))],
            Why.WRONG_SCHEMA,
        ),  # `s` differs from the credential
        "af": ([auth("b1", c=credential(ALICE, issuer=said("mallory")))], Why.WRONG_ISSUER),  # copied schema
        "ag": ([auth("b1", c=[b"not a credential"])], Why.UNREADABLE_CREDENTIAL),
        "ah": ([auth("b1", c=credential(BOB))], Why.UNREADABLE_CREDENTIAL),  # issued to someone else
        "ai": (
            [auth("b1", c=[c.decode() for c in credential(ALICE)])],
            Why.CREDENTIAL_NOT_BYTES,
        ),  # text chunks
        "aj": ([auth("b1", c=credential(ALICE, labels=[99]))], Why.LABEL_NOT_GRANTED),
    }
    for name, (before, why) in cases.items():
        assert outcome([*before, attest(name, tag=True)]) == {name: why}, name
    granted = [auth("b1", c=credential(ALICE, labels=[1447]))]
    assert outcome([*granted, attest("ak", d=said("something else"), tag=True)]) == {
        "ak": Why.DIGEST_MISMATCH
    }
    # facts from a source that re-encodes metadata (Yaci): a failed digest proves nothing, a match still counts
    wrong = attest("ao", d=said("something else"), tag=True)
    assert outcome([*granted, wrong], reencoded=True) == {"ao": Why.DIGEST_UNVERIFIABLE}
    assert outcome([*granted, attest("ap", tag=True)], reencoded=True) == {"ap": "counts"}
    assert outcome([*granted, attest("al", payload=None, tag=True)]) == {"al": Why.NO_ATTESTED_LABEL}
    assert outcome([*granted, attest("am", d="nonsense", tag=True)]) == {"am": Why.UNSUPPORTED_DIGEST}
    assert outcome([*granted, attest("an")]) == {"an": "counts"}
    tampered = [c.replace(b"1447", b"2447") for c in credential(ALICE, labels=[1447])]
    assert outcome([auth("b1", c=tampered), attest("ao", tag=True)]) == {
        "ao": Why.UNREADABLE_CREDENTIAL
    }  # SAID no longer holds


def test_authority_ends_with_auth_end_and_a_new_auth_begin_restores_it():
    txs = [
        auth("b1"),
        attest("a1", when=day(1)),
        auth("e1", t="AUTH_END", when=day(2)),
        attest("a2", when=day(3)),
        auth("b2", when=day(4)),
        attest("a3", when=day(5)),
        auth("e2", t="AUTH_END", schema=said("other-schema"), when=day(6)),
        attest("a4", when=day(7)),
    ]
    assert outcome(txs) == {"a1": "counts", "a2": Why.REVOKED, "a3": "counts", "a4": "counts"}
    assert run(txs).signers[ALICE]["auth_end"] == [h("e1", 64), h("e2", 64)]


def test_chain_position_inside_a_block_decides():
    same = dict(when=day(1))
    txs = [
        attest("a1", block_index=2, **same),
        auth("b1", block_index=3, **same),
        attest("a2", block_index=5, **same),
    ]
    assert outcome(txs) == {"a1": Why.NO_AUTH_BEGIN, "a2": "counts"}
    earlier_block = [
        t.model_copy(update={"block_no": n}) for t, n in zip(txs, (8, 7, 9))
    ]  # same second, block first
    assert outcome(earlier_block) == {"a1": "counts", "a2": "counts"}


def test_records_in_transactions_that_failed_on_chain_do_nothing():
    assert outcome([auth("b1", valid=False), attest("a1", tag=True)]) == {"a1": Why.NO_AUTH_BEGIN}
    assert outcome([auth("b1"), auth("e1", t="AUTH_END", when=day(0), valid=False), attest("a1")]) == {
        "a1": "counts"
    }


def test_other_projects_records_are_not_reported_unless_tagged():
    stranger = attest("a1", signer=BOB, payer="bob")
    assert run([auth("b1"), stranger]).rejections == []
    assert outcome([auth("b1"), attest("a2", signer=BOB, payer="bob", tag=True)]) == {"a2": Why.NO_AUTH_BEGIN}


def whole(name, signers, version="1.1", payer="alice"):
    rec = {"t": "ATTEST_TX", "i": signers, **({"v": {"v": version}} if version else {})}
    return tx(
        name, day(1), inputs=[out(payer)], metadata={"170": rec, "674": {"msg": ["catalyst-pilot-2026:demo"]}}
    )


def test_attest_tx_needs_the_label_170_grant_and_no_digest():
    granted = auth("b1", c=credential(ALICE, labels=[1447, 170]))
    assert outcome([granted, whole("a1", ALICE)]) == {"a1": "counts"}
    assert outcome([granted, whole("a2", [BOB, ALICE])]) == {"a2": "counts"}  # each signer is judged alone
    assert outcome([granted, whole("a3", ALICE, version=None)]) == {
        "a3": Why.MALFORMED_RECORD
    }  # 1.1 type needs `v`
    assert outcome([granted, whole("a4", [ALICE, ALICE])]) == {"a4": Why.MALFORMED_RECORD}
    assert outcome([auth("b1", c=credential(ALICE, labels=[1447])), whole("a5", ALICE)]) == {
        "a5": Why.NO_TX_AUTHORITY
    }
    assert outcome([auth("b1"), whole("a6", ALICE)]) == {
        "a6": Why.NO_TX_AUTHORITY
    }  # a schema without labels grants none


def test_a_directly_declared_signer_also_needs_auth_begin():
    direct = [entry("attestation_identifier", ALICE, "cip170")]
    plain = dict(
        payload=None, d=said("off-chain data"), tag=True
    )  # no declared label: nothing on chain to digest
    assert outcome([attest("a1", **plain)], footprint=direct) == {"a1": Why.NO_AUTH_BEGIN}
    any_issuer = auth("b1", c=credential(ALICE, issuer=said("anyone")))
    assert outcome([any_issuer, attest("a2", **plain)], footprint=direct) == {"a2": "counts"}
    assert outcome(
        [any_issuer, auth("e1", t="AUTH_END", when=day(0)), attest("a3", **plain)], footprint=direct
    ) == {"a3": Why.REVOKED}
    res = run(
        [any_issuer, auth("b2", signer=BOB), attest("a4", signer=BOB, payer="bob", tag=True)],
        footprint=direct,
    )
    assert res.credits == [] and [r.reason for r in res.rejections] == [
        None
    ]  # another signer: not its attestation
    labelled = [entry("attestation_identifier", ALICE, "cip170", attested_label=1447)]
    assert outcome([any_issuer, attest("a5", d=said("x"), tag=True)], footprint=labelled) == {
        "a5": Why.DIGEST_MISMATCH
    }


def test_enforced_verdicts_cover_the_credential_and_the_attestation_of_any_signer():
    b1, e1, a1 = auth("b1"), auth("e1", t="AUTH_END", when=day(0)), attest("a1")
    ok = {b1.hash: {ALICE: True}, a1.hash: {ALICE: True}}  # ALICE was never declared one by one

    def strict(txs, verdicts):
        return outcome(txs, params=STRICT, verdicts=verdicts)

    assert strict([b1, a1], ok) == {"a1": "counts"}
    assert strict([b1, a1], {a1.hash: {ALICE: True}}) == {
        "a1": Why.NOT_VERIFIED
    }  # the credential's signature
    assert strict([b1, a1], {b1.hash: {ALICE: True}, a1.hash: {ALICE: False}}) == {"a1": Why.NOT_VERIFIED}
    assert strict([b1, e1, a1], ok) == {"a1": Why.REVOKED}
    assert strict([b1, e1, a1], {**ok, e1.hash: {ALICE: False}}) == {"a1": "counts"}  # a forged AUTH_END
    assert outcome([b1, a1], verdicts={a1.hash: {ALICE: False}}) == {
        "a1": "counts"
    }  # not enforced: verdicts unread


def test_json_only_facts_are_refused_for_identity(tmp_path):
    old = Tx(hash=h("a1", 64), time=day(1), fee=1, inputs=(out("alice"),), metadata={"170": {"t": "ATTEST"}})
    with pytest.raises(ConfigError, match="extract again"):
        run([old])
    write_facts(
        tmp_path / "f.json", "test", {"time": "2027-02-10T12:00:00Z"}, {"demo": [auth("b1"), attest("a1")]}
    )
    doc = json.loads((tmp_path / "f.json").read_text())
    assert doc["format"] == 2 and doc["projects"]["demo"][1]["metadata_cbor"]["1447"] == VECTOR.hex()
    doc["format"] = 1  # an older file still reads
    (tmp_path / "f.json").write_text(json.dumps(doc))
    assert len(read_facts(tmp_path / "f.json")[0]["demo"]) == 2


def test_result_marks_identity_provisional_and_keeps_signers_internal():
    p = project(cats={"cip170": 300}, footprint=[ENTRY, TAG])
    txs = [
        auth("b1"),
        attest("a1", when=epoch_time(682)),
        attest("a2", signer=BOB, when=epoch_time(682), tag=True),
    ]
    r = count_project(p, txs, PARAMS, epoch_time(684))
    doc = r.document()
    assert doc["integrations"]["cip170"]["provisional"] is True
    assert doc["identity"]["rejected"] == {"no-auth-begin": 1}
    assert [(s["aid"], s["auth_begin"], s["attestations"]) for s in doc["identity"]["signers"]] == [
        (ALICE, [h("b1", 64)], [h("a1", 64)])
    ]
    entry_ = LeaderboardEntry.model_validate({**doc, "provisional": False, "rank": 1}).document(public=True)
    public = json.dumps(entry_)
    assert (
        entry_["integrations"]["cip170"]["provisional"] is True and entry_["provisional"] is False
    )  # two flags
    assert "identity" not in public and ALICE not in public and h("b1", 64) not in public
    # the export's own checks: the sums hold with the new field, and no identifier trips the wallet guard
    assert leaderboard.problems(entry_) == [] and not leaderboard.WALLET_ID.search(public)
    assert not leaderboard.WALLET_ID.search(
        json.dumps(doc["identity"])
    )  # AIDs and tx hashes are not wallet ids
    verified = count_project(p, txs, STRICT, epoch_time(684), verdicts={}).document()
    assert verified["integrations"]["cip170"]["provisional"] is False
    other = count_project(project(), [], PARAMS, epoch_time(684)).document()  # no cip170: nothing added
    assert "identity" not in other and "provisional" not in other["integrations"]["cip113"]


class LookBack(ChainSource):
    name = "fake"

    def __init__(self):
        self.asked = []

    def discover(self, sel, start, end):
        return set()

    def discover_authority(self, sel, start, end):
        self.asked.append((sel.authority_schemas, sel.authority_signers, start, end))
        return set()

    def fetch(self, hashes, sel):
        return []


def test_extract_looks_back_for_authority_records_before_delivery():
    source = LookBack()
    direct = entry("attestation_identifier", ALICE, "cip170")
    extract(source, project(cats={"cip170": 300}, footprint=[ENTRY, direct]), PARAMS)
    assert source.asked == [({SCHEMA}, {ALICE}, PARAMS.identity.authority_from, DELIVERY)]
    assert f"{PARAMS.identity.authority_from:%Y-%m-%d}" == "2026-10-01"
    extract(source, project(), PARAMS)  # no identity entry: no look-back
    assert len(source.asked) == 1


class Recording(DbSyncSource):
    def __init__(self, rows=()):  # no connection: _q records instead
        self.chunk_txs, self.chunk_ids, self.sql, self.rows = 25_000, 500, [], list(rows)

    def _tx_range(self, start, end):
        return 1, 60_000

    def _q(self, sql, args):
        self.sql.append((sql, args))
        return self.rows if "tx_metadata" in sql and "bytes" in sql else []


def test_dbsync_look_back_is_one_bounded_statement_per_chunk_and_metadata_keeps_its_bytes():
    src = Recording()
    sel = type("S", (), {"labels": {"170"}, "authority_schemas": {SCHEMA}, "authority_signers": set()})
    src.discover_authority(sel, BEFORE, DELIVERY)
    assert [(a["a"], a["b"]) for _, a in src.sql] == [(1, 25_000), (25_001, 50_000), (50_001, 60_000)]
    assert all("AUTH_BEGIN" in sql and a["schemas"] == [SCHEMA] and a["label"] == 170 for sql, a in src.sql)
    src = Recording([(7, 1447, PAYLOAD, bytes.fromhex("a11905a7") + VECTOR)])
    assert src._extras({"i": [7]})[4] == {7: {"1447": VECTOR.hex()}}


def test_a_mistyped_identifier_is_refused_in_the_declaration():
    for bad in (
        dict(value="EKtQ1lymrnrh3qv5S18PBzQ7ukHGFJ7EXkH7B22XEMI"),
        dict(credential_schema="not-a-said"),
        dict(value=ISSUER + "x"),
        dict(credential_schema=SCHEMA + SCHEMA),
        dict(attested_label=170),
        dict(credential_schema=None),
    ):
        with pytest.raises(ValueError):
            entry(
                "attestation_issuer",
                **{
                    "value": ISSUER,
                    "integration": "cip170",
                    "credential_schema": SCHEMA,
                    "attested_label": 1447,
                    **bad,
                },
            )
    with pytest.raises(ValueError, match="don't apply"):
        entry("script_hash", "ab" * 28, "cip113", attested_label=1447)


def test_an_auth_end_ends_only_the_authority_of_its_own_schema():
    direct = [
        entry("attestation_identifier", ALICE, "cip170")
    ]  # no declared schema: either credential gives authority
    other = said("other-schema")
    plain = dict(payload=None, d=said("off-chain data"), tag=True)
    first, second = (
        auth("b1"),
        auth("b2", schema=other, c=credential(ALICE, schema=other), when=BEFORE + timedelta(1)),
    )

    def after(*ends):
        txs = [
            first,
            second,
            *(auth(f"e{i}", t="AUTH_END", schema=s, when=day(0, i)) for i, s in enumerate(ends)),
        ]
        return outcome([*txs, attest("a1", **plain)], footprint=direct)

    assert after(other) == {"a1": "counts"}  # the newer grant is revoked, the older one stands
    assert after(SCHEMA) == {"a1": "counts"}
    assert after(SCHEMA, other) == {"a1": Why.REVOKED}
    assert after(said("a third schema")) == {"a1": "counts"}


def test_a_signer_of_another_project_that_shares_the_schema_is_not_listed():
    theirs = auth(
        "b2", signer=BOB, c=credential(BOB, issuer=said("their issuer"))
    )  # same schema, their issuer
    txs = [auth("b1"), theirs, attest("a1"), attest("a2", signer=BOB, payer="bob")]
    res = run(txs)
    assert (
        list(res.signers) == [ALICE] and res.rejections == []
    )  # their untagged record is not ours to report
    assert outcome([auth("b1"), theirs, attest("a3", signer=BOB, payer="bob", tag=True)]) == {
        "a3": Why.WRONG_ISSUER
    }


def test_a_record_without_credential_or_with_a_bad_sequence_number_or_shape():
    no_c = tx(
        "b1", BEFORE, inputs=[out("carol")], metadata={"170": {"t": "AUTH_BEGIN", "i": ALICE, "s": SCHEMA}}
    )
    assert outcome([no_c, attest("a1", tag=True)]) == {"a1": Why.UNREADABLE_CREDENTIAL}
    bad_s = tx(
        "a2",
        day(1),
        inputs=[out("alice")],
        metadata={
            "170": {"t": "ATTEST", "i": ALICE, "d": VECTOR_D, "s": "not hex"},
            "1447": PAYLOAD,
            "674": {"msg": ["catalyst-pilot-2026:demo"]},
        },
    )
    assert outcome([auth("b1"), bad_s]) == {"a2": Why.MALFORMED_RECORD}
    for name, shape in (("a3", "text, not a record"), ("a4", {"i": ALICE}), ("a5", {170: {"t": "ATTEST"}})):
        odd = tx(
            name,
            day(1),
            inputs=[out("alice")],
            metadata={"170": shape, "674": {"msg": ["catalyst-pilot-2026:demo"]}},
        )
        assert outcome([auth("b1"), odd]) == {name: Why.MALFORMED_RECORD}  # said, never dropped silently
    later = tx(
        "a6",
        day(1),
        inputs=[out("alice")],
        metadata={"170": {"t": "SOME_LATER_TYPE"}, "674": {"msg": ["catalyst-pilot-2026:demo"]}},
    )
    assert [r.reason for r in run([later]).rejections] == [
        None
    ]  # a type this version doesn't know is ignored


class TwoShapes(YaciSource):
    def __init__(self, wrapped, fields="blockfrost"):  # no server
        self.wrapped, self.fields = wrapped, fields

    def _get(self, path, **query):
        if path.endswith("/metadata"):
            return [{"label": "1447", "json_metadata": PAYLOAD}]
        value = ((bytes.fromhex("a11905a7") if self.wrapped else b"") + VECTOR).hex()
        row = {
            "blockfrost": {"cbor_metadata": "\\x" + value, "metadata": value},
            "yaci-0.1.30": {"cbor_metadata": value},  # the older field only, without the \x prefix
            "older-blockfrost": {"cbor_metadata": "\\x" + value},
        }[self.fields]
        return [{"label": "1447", **row}]


def test_yaci_metadata_bytes_are_the_value_in_either_shape():
    for wrapped in (False, True):  # the value alone, or Blockfrost's {label: value}
        for fields in ("blockfrost", "yaci-0.1.30", "older-blockfrost"):
            assert TwoShapes(wrapped, fields)._metadata("00")[1] == {"1447": VECTOR.hex()}, fields


def test_a_record_is_read_from_its_raw_bytes_only():
    t = tx("rec", day(1), inputs=[out("alice")], metadata={"170": {"t": "ATTEST"}})
    assert cip170.record(t, "170") == {"t": "ATTEST"}
    with pytest.raises(ConfigError, match="extract again"):  # a format 1 facts file: JSON only
        cip170.record(t.model_copy(update={"metadata_cbor": {}}), "170")
    for broken in ("ff", "zz", cbor2.dumps([1]).hex()):  # not CBOR, not hex, not a map
        assert cip170.record(t.model_copy(update={"metadata_cbor": {"170": broken}}), "170") is None
    assert cip170.record(tx("plain", day(1)), "170") is None
