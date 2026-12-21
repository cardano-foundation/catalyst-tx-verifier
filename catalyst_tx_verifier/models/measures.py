"""What the counting works out on the way to a result. Amounts are in whole lovelace."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from fractions import Fraction

from pydantic import BaseModel

from .base import Frozen
from .chain import Tx
from .enums import AttestationReason, Category, CreditSource, EpochStatus, Rule
from .params import Params
from .results import Rejection


class Schedule(Frozen):
    delivery: datetime  # counting starts here (A1.4)
    delivery_epoch: int
    missed_deadline: bool  # §4.2: the window never opens
    window_first: int  # first floored epoch (the entry epoch ends where it starts)
    window_last: int
    window_epochs: int
    allowance: int
    period_end: datetime  # program end
    retention_start: datetime
    retention_end: datetime

    @property
    def window_range(self) -> range:
        return range(self.window_first, self.window_last + 1)


class Rhythm(Frozen):
    floors: dict[int, Fraction]  # epoch -> floor
    fees: dict[int, int]  # epoch -> counted fees
    target_reached_epoch: int | None  # §7.4
    # waived: after the target was reached, the floor no longer applies; pending: not complete at the data's tip
    status: dict[int, EpochStatus]
    misses: list[int]  # epochs whose floor was missed
    beyond_allowance: int
    factor: Fraction  # §7.2 / §8.1


class Share(Frozen):
    """Part of a transaction's fee, and the wallet it counts for."""

    wallet: str  # wallet group (A5.1) the fee is attributed to
    lovelace: int
    via: CreditSource


class Credit(Share):
    """A fee that counts, for one integration and one wallet."""

    tx: str
    integration: Category
    time: datetime


class Reason(Frozen):
    """Why a fee does not count."""

    rule: Rule
    detail: str
    reason: AttestationReason | None = None


class Request(BaseModel):
    """A user's request (A4.6): the wallet that made it and the execution charge it prepaid."""

    wallet: str
    cap: int
    attributed: int = 0


class EligibilityResult(BaseModel):
    credits: list[Credit] = []
    rejections: list[Rejection] = []
    tagged: set[str] = set()  # tx hashes carrying the message tag (§11.1.6)
    identified: set[str] = set()  # tx hashes matching a declared identifier
    # per integration: the identified or tagged tx hashes in which one of its identifiers runs
    ran: dict[Category, set[str]] = {}
    # wallet -> chain position (Tx.order) of the first team funding (A4.2)
    funded: dict[str, tuple] = {}
    # CIP-0170 signer AID -> its authority records and the attestations that passed the on-chain checks
    signers: dict[str, dict] = {}

    def reject(self, tx: Tx, integration: Category | None, reason: Reason) -> None:
        code = {"reason": reason.reason} if reason.reason else {}  # unset, it is not written
        self.rejections.append(
            Rejection(
                tx=tx.hash,
                integration=integration,
                rule=reason.rule,
                detail=reason.detail,
                fee_ada=tx.fee,
                **code,
            )
        )


class Counted(Frozen):
    tx: str
    wallet: str
    time: datetime
    eligible: int  # after §5
    discounted: int  # after §6.2
    counted: int  # after §6.2 and §6.3


class WalletCount(Frozen):
    eligible: int
    counted: int
    share: Fraction


class PeriodCount(Frozen):
    items: list[Counted]
    eligible_total: int
    discounted_total: int
    counted_total: int
    wallets: dict[str, WalletCount]  # distinct external wallets (common-source groups count once, A5.1)
    wallet_minimum: int
    wallet_minimum_met: bool
    daily_cap: int  # §6.3: the most one UTC day contributes
    capped_days: dict[str, int]  # day -> removed by the cap

    def _by(self, key) -> dict:
        out: defaultdict[object, int] = defaultdict(int)
        for i in self.items:
            out[key(i)] += i.counted
        return dict(out)

    def by_epoch(self, params: Params) -> dict:
        return self._by(lambda i: params.epoch_of(i.time))

    def by_tx(self) -> dict:
        return self._by(lambda i: i.tx)
