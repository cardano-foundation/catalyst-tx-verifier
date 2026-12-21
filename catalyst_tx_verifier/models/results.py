"""What the tool writes: a result per project, the cohort ranking and the public leaderboard.

Amounts are ADA strings with six decimals (`money.ada`), built from lovelace. Ratios stay exact and
are rounded when written. A model's `private` fields (rejected transactions, review findings, wallet
identifiers) are written to the internal results only: the public leaderboard leaves them out.
"""

from __future__ import annotations

import json
from fractions import Fraction
from typing import Annotated, ClassVar, Literal

from pydantic import BeforeValidator, Field, PlainSerializer, model_serializer

from ..money import LOVELACE, ada, ratio
from .base import Frozen
from .enums import AttestationReason, Category, EpochStatus, Rule, Status

Ada = Annotated[
    str, BeforeValidator(lambda v: ada(v) if isinstance(v, (int, Fraction)) else v)
]  # from lovelace
# whole ADA: an int in the tool, written like every other amount
WholeAda = Annotated[
    int,
    BeforeValidator(lambda v: int(Fraction(v)) if isinstance(v, str) else v),
    PlainSerializer(lambda v: ada(v * LOVELACE), return_type=str),
]
Ratio2 = Annotated[Fraction, PlainSerializer(lambda f: ratio(f, 2), return_type=str)]
Ratio4 = Annotated[Fraction, PlainSerializer(lambda f: ratio(f, 4), return_type=str)]
Ratio6 = Annotated[Fraction, PlainSerializer(lambda f: ratio(f, 6), return_type=str)]
Ratio8 = Annotated[Fraction, PlainSerializer(lambda f: ratio(f, 8), return_type=str)]


class Written(Frozen):
    private: ClassVar[set[str]] = set()  # the fields the public leaderboard leaves out

    @model_serializer(mode="wrap")
    def _written(self, handler, info) -> dict:
        doc = handler(self)
        return {k: v for k, v in doc.items() if k not in self.private} if info.context else doc

    def document(self, public: bool = False) -> dict:
        """The JSON to write. A field with a default is one a result may not reach: it is left out
        unless set, never written as null."""
        return self.model_dump(mode="json", by_alias=True, exclude_unset=True, context=public)

    def text(self, public: bool = False) -> str:
        """The file to write: the same bytes for the same result."""
        return json.dumps(self.document(public), indent=1, sort_keys=True) + "\n"


# --- one project ---------------------------------------------------------------


class ScheduleResult(Written):
    milestone_1_delivery: str
    delivery_epoch: int
    entry_epoch_ends: str
    window_epochs: tuple[int, int]  # first, last
    window_length: int
    allowance: int
    program_end: str
    retention_epochs: tuple[int, int]
    retention_end: str


class TopWallet(Written):
    private = {"wallet"}
    wallet: str
    eligible_ada: Ada
    counted_ada: Ada
    share: Ratio4


class Period(Written):
    complete: bool
    eligible_fees_ada: Ada
    after_concentration_discount_ada: Ada
    counted_fees_ada: Ada
    transactions: int
    external_wallets: int
    wallet_minimum: int
    wallet_minimum_met: bool
    daily_cap_removed_ada: dict[str, Ada]  # by day
    top_wallets: list[TopWallet]


class RhythmEpoch(Written):
    epoch: int
    floor_ada: Ada
    counted_ada: Ada
    status: EpochStatus


class RhythmResult(Written):
    epochs: list[RhythmEpoch]
    misses: list[int]
    allowance: int
    misses_beyond_allowance: int
    factor: Ratio6


class Pace(Written):
    needed_ada_per_epoch: Ada | None
    epochs_left: int
    last_full_epoch: int | None
    last_full_epoch_ada: Ada | None
    on_track: bool | None  # None while no window epoch has finished


class Breakdown(Written):
    """One integration's fees in one epoch or one UTC day of the measurement period:
    eligible - discount removed - daily cap removed = counted, to the lovelace."""

    produced_ada: Ada  # fees of the transactions that run the integration
    eligible_ada: Ada
    discount_removed_ada: Ada  # §6.2, each fee's part
    daily_cap_removed_ada: Ada  # §6.3, each fee's part
    counted_ada: Ada


class EpochBreakdown(Breakdown):
    epoch: int
    starts_at: str
    ends_at: str
    phase: Literal["entry", "window"]
    floor_ada: Ada | None  # these two: window epochs only, as in the rhythm
    status: EpochStatus | None
    not_eligible_ada: dict[Rule, Ada]  # produced - these = eligible
    transactions_produced: int
    transactions_counted: int  # with an eligible fee


class DayBreakdown(Breakdown):
    date: str
    epoch: int  # the epoch running at 00:00 UTC of the day
    daily_cap_ada: Ada


class IntegrationResult(Written):
    target_ada: WholeAda
    floor_ada: WholeAda
    band: str
    measurement_period: Period
    target_reached: bool
    target_reached_epoch: int | None
    calibration: Ratio4  # §11.1.10
    rhythm: RhythmResult
    pace: Pace
    climb: Ratio6
    fraction: Ratio6  # rhythm factor x climb (§8.1)
    epochs: list[EpochBreakdown]  # delivery epoch to the end of the window
    daily: list[DayBreakdown]  # UTC days with a transaction that runs the integration
    retention_period: Period
    # cip170 only. true: the on-chain checks passed, the signatures are not verified
    provisional: bool | None = None


class Combined(Written):
    counted_fees_ada: Ada
    window_counted_fees_ada: Ada
    counted_twice_ada: Ada  # A2.3: sum of the integrations' counted fees - this = counted_fees_ada
    floors_ada: WholeAda
    targets_ada: WholeAda
    on_track: bool | None


class Funnel(Written):
    produced_fees_ada: Ada
    transactions: int
    not_eligible_ada: dict[Rule, Ada]
    eligible_fees_ada: Ada
    discount_and_daily_cap_removed_ada: Ada
    counted_fees_ada: Ada


class Adoption(Written):
    fraction: Ratio6
    payment_ada: Ada
    at_stake_ada: Ada


class RetentionResult(Written):
    window_pace_ada_per_epoch: Ada
    required_ada_per_epoch: Ada
    counted_fees_ada: Ada
    average_ada_per_epoch: Ada
    wallet_minimums_met: bool
    met: bool | None  # None until the retention period ends


class Kicker(Written):
    eligible: bool
    payment_ada: Ada
    at_stake_ada: Ada


class BonusResult(Written):
    private = {"integrity_record_clean"}
    eligible: bool
    decided: bool
    ranking_score: Ratio4
    integrity_record_clean: bool


class TransactionCount(Written):
    counted: int
    gross_tagged: int


class Match(Written):
    tag_and_identifier: int
    tag_only: int
    identifier_only: int


class FeeWeight(Written):
    median_fee_ada: Ada | None
    median_lovelace_per_byte: Ratio2 | None


class CohortEpoch(Written):
    new: int
    returning: int


class Meters(Written):
    """§11.1, by meter number."""

    fee_bill_ada_by_epoch: dict[int, Ada]  # 1
    transaction_count: TransactionCount  # 2
    daily_chart_ada: dict[str, Ada]  # 5
    match: Match  # 6
    fee_weight: FeeWeight  # 7
    network_share: Ratio8 | None  # 8
    cohort: dict[int, CohortEpoch]  # 9: new versus returning external wallets per epoch
    team_funded_wallets: int


class Rejection(Written):
    """A transaction whose fee does not count, and the rule that says so."""

    tx: str
    integration: Category | None
    rule: Rule
    detail: str
    fee_ada: Ada
    reason: AttestationReason | None = None  # cip170 only


class AttestationSigner(Written):
    """A CIP-0170 signer: whose KERI key event log the signatures are to be checked against."""

    aid: str
    credentials: list[str]  # SAIDs of the leaf credentials its AUTH_BEGIN records carry
    auth_begin: list[str]  # transactions, in chain order
    auth_end: list[str]
    attestations: list[str]  # ATTEST / ATTEST_TX transactions that passed the on-chain checks


class IdentityResult(Written):
    signers: list[AttestationSigner]
    rejected: dict[AttestationReason, int]  # transactions per reason


class Rejections(Written):
    by_rule: dict[Rule, int]
    transactions: list[Rejection]


class Manifest(Written):
    private = {"tip", "enforce_attestation_verification", "project_sha256"}
    tool_version: str
    code_sha: str
    params_version: str
    params_sha256: str
    facts_sha256: str
    tip: dict
    enforce_attestation_verification: bool
    project_sha256: str | None = None
    cohort_sha256: str | None = None  # the leaderboard only: the cohort file it was built from


class ProjectResult(Written):
    private = {
        "section_12_finding",
        "rejections",
        "adoption_payment_ada",
        "kicker_ada",
        "bonus_eligible",
        "manifest",
        "identity",
    }
    slug: str
    name: str
    proposal_id: str | None
    findings: list[str]
    award_ada: WholeAda
    data_as_of: str
    status: Status
    schedule: ScheduleResult | None = None  # from here on: only once Milestone 1 is delivered
    integrations: dict[Category, IntegrationResult] | None = None  # and these: only if delivered in time
    combined: Combined | None = None
    funnel: Funnel | None = None
    adoption: Adoption | None = None
    retention: RetentionResult | None = None
    kicker: Kicker | None = None
    bonus: BonusResult | None = None
    meters: Meters | None = None
    section_12_finding: bool | None = None
    rejections: Rejections | None = None
    identity: IdentityResult | None = None  # only with a cip170 integration
    adoption_payment_ada: Ada | None = None  # these three: only when the deadline was missed (§4.2)
    kicker_ada: Ada | None = None
    bonus_eligible: bool | None = None
    manifest: Manifest | None = None


# --- the cohort ------------------------------------------------------------------


class Winner(Written):
    slug: str
    rank: int
    score: Ratio4
    bonus_ada: Ada
    paid_at_ranking_ada: Ada
    retention_met: bool | None
    paid_after_retention_ada: Ada


class NetworkAverages(Written):
    """§11.1.8: network-wide fees per day."""

    days: int
    average_daily_fees_ada: Ada | None
    context_average_daily_fees_ada: dict[int, Ada | None]
    trailing_average_ada_by_day: dict[str, Ada]


class Cohort(Written):
    """§9: the bonus among the eligible teams."""

    private = {"manifest", "network_denominator"}
    funded_cohort_size: int
    winner_slots: int
    pool_ada: WholeAda
    eligible: list[str]
    winners: list[Winner]
    manifest: Manifest | None = None  # these two: set when the cohort is written
    network_denominator: NetworkAverages | None = None


class LeaderboardEntry(ProjectResult):
    provisional: bool  # §11.2: numbers are final only after publication
    rank: int | None  # none: offboarded


class Leaderboard(Written):
    """The one file meant for publication."""

    version: int = Field(alias="schema")
    data_as_of: str
    tip: dict
    provenance: Manifest
    network_denominator: NetworkAverages | None
    bonus: Cohort
    projects: list[LeaderboardEntry]
