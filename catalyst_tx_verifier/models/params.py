"""The parameter set: every number of the Standard, plus the tables and epochs that follow from them.

§ = the Proof of Adoption & Standard, Part II; A = its Additional Guidelines (links in RULES.md).
No field has a default: the set is frozen (§13.2), so a missing value is an error.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction

from pydantic import Field, model_validator

from ..money import LOVELACE, round_half_up
from .base import ConfigError, Declared, Ratio, UtcTime
from .enums import Category, Network


class Payments(Declared):  # §2.1
    build: Ratio
    adoption: Ratio
    kicker: Ratio


class CategoryParams(Declared):  # §3.1, §3.3
    label: str
    base_floor_ada: int
    credible: tuple[int, int]
    ambitious: tuple[int, int]
    aggressive_above: int

    @property
    def ambitious_midpoint(self) -> Fraction:  # §9.2
        return Fraction(self.ambitious[0] + self.ambitious[1], 2)


class WalletMinimum(Declared):  # §6.1
    floor_ada_per_wallet: int


class Concentration(Declared):  # §6.2
    threshold: Ratio
    factor: Ratio


class DailyCap(Declared):  # §6.3
    share: Ratio


class RhythmParams(Declared):  # §7
    min_window_epochs: int
    gentle_floor_factor: Ratio
    allowance: int
    earned_epochs_per_extra_miss: int
    max_allowance: int
    haircut: Ratio


class Retention(Declared):  # §9.5, §10.1
    epochs: int
    pace_share: Ratio
    pace_bound_divisor: int


class Bonus(Declared):  # §9
    pool_ada: int
    max_share_of_grant: Ratio
    paid_at_ranking: Ratio
    funded_cohort_size: int
    winners: list[tuple[int, int | None, int]]  # §9.3 [min cohort, max cohort, winners]


class NetworkDenominator(Declared):  # §11.1.8
    days: int
    context_days: list[int]


class Publication(Declared):  # §10.2, §11.2, §11.4
    epochs: int
    review_release_days: int


class MessageTag(Declared):  # §4.1
    label: str
    prefix: str


class Funding(Declared):  # A4.5
    token_min_ada_cap: Ratio

    @property
    def token_min_lovelace_cap(self) -> int:
        return int(self.token_min_ada_cap * LOVELACE)


class Identity(Declared):  # §5.3
    enforce_attestation_verification: bool
    metadata_label: str
    authority_from: UtcTime  # AUTH_BEGIN / AUTH_END records are looked for from this day on


class Program(Declared):  # A1
    m1_deadline: date
    end_epoch: int


class Epochs(Declared):  # §1.1
    anchor_epoch: int
    anchor_start: UtcTime
    length_seconds: int


class Params(Declared):
    raw: dict = Field(exclude=True, repr=False)  # the file as written: what the published hash covers
    version: str
    network: Network
    payments: Payments
    reference_award_ada: int
    categories: dict[Category, CategoryParams]
    wallet_minimum: WalletMinimum
    concentration: Concentration
    daily_cap: DailyCap
    rhythm: RhythmParams
    retention: Retention
    bonus: Bonus
    network_denominator: NetworkDenominator
    publication: Publication
    message_tag: MessageTag
    funding: Funding
    identity: Identity
    program: Program
    epochs: Epochs

    @model_validator(mode="before")
    @classmethod
    def _keep_raw(cls, data):
        return {**data, "raw": data} if isinstance(data, dict) else data

    @model_validator(mode="after")
    def _every_category(self):
        if missing := set(Category) - set(self.categories):
            raise ValueError(f"categories missing: {', '.join(sorted(missing))}")
        return self

    @property
    def mainnet(self) -> bool:
        return self.network == Network.MAINNET

    # --- epochs (§1.1) ---------------------------------------------------
    def epoch_start(self, epoch: int) -> datetime:
        e = self.epochs
        return e.anchor_start + timedelta(seconds=(epoch - e.anchor_epoch) * e.length_seconds)

    def epoch_end(self, epoch: int) -> datetime:
        return self.epoch_start(epoch + 1)

    def epoch_of(self, when: datetime) -> int:
        e = self.epochs
        return e.anchor_epoch + math.floor((when - e.anchor_start).total_seconds() / e.length_seconds)

    @property
    def program_end(self) -> datetime:  # A1.1
        return self.epoch_end(self.program.end_epoch)

    @property
    def retention_first_epoch(self) -> int:  # A1.3
        return self.program.end_epoch + 1

    @property
    def retention_last_epoch(self) -> int:
        return self.program.end_epoch + self.retention.epochs

    # --- §3.1 / §3.3 / §6.1 tables --------------------------------------
    def scale(self, award_ada: int) -> Fraction:
        """sqrt(award / reference award), exact to 40 digits."""
        return Fraction((Decimal(award_ada) / Decimal(self.reference_award_ada)).sqrt())

    def floor_ada(self, category: Category, award_ada: int) -> int:
        """§3.1 required floor, rounded to the ADA as in the published table."""
        return int(round_half_up(self.categories[category].base_floor_ada * self.scale(award_ada), 0))

    def wallets_required(self, category: Category, award_ada: int) -> int:
        """§6.1 one wallet per [10] ADA of floor, rounded up."""
        return math.ceil(
            Fraction(self.floor_ada(category, award_ada), self.wallet_minimum.floor_ada_per_wallet)
        )

    def ambitious_ceiling_ada(self, category: Category, award_ada: int) -> Fraction:
        """§3.3 Ambitious upper bound scaled to the award (used by §10.1)."""
        return self.categories[category].ambitious[1] * self.scale(award_ada)

    def band(self, category: Category, award_ada: int, target_ada) -> str:
        """§3.3 where a target sits in the scaled guidance ranges."""
        c, s, t = self.categories[category], self.scale(award_ada), Fraction(target_ada)
        if t > c.aggressive_above * s:
            return "aggressive"
        if t >= c.ambitious[0] * s:
            return "ambitious"
        if t >= c.credible[0] * s:
            return "credible"
        return "below-credible"

    def bonus_winner_count(self, cohort_size: int | None = None) -> int:  # §9.3
        n = self.bonus.funded_cohort_size if cohort_size is None else cohort_size
        for lo, hi, winners in self.bonus.winners:
            if n >= lo and (hi is None or n <= hi):
                return winners
        raise ConfigError(f"no §9.3 row for cohort size {n}")

    def content_hash(self) -> str:
        blob = json.dumps(self.raw, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(blob.encode()).hexdigest()
