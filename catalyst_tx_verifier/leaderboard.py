"""The public leaderboard file: the funded cohort joined to a full count's results, and the checks
the file must pass before it is written."""

from __future__ import annotations

import logging
import re
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from .models.base import ConfigError, validated
from .models.enums import Status
from .models.results import (
    Cohort,
    FeeWeight,
    Funnel,
    Leaderboard,
    LeaderboardEntry,
    Match,
    Meters,
    TransactionCount,
)
from .phoenix import Funded

SCHEMA = 1
MAX_BYTES = 4 * 1024 * 1024  # the most the leaderboard's reader takes
SLUG = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
# a last look for what identifies a wallet: a bech32 address, stake address or key hash, a Byron
# address as the tool keys it, or hex the length of a credential or an address. The private fields
# of the result models are what keeps wallets out; this only catches a slip.
WALLET_ID = re.compile(
    r"(?<![a-z0-9])(?:(?:addr|stake)(?:_test|_vkh)?1[0-9a-z]{30,}|a:[0-9a-z]{30,})"
    r"|(?<![0-9a-f])(?:[0-9a-f]{56}|[0-9a-f]{58}|[0-9a-f]{114})(?![0-9a-f])",
    re.IGNORECASE,
)

log = logging.getLogger(__name__)


def _nothing_counted() -> dict:
    """A project the count never reached shows 0 transactions, not a missing figure."""
    return {
        "funnel": Funnel(
            produced_fees_ada=0,
            transactions=0,
            not_eligible_ada={},
            eligible_fees_ada=0,
            discount_and_daily_cap_removed_ada=0,
            counted_fees_ada=0,
        ),
        "meters": Meters(
            fee_bill_ada_by_epoch={},
            transaction_count=TransactionCount(counted=0, gross_tagged=0),
            daily_chart_ada={},
            match=Match(tag_and_identifier=0, tag_only=0, identifier_only=0),
            fee_weight=FeeWeight(median_fee_ada=None, median_lovelace_per_byte=None),
            network_share=None,
            cohort={},
            team_funded_wallets=0,
        ),
    }


def _entry(item: Funded, doc: dict | None, data_as_of: str) -> dict:
    """One cohort project as the leaderboard shows it, without its rank."""
    if doc is None:
        if item.onboarded:
            raise ConfigError(
                f"proposal {item.proposal_id} ({item.title}) is onboarded but has no counted "
                "project: its registry entry (catalyst.proposal_id) is missing"
            )
        # offboarded before it had a registry entry: its proposal id is its slug
        doc = {
            "slug": item.proposal_id,
            "name": item.title,
            "proposal_id": item.proposal_id,
            "findings": [],
            "data_as_of": data_as_of,
            "status": Status.NOT_DELIVERED,
        }
    elif Fraction(doc["award_ada"]) != item.award_ada:
        raise ConfigError(
            f"{doc['slug']}: the cohort's award is {item.award_ada} ADA, the registry's "
            f"{Fraction(doc['award_ada'])}: floors and payments follow the registry, settle it first"
        )
    return {
        **({} if "funnel" in doc else _nothing_counted()),
        **doc,
        "award_ada": item.award_ada,
        "provisional": doc["status"] != Status.FINAL,
    }


def entries(cohort: list[Funded], docs: list[dict], bonus: Cohort, data_as_of: str) -> list[LeaderboardEntry]:
    """Exactly the cohort's projects: the onboarded ones in §9.2 order (ranking score, highest
    first; projects without one last), then the offboarded ones, which take no rank."""
    by_proposal: dict = {}
    for d in docs:
        if d.get("proposal_id") and by_proposal.setdefault(d["proposal_id"], d) is not d:
            raise ConfigError(
                f"{by_proposal[d['proposal_id']]['slug']} and {d['slug']} carry the same proposal id"
            )
    known = {i.proposal_id for i in cohort}
    for d in docs:
        if d.get("proposal_id") not in known:
            log.warning(f"{d['slug']}: counted but not in the cohort, left out of the leaderboard")
    built = [(i.onboarded, _entry(i, by_proposal.get(i.proposal_id), data_as_of)) for i in cohort]
    ranked = sorted(
        (e for on, e in built if on),
        key=lambda e: (-Fraction(e["bonus"]["ranking_score"]) if "bonus" in e else 1, e["slug"]),
    )
    out = [validated(LeaderboardEntry, {**e, "rank": rank}, e["slug"]) for rank, e in enumerate(ranked, 1)]
    out += [
        validated(LeaderboardEntry, {**e, "rank": None}, e["slug"])
        for e in sorted((e for on, e in built if not on), key=lambda e: e["slug"])
    ]
    slugs = [e.slug for e in out]
    bad = [s for s in slugs if not SLUG.fullmatch(s) or len(s) > 100 or slugs.count(s) > 1]
    if bad:
        raise ConfigError(f"slug(s) not usable in a public address, or not unique: {sorted(set(bad))}")
    outside = sorted(set(bonus.eligible) - {e.slug for e in out if e.rank is not None})
    if outside:  # the ranking was computed with them: it cannot be published as it is
        raise ConfigError(f"bonus-eligible but not onboarded in the cohort: {outside}")
    if len(ranked) != bonus.funded_cohort_size:
        log.warning(
            f"the cohort has {len(ranked)} onboarded project(s); the bonus slots were set for "
            f"a funded cohort of {bonus.funded_cohort_size} (§9.3)"
        )
    return out


def _d(rows: list[dict], key: str) -> Decimal:
    return sum((Decimal(r[key]) for r in rows), Decimal(0))


def _integration_problems(i: dict) -> list[str]:
    counted = Decimal(i["measurement_period"]["counted_fees_ada"])
    rows = [(f"epoch {e['epoch']}", e) for e in i["epochs"]] + [(f"day {d['date']}", d) for d in i["daily"]]
    out = [
        f"{name}: eligible - discount - daily cap is not counted"
        for name, r in rows
        if _d([r], "eligible_ada") - _d([r], "discount_removed_ada") - _d([r], "daily_cap_removed_ada")
        != _d([r], "counted_ada")
    ]
    out += [
        f"epoch {e['epoch']}: produced - not eligible is not eligible"
        for e in i["epochs"]
        if _d([e], "produced_ada") - sum(map(Decimal, e["not_eligible_ada"].values()))
        != _d([e], "eligible_ada")
    ]
    out += [
        f"the {name} do not add up to the measurement period's counted fees"
        for name in ("epochs", "daily")
        if _d(i[name], "counted_ada") != counted
    ]
    window = [
        {k: e[k] for k in ("epoch", "floor_ada", "counted_ada", "status")}
        for e in i["epochs"]
        if e["phase"] == "window"
    ]
    if window != i["rhythm"]["epochs"]:
        out.append("the window epochs differ from the rhythm's")
    return out


def problems(project: dict) -> list[str]:
    """What does not add up, to the lovelace, in one project of the written file."""
    out = []
    integrations = project.get("integrations") or {}
    for key, i in integrations.items():
        out += [f"{project['slug']} {key}: {p}" for p in _integration_problems(i)]
    if integrations:
        each = _d([i["measurement_period"] for i in integrations.values()], "counted_fees_ada")
        c = project["combined"]
        if each - Decimal(c["counted_twice_ada"]) != Decimal(c["counted_fees_ada"]):  # A2.3
            out.append(
                f"{project['slug']}: the integrations' counted fees, less those counted twice, "
                "are not the combined total"
            )
    return out


def write(path: Path, board: Leaderboard) -> None:
    """Writes the file, or refuses with everything that is wrong with it."""
    text = board.text(public=True)  # without the private fields: the public part of the results
    wrong = [p for project in board.document(public=True)["projects"] for p in problems(project)]
    if found := WALLET_ID.search(text):
        wrong.append(f"a wallet identifier in the public file: {found.group()[:12]}…")
    if len(text.encode()) > MAX_BYTES:
        wrong.append(f"the file is over {MAX_BYTES} bytes")
    if wrong:
        raise ConfigError("leaderboard not written: " + "; ".join(wrong))
    path.write_text(text, encoding="utf-8")
