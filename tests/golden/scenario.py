"""The golden scenario: three projects through a whole program, written as the files the tool reads.

- steady: one integration, every floor met, the target reached in the last window epoch, the
  retention pace held; one fee paid by its own team (§5.2).
- bumpy: two window epochs missed, one more than the allowance (§7.2); a wallet paying over 35%
  of the period (§6.2), on a day over 20% of it (§6.3); a ruling that excludes a wallet, a
  transaction and a reward period, and groups two wallets (§11.3, A7.2, A5.1).
- twofold: two integrations on one script; the fees that move the verified stablecoin count for
  both, and once in the combined total (A2.3).

The funded cohort also lists a project that left before it had a registry entry. Everything is
derived from names, so the files come out the same on every run.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import yaml

from catalyst_tx_verifier.models.chain import Output, Tx
from catalyst_tx_verifier.money import LOVELACE as A
from catalyst_tx_verifier.registry import load_params
from catalyst_tx_verifier.sources.base import write_facts

ROOT = Path(__file__).resolve().parents[2]
PARAMS = load_params(ROOT / "params" / "example.yaml")
DELIVERY = "2027-01-15"
DECLARED = "2027-01-10"
TIP = {"time": "2027-04-25T00:00:00Z", "block_no": 11_000_000, "hash": hashlib.sha256(b"tip").hexdigest()}


def cred(tag: str) -> str:
    """A 28-byte credential or policy id, hex."""
    return hashlib.blake2b(tag.encode(), digest_size=28).hexdigest()


def txid(tag: str) -> str:
    return hashlib.blake2b(tag.encode(), digest_size=32).hexdigest()


USDM = cred("usdm")  # the verified stablecoin policy
SCRIPT = {slug: cred(f"{slug}-script") for slug in ("steady", "bumpy", "twofold")}
EXCLUDED_TX = txid("bumpy-684-1")


def at(epoch: int, hours: float) -> datetime:
    return PARAMS.epoch_start(epoch) + timedelta(hours=hours)


def payment(name: str, when: datetime, wallet: str, fee_ada: str, script: str, usd: bool = False) -> Tx:
    """A wallet runs the project's script and pays the fee from its own ADA."""
    fee, src, h = int(Decimal(fee_ada) * A), txid(f"{name}-src"), txid(name)
    assets = {USDM: {"55534443": 10}} if usd else {}
    pay, stake = cred(f"{wallet}-pay"), cred(wallet)
    return Tx(
        hash=h,
        time=when,
        fee=fee,
        size=400,
        inputs=(
            Output(tx=src, ix=0, pay=pay, stake=stake, lovelace=fee + 2 * A),
            Output(tx=src, ix=1, pay=script, pay_script=True, lovelace=2 * A, assets=assets),
        ),
        outputs=(
            Output(tx=h, ix=0, pay=script, pay_script=True, lovelace=2 * A, assets=assets),
            Output(tx=h, ix=1, pay=pay, stake=stake, lovelace=2 * A),
        ),
        scripts=frozenset([script]),
        block_no=int((when - datetime(2027, 1, 1, tzinfo=timezone.utc)).total_seconds() // 20),
    )


def steady() -> list[Tx]:
    s, txs = SCRIPT["steady"], []
    for i, hours in enumerate((30, 80)):  # the entry epochs count toward the total, not the floors
        txs.append(payment(f"steady-entry-{i}", at(680, hours), f"steady-w{i}", "5", s))
    for e, total in zip(range(682, 688), ("42.5", "47.25", "50", "58", "61.5", "64")):
        for k in range(3):
            third = str(Decimal(total) / 3)
            txs.append(payment(f"steady-{e}-{k}", at(e, 2 + 48 * k), f"steady-w{(e * 3 + k) % 12}", third, s))
    txs.append(payment("steady-own", at(684, 30), "steady-team", "9", s))  # never counts (§5.2)
    for e in range(688, 700):
        for k in range(2):
            txs.append(payment(f"steady-{e}-{k}", at(e, 10 + 50 * k), f"steady-w{(e * 2 + k) % 12}", "20", s))
    return txs


def bumpy() -> list[Tx]:
    s, txs = SCRIPT["bumpy"], []
    for e, total in zip(range(682, 688), ("70", "20", "90", "30", "100", "110")):
        for k in range(4):
            fee = str(Decimal(total) / 4)
            txs.append(payment(f"bumpy-{e}-{k}", at(e, 3 + 28 * k), f"bumpy-w{(e * 4 + k) % 17}", fee, s))
    for k in range(3):  # one wallet, one day: over 35% of the period, and the day over 20%
        txs.append(payment(f"bumpy-whale-{k}", at(686, 30 + k), "bumpy-whale", "80", s))
    txs.append(payment("bumpy-reward", at(685, 50), "bumpy-w1", "12", s))  # inside the reward period
    for e in range(688, 700):
        txs.append(payment(f"bumpy-{e}", at(e, 20), f"bumpy-w{e % 17}", "15", s))
    return txs


def twofold() -> list[Tx]:
    s, txs = SCRIPT["twofold"], []
    for e in range(682, 688):
        for k in range(3):  # moves the stablecoin: both integrations
            txs.append(
                payment(f"twofold-{e}-{k}", at(e, 4 + 30 * k), f"twofold-w{(e * 3 + k) % 20}", "25", s, True)
            )
        txs.append(payment(f"twofold-{e}-p", at(e, 100), f"twofold-w{e % 20}", "12", s))  # cip113 only
    for e in range(688, 700):
        for k in range(2):
            name, wallet = f"twofold-{e}-{k}", f"twofold-w{(e * 2 + k) % 20}"
            txs.append(payment(name, at(e, 12 + 40 * k), wallet, "18", s, True))
    return txs


def integration(category: str, target: int) -> dict:
    return {"category": category, "fee_target_ada": target}


def project(slug: str, award: int, n: int, integrations: list, footprint: list) -> dict:
    return {
        "slug": slug,
        "name": f"{slug.capitalize()} project",
        "catalyst": {"proposal_id": f"00000000-0000-4000-8000-{n:012d}"},
        "award_ada": award,
        "integrations": integrations,
        "milestones": {"m1_delivery": DELIVERY},
        "footprint": footprint,
        "own_wallets": [{"kind": "stake_key", "value": cred(f"{slug}-team")}],
    }


def script_entry(slug: str, integration: str | None) -> dict:
    entry = {"kind": "script_hash", "value": SCRIPT[slug], "declared_at": DECLARED}
    return {"integration": integration, **entry} if integration else entry


PROJECTS = [
    project("steady", 50_000, 1, [integration("cip113", 300)], [script_entry("steady", "cip113")]),
    project("bumpy", 100_000, 2, [integration("cip113", 500)], [script_entry("bumpy", "cip113")]),
    project(
        "twofold",
        50_000,
        3,
        [integration("cip113", 250), integration("stablecoins", 400)],
        [
            script_entry("twofold", None),  # project-wide: the script of both integrations
            {
                "integration": "stablecoins",
                "kind": "asset_policy",
                "role": "filter",
                "value": USDM,
                "declared_at": DECLARED,
            },
        ],
    ),
]

RULINGS = {
    "bumpy": {
        "slug": "bumpy",
        "findings": ["https://example.org/findings/bumpy-1"],
        "excluded_wallets": [{"kind": "stake_key", "value": cred("bumpy-w3")}],
        "excluded_txs": [EXCLUDED_TX],
        "excluded_intervals": [{"from": "2027-02-10T00:00:00Z", "to": "2027-02-11T00:00:00Z"}],
        "wallet_groups": [
            {
                "name": "one-funder",
                "members": [{"kind": "stake_key", "value": cred(f"bumpy-w{i}")} for i in (4, 5)],
            }
        ],
    }
}


def funded(p: dict, status: str = "onboarded") -> dict:
    return {
        "proposalId": p["catalyst"]["proposal_id"],
        "title": p["name"],
        "requestedAmount": p["award_ada"],
        "awardAmount": p["award_ada"],
        "fundingStatus": status,
        "fundingEffectiveAt": 1_790_000_000_000,
    }


COHORT = [funded(p) for p in PROJECTS] + [
    funded(
        {
            "catalyst": {"proposal_id": "00000000-0000-4000-8000-000000000099"},
            "name": "Left early",
            "award_ada": 75_000,
        },
        "offboarded",
    )
]


def network_fees() -> dict:
    """Network-wide fees per UTC day, enough days back for the [365]-day context average."""
    last = date(2027, 4, 24)
    return {(last - timedelta(days=i)).isoformat(): (20_000 + (i % 7) * 1_000) * A for i in range(400)}


def write(folder: Path) -> dict:
    """The registry, the facts file and the saved cohort, in `folder`. -> the paths."""
    projects, rulings = folder / "projects", folder / "rulings"
    for p in PROJECTS:
        (projects / p["slug"]).mkdir(parents=True, exist_ok=True)
        (projects / p["slug"] / "project.yaml").write_text(yaml.safe_dump(p, sort_keys=False))
    rulings.mkdir(parents=True, exist_ok=True)
    for slug, ruling in RULINGS.items():
        (rulings / f"{slug}.yaml").write_text(yaml.safe_dump(ruling, sort_keys=False))
    facts = {"steady": steady(), "bumpy": bumpy(), "twofold": twofold()}
    write_facts(
        folder / "facts.json", "golden", TIP, facts, network=PARAMS.network, network_fees=network_fees()
    )
    (folder / "cohort.json").write_text(json.dumps(COHORT, indent=1) + "\n")
    return {
        "projects": projects,
        "rulings": rulings,
        "facts": folder / "facts.json",
        "cohort": folder / "cohort.json",
    }
