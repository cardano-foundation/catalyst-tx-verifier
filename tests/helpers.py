"""Builders for synthetic facts."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import cbor2

from catalyst_tx_verifier.models.chain import Output, Tx
from catalyst_tx_verifier.models.project import Entry, Integration, Project
from catalyst_tx_verifier.registry import load_params

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "projects" / "example-project" / "project.yaml"
PARAMS = load_params(ROOT / "params" / "example.yaml")

DELIVERY = datetime(2027, 1, 15, tzinfo=timezone.utc)  # deadline day, epoch 680
DECLARED = datetime(2027, 1, 1, tzinfo=timezone.utc)


def h(tag: str, n: int = 56) -> str:
    """Deterministic fake hex id."""
    return (tag.encode().hex() * 40)[:n]


SCRIPT, POLICY, USDM, FEED, STORE, REQ = (h(x) for x in ("script", "policy", "usdm", "feed", "store", "req"))
TEAM, OPERATOR = "s:" + h("team"), "s:" + h("operator")
_seq = [0]


def out(wallet=None, script=None, lovelace=5_000_000, assets=None, tx=None, ix=0, datum=None):
    _seq[0] += 1
    return Output(
        tx=tx or h(f"src{_seq[0]}", 64),
        ix=ix,
        pay=script or h(f"pay-{wallet}"),
        pay_script=script is not None,
        stake=h(wallet) if wallet else None,
        lovelace=lovelace,
        assets=assets or {},
        datum=datum,
    )


def _json(value):
    """Metadata as db-sync shows it in JSON: byte strings as 0x-prefixed hex."""
    if isinstance(value, bytes):
        return "0x" + value.hex()
    if isinstance(value, list):
        return [_json(v) for v in value]
    return {k: _json(v) for k, v in value.items()} if isinstance(value, dict) else value


def tx(
    name,
    when,
    fee=200_000,
    inputs=(),
    outputs=(),
    refs=(),
    mint=None,
    scripts=(),
    metadata=None,
    valid=True,
    size=500,
    withdrawals=(),
    block_index=0,
):
    return Tx(
        hash=h(name, 64),
        time=when,
        fee=fee,
        valid=valid,
        size=size,
        inputs=tuple(inputs),
        reference_inputs=tuple(refs),
        outputs=tuple(outputs),
        mint=mint or {},
        scripts=frozenset(scripts),
        withdrawals=tuple(withdrawals),
        metadata=_json(metadata or {}),
        metadata_cbor={k: cbor2.dumps(v).hex() for k, v in (metadata or {}).items()},  # as written
        block_index=block_index,
    )


def entry(kind, value, integration=None, role="identifier", declared=DECLARED, **kw):
    return Entry(integration=integration, kind=kind, role=role, value=value, declared_at=declared, **kw)


def project(slug="demo", award=100_000, cats=None, footprint=(), delivery=DELIVERY, **kw):
    cats = cats or {"cip113": 600}
    integrations = {
        c: Integration(
            category=c,
            target_ada=t,
            floor_ada=PARAMS.floor_ada(c, award),
            wallet_minimum=PARAMS.wallets_required(c, award),
        )
        for c, t in cats.items()
    }
    p = Project(
        slug=slug,
        name=slug,
        status="measuring",
        award_ada=award,
        integrations=integrations,
        delivery=delivery,
        footprint=list(footprint),
    )
    p.own = {TEAM, OPERATOR}
    p.operators = {OPERATOR}
    for k, v in kw.items():
        setattr(p, k, v)
    return p


def day(n, hour=12):
    """Noon UTC of the n-th day after delivery."""
    return DELIVERY + timedelta(days=n, hours=hour)


def epoch_time(epoch, offset_hours=1):
    return PARAMS.epoch_start(epoch) + timedelta(hours=offset_hours)
