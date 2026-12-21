"""The single deterministic pass of §6.4: eligibility (§5), wallet minimum (§6.1),
concentration discount (§6.2), daily cap (§6.3), then totals, floors and formulas (§7 to §10).

Same facts, same parameters, same registry => same result, byte for byte.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any, NamedTuple

from . import payments
from .counting import count_period
from .eligibility import Engine
from .models import results
from .models.base import parse_time
from .models.enums import Category, Rule, Status
from .models.measures import EligibilityResult, PeriodCount, Rhythm, Schedule
from .models.params import Params
from .models.project import Project
from .money import LOVELACE, whole
from .schedule import assess_rhythm, build_schedule


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _combined(counts: dict) -> dict:
    """A2.3: a transaction that counts under two integrations counts its fee once in
    combined totals: the larger of its counted amounts. -> {tx: (time, lovelace)}"""
    out: dict = {}
    for pc in counts.values():
        times = {i.tx: i.time for i in pc.items}
        for tx, amount in pc.by_tx().items():
            if tx not in out or amount > out[tx][1]:
                out[tx] = (times[tx], amount)
    return out


def _period(pc: PeriodCount, complete: bool) -> results.Period:
    top = sorted(pc.wallets.items(), key=lambda kv: (-kv[1].eligible, kv[0]))[:10]
    return results.Period(
        complete=complete,
        eligible_fees_ada=pc.eligible_total,
        after_concentration_discount_ada=pc.discounted_total,
        counted_fees_ada=pc.counted_total,
        transactions=len({i.tx for i in pc.items}),
        external_wallets=len(pc.wallets),
        wallet_minimum=pc.wallet_minimum,
        wallet_minimum_met=pc.wallet_minimum_met,
        daily_cap_removed_ada=pc.capped_days,
        top_wallets=[
            results.TopWallet(wallet=w, eligible_ada=v.eligible, counted_ada=v.counted, share=v.share)
            for w, v in top
        ],
    )


def _pace(
    rhythm: Rhythm, counted: int, target_ada: int, met: bool, params: Params, tip: datetime
) -> results.Pace:
    """Simple-view status: on track when the last full window epoch reached the pace still needed
    to reach the target by window close. None while no window epoch has finished."""
    open_ = [e for e in rhythm.floors if params.epoch_end(e) > tip]
    done = [e for e in rhythm.floors if params.epoch_end(e) <= tip]
    needed = Fraction(max(0, target_ada * LOVELACE - counted), len(open_)) if open_ else None
    last = done[-1] if done else None
    if met:
        on_track = True
    elif needed is None:  # no window epoch left open
        on_track = False  # window closed short of the target
    elif last is None:
        on_track = None
    else:
        on_track = rhythm.fees[last] >= needed
    return results.Pace(
        needed_ada_per_epoch=needed,
        epochs_left=len(open_),
        last_full_epoch=last,
        last_full_epoch_ada=None if last is None else rhythm.fees.get(last),
        on_track=on_track,
    )


def _funnel(
    txs: list, elig: EligibilityResult, credits: list, counted: int, start: datetime, end: datetime
) -> results.Funnel:
    """Measurement period, each transaction's fee once: what the footprint produced on chain, what
    eligibility removed (each transaction's uncredited part under its first rejection rule), and
    what the concentration discount and daily cap removed on the way to the counted total."""
    by_hash = {t.hash: t for t in txs}
    footprint = [by_hash[h] for h in elig.identified | elig.tagged if start <= by_hash[h].time < end]
    per_tx: defaultdict[str, defaultdict[Category, int]] = defaultdict(lambda: defaultdict(int))
    for c in credits:
        per_tx[c.tx][c.integration] += c.lovelace
    first_rule: dict = {}
    for r in elig.rejections:
        first_rule.setdefault(r.tx, r.rule)
    eligible, removed = 0, defaultdict[Rule, int](int)
    for t in footprint:
        credited = max(per_tx[t.hash].values(), default=0)
        eligible += credited
        if t.fee > credited:  # with no rejection: part of the fee met from elsewhere (A4.1)
            removed[first_rule.get(t.hash, Rule.PAYING_WALLET)] += t.fee - credited
    return results.Funnel(
        produced_fees_ada=sum(t.fee for t in footprint),
        transactions=len(footprint),
        not_eligible_ada=removed,
        eligible_fees_ada=eligible,
        discount_and_daily_cap_removed_ada=eligible - counted,
        counted_fees_ada=counted,
    )


class Row(NamedTuple):
    """A transaction that runs an integration, and what became of its fee there."""

    time: datetime
    fee: int
    rule: Rule  # the rule its uncredited part falls under
    eligible: int
    discounted: int
    counted: int


def _rows(
    cat: Category,
    txs: list,
    elig: EligibilityResult,
    pc: PeriodCount,
    start: datetime,
    end: datetime,
    tip: datetime,
) -> list[Row]:
    """One row per transaction that runs the integration in the period."""
    parts: defaultdict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    for i in pc.items:
        for n, amount in enumerate((i.eligible, i.discounted, i.counted)):
            parts[i.tx][n] += amount
    first_rule: dict = {}
    for r in elig.rejections:
        if r.integration in (None, cat):
            first_rule.setdefault(r.tx, r.rule)
    ran = elig.ran.get(cat, ())
    return [
        Row(t.time, t.fee, first_rule.get(t.hash, Rule.PAYING_WALLET), *parts[t.hash])
        for t in {t.hash: t for t in txs}.values()
        if t.hash in ran and start <= t.time < end and t.time <= tip
    ]


def _sums(rows: list[Row]) -> tuple[dict, dict]:
    """-> (the amounts of a Breakdown, what eligibility removed by rule)"""
    not_eligible: defaultdict[Rule, int] = defaultdict(int)
    for r in rows:
        if r.fee > r.eligible:
            not_eligible[r.rule] += r.fee - r.eligible
    eligible, discounted = sum(r.eligible for r in rows), sum(r.discounted for r in rows)
    counted = sum(r.counted for r in rows)
    return dict(
        produced_ada=sum(r.fee for r in rows),
        eligible_ada=eligible,
        discount_removed_ada=eligible - discounted,
        daily_cap_removed_ada=discounted - counted,
        counted_ada=counted,
    ), not_eligible


def _epochs(rows: list[Row], rhythm: Rhythm, sch: Schedule, params: Params) -> list[results.EpochBreakdown]:
    out = []
    for epoch in range(sch.delivery_epoch, sch.window_last + 1):
        mine = [r for r in rows if params.epoch_of(r.time) == epoch]
        amounts, not_eligible = _sums(mine)
        out.append(
            results.EpochBreakdown(
                epoch=epoch,
                starts_at=_iso(params.epoch_start(epoch)),
                ends_at=_iso(params.epoch_end(epoch)),
                phase="window" if epoch in rhythm.floors else "entry",
                floor_ada=rhythm.floors.get(epoch),
                status=rhythm.status.get(epoch),
                not_eligible_ada=not_eligible,
                transactions_produced=len(mine),
                transactions_counted=sum(1 for r in mine if r.eligible),
                **amounts,
            )
        )
    return out


def _days(rows: list[Row], cap: int, sch: Schedule, params: Params) -> list[results.DayBreakdown]:
    by_day = defaultdict(list)
    for r in rows:
        by_day[r.time.date()].append(r)
    # a day spanning two epochs names the one running at 00:00 UTC (never one before delivery)
    return [
        results.DayBreakdown(
            date=day.isoformat(),
            daily_cap_ada=cap,
            epoch=max(params.epoch_of(parse_time(day)), sch.delivery_epoch),
            **_sums(mine)[0],
        )
        for day, mine in sorted(by_day.items())
    ]


def network_denominator(fees: dict, tip: datetime, params: Params) -> results.NetworkAverages | None:
    """§11.1.8: trailing averages of network-wide fees per day, over complete UTC days before the tip."""
    if not fees:
        return None
    last = tip.date() - timedelta(days=1)

    def avg(n, upto=last):
        days = [(upto - timedelta(days=i)).isoformat() for i in range(n)]
        return Fraction(sum(fees[d] for d in days), n) if all(d in fees for d in days) else None

    n = params.network_denominator.days
    return results.NetworkAverages(
        days=n,
        average_daily_fees_ada=avg(n),
        context_average_daily_fees_ada={c: avg(c) for c in params.network_denominator.context_days},
        trailing_average_ada_by_day={
            d: v for d in sorted(fees) if (v := avg(n, datetime.fromisoformat(d).date())) is not None
        },
    )


def _network_share(combined: dict, fees: dict, tip: datetime, params: Params) -> Fraction | None:
    """Counted fees over the last complete [30] days as a share of the network's fees in them."""
    last = tip.date() - timedelta(days=1)
    days = {(last - timedelta(days=i)).isoformat() for i in range(params.network_denominator.days)}
    if not fees or not days <= fees.keys():
        return None
    mine = sum(v for t, v in combined.values() if t.date().isoformat() in days)
    total = sum(fees[d] for d in days)
    return Fraction(mine, total) if total else None


def _schedule(sch: Schedule, params: Params) -> results.ScheduleResult:
    return results.ScheduleResult(
        milestone_1_delivery=_iso(sch.delivery),
        delivery_epoch=sch.delivery_epoch,
        entry_epoch_ends=_iso(params.epoch_start(sch.window_first)),
        window_epochs=(sch.window_first, sch.window_last),
        window_length=sch.window_epochs,
        allowance=sch.allowance,
        program_end=_iso(sch.period_end),
        retention_epochs=(params.retention_first_epoch, params.retention_last_epoch),
        retention_end=_iso(sch.retention_end),
    )


def _integration(
    project: Project,
    cat: Category,
    pc: PeriodCount,
    retention: PeriodCount,
    sch: Schedule,
    params: Params,
    tip: datetime,
    rows: list[Row],
) -> results.IntegrationResult:
    """One integration against its target: rhythm (§7), climb (§8.1) and both periods' counts."""
    integ = project.integrations[cat]
    met = pc.wallet_minimum_met and pc.counted_total >= integ.target_ada * LOVELACE
    rhythm = assess_rhythm(pc.by_epoch(params), integ.target_ada, met, sch, params, tip)
    climbed = payments.climb(pc.counted_total, integ.target_ada, integ.floor_ada, pc.wallet_minimum_met)
    return results.IntegrationResult(
        target_ada=integ.target_ada,
        floor_ada=integ.floor_ada,
        band=params.band(cat, project.award_ada, integ.target_ada),
        measurement_period=_period(pc, tip >= sch.period_end),
        target_reached=met,
        target_reached_epoch=rhythm.target_reached_epoch,
        calibration=Fraction(pc.counted_total, integ.target_ada * LOVELACE),
        rhythm=results.RhythmResult(
            epochs=[
                results.RhythmEpoch(
                    epoch=e, floor_ada=floor, counted_ada=rhythm.fees[e], status=rhythm.status[e]
                )
                for e, floor in rhythm.floors.items()
            ],
            misses=rhythm.misses,
            allowance=sch.allowance,
            misses_beyond_allowance=rhythm.beyond_allowance,
            factor=rhythm.factor,
        ),
        pace=_pace(rhythm, pc.counted_total, integ.target_ada, met, params, tip),
        climb=climbed,
        fraction=rhythm.factor * climbed,
        epochs=_epochs(rows, rhythm, sch, params),
        daily=_days(rows, pc.daily_cap, sch, params),
        retention_period=_period(retention, tip >= sch.retention_end),
        # §5.3: until an external KERI verifier's verdicts are enforced, only the chain was checked
        **(
            {"provisional": not params.identity.enforce_attestation_verification}
            if cat == Category.CIP170
            else {}
        ),
    )


def _retention(
    project: Project,
    window_counted: int,
    floors: int,
    combined: dict,
    counts: dict,
    sch: Schedule,
    params: Params,
    tip: datetime,
) -> results.RetentionResult:
    """§10.1 / §9.5: the window pace and whether the retention period held it (None until it ends).
    combined, counts: the retention period's combined fees and its count per integration."""
    counted = sum(v for _, v in combined.values())
    ceilings = sum(
        (params.ambitious_ceiling_ada(c, project.award_ada) for c in project.integrations), Fraction(0)
    )
    pace = payments.window_pace(window_counted, sch.window_epochs, floors, ceilings, params)
    minimums = all(pc.wallet_minimum_met for pc in counts.values())
    held = payments.retention_met(counted, pace, params) and minimums  # §6.5
    return results.RetentionResult(
        window_pace_ada_per_epoch=pace,
        required_ada_per_epoch=params.retention.pace_share * pace,
        counted_fees_ada=counted,
        average_ada_per_epoch=Fraction(counted, params.retention.epochs),
        wallet_minimums_met=minimums,
        met=held if tip >= sch.retention_end else None,
    )


def count_project(
    project: Project,
    txs: list,
    params: Params,
    tip: datetime,
    others: list | None = None,
    verdicts: dict | None = None,
    network_fees: dict | None = None,
    reencoded_metadata: bool = False,
) -> results.ProjectResult:
    """A project's result, as far as the project has come: `document()` is what gets written."""
    base: dict[str, Any] = dict(
        slug=project.slug,
        name=project.name,
        proposal_id=project.proposal_id,
        findings=project.findings,
        award_ada=project.award_ada,
        data_as_of=_iso(tip),
    )
    if project.delivery is None:
        return results.ProjectResult(**base, status=Status.NOT_DELIVERED)
    sch = build_schedule(project.delivery, params)
    base["schedule"] = _schedule(sch, params)
    if sch.missed_deadline:  # §4.2
        return results.ProjectResult(
            **base, status=Status.DEADLINE_MISSED, adoption_payment_ada=0, kicker_ada=0, bonus_eligible=False
        )

    elig = Engine(project, params, others, verdicts, reencoded_metadata).run(txs)
    seen = [c for c in elig.credits if c.time <= tip]
    start, end = sch.delivery, sch.period_end  # the measurement period: counting starts at delivery (A1.4)

    def count(start, end) -> dict:  # §6.5: every measured period on its own totals
        return {
            cat: count_period(
                [c for c in seen if c.integration == cat and start <= c.time < end],
                integ.wallet_minimum,
                params,
            )
            for cat, integ in project.integrations.items()
        }

    measured, retained = count(start, end), count(sch.retention_start, sch.retention_end)
    window_closed, final = tip >= sch.period_end, tip >= sch.retention_end
    integrations = {
        cat: _integration(
            project,
            cat,
            measured[cat],
            retained[cat],
            sch,
            params,
            tip,
            _rows(cat, txs, elig, measured[cat], start, end, tip),
        )
        for cat in project.integrations
    }
    all_targets = all(i.target_reached for i in integrations.values())
    rhythm_clean = all(i.rhythm.misses_beyond_allowance == 0 for i in integrations.values())
    minimums = all(pc.wallet_minimum_met for pc in measured.values())

    # §8 adoption payment
    fraction = payments.adoption_fraction(
        [(i.target_ada, i.rhythm.factor, i.climb) for i in integrations.values()]
    )
    adoption = payments.adoption_payment(project.award_ada, fraction, params)

    # combined totals (A2.3) for §9.2 and §10
    comb_m, comb_r = _combined(measured), _combined(retained)
    comb_m_total = sum(v for _, v in comb_m.values())
    window_counted = sum(v for t, v in comb_m.values() if params.epoch_of(t) in sch.window_range)
    floors = sum(i.floor_ada for i in project.integrations.values())
    midpoints = sum((params.categories[c].ambitious_midpoint for c in project.integrations), Fraction(0))
    retention = _retention(project, window_counted, floors, comb_r, retained, sch, params, tip)

    # §10 kicker: binary
    kicker_eligible = rhythm_clean and minimums  # §7.2, §6.1
    kicker_at_stake = whole(params.payments.kicker * project.award_ada * LOVELACE)
    kicker = kicker_at_stake if kicker_eligible and retention.met else 0

    # §9.1 bonus eligibility and §9.2 score
    # §9.1 is judged "by window close": no eligibility, and no ranking, before then
    clean = not (project.integrity_finding or project.section_12_finding)
    bonus_eligible = window_closed and all_targets and rhythm_clean and clean
    score = payments.ranking_score(comb_m_total, floors, project.award_ada, midpoints, params)

    if project.section_12_finding:  # §12.1 overrides §8 entirely (§8.3)
        adoption, kicker = 0, 0

    on_track = {i.pace.on_track for i in integrations.values()}
    return results.ProjectResult(
        **base,
        status=Status.FINAL if final else Status.WINDOW_CLOSED if window_closed else Status.IN_PROGRESS,
        integrations=integrations,
        combined=results.Combined(
            counted_fees_ada=comb_m_total,
            window_counted_fees_ada=window_counted,
            counted_twice_ada=sum(pc.counted_total for pc in measured.values()) - comb_m_total,
            floors_ada=floors,
            targets_ada=sum(i.target_ada for i in project.integrations.values()),
            on_track=False if False in on_track else None if None in on_track else True,
        ),
        funnel=_funnel(txs, elig, [c for c in seen if start <= c.time < end], comb_m_total, start, end),
        adoption=results.Adoption(
            fraction=fraction,
            payment_ada=adoption,
            at_stake_ada=params.payments.adoption * project.award_ada * LOVELACE,
        ),
        retention=retention,
        kicker=results.Kicker(eligible=kicker_eligible, payment_ada=kicker, at_stake_ada=kicker_at_stake),
        bonus=results.BonusResult(
            eligible=bonus_eligible, decided=window_closed, ranking_score=score, integrity_record_clean=clean
        ),
        section_12_finding=project.section_12_finding,
        meters=_meters(
            txs,
            elig,
            measured,
            comb_m,
            params,
            _network_share({**comb_m, **comb_r}, network_fees or {}, tip, params),
        ),
        rejections=results.Rejections(
            by_rule=Counter(r.rule for r in elig.rejections),
            transactions=sorted(elig.rejections, key=lambda r: (r.tx, r.integration or "", r.rule)),
        ),
        **({"identity": _identity(elig)} if Category.CIP170 in project.integrations else {}),
    )


def _identity(elig: EligibilityResult) -> results.IdentityResult:
    """Internal: whose KERI logs to ask for, and how many transactions each reason turned down."""
    return results.IdentityResult(
        signers=[results.AttestationSigner(aid=aid, **s) for aid, s in sorted(elig.signers.items())],
        rejected=Counter(r.reason for r in elig.rejections if r.reason),
    )


def _meters(
    txs: list,
    elig: EligibilityResult,
    counts: dict,
    combined: dict,
    params: Params,
    network_share: Fraction | None,
) -> results.Meters:
    """§11.1 meters from the project's own facts, and the network share (8) the caller worked out.
    Context metrics (3) and the origin split (11) need data beyond them and are not computed here."""
    by_day, by_epoch = defaultdict[str, int](int), defaultdict[int, int](int)
    for time, amount in combined.values():
        by_day[time.date().isoformat()] += amount
        by_epoch[params.epoch_of(time)] += amount

    # 9. cohort meter: new versus returning external wallets per epoch
    first_seen: dict[str, int] = {}
    per_epoch: defaultdict[int, set[str]] = defaultdict(set)
    for pc in counts.values():
        for i in pc.items:
            e = params.epoch_of(i.time)
            first_seen[i.wallet] = min(e, first_seen.get(i.wallet, e))  # earliest across integrations
            per_epoch[e].add(i.wallet)
    cohort = {
        e: results.CohortEpoch(
            new=sum(1 for w in ws if first_seen[w] == e), returning=sum(1 for w in ws if first_seen[w] < e)
        )
        for e, ws in per_epoch.items()
    }

    # 7. fee weight
    by_hash = {t.hash: t for t in txs}
    counted = [by_hash[h] for h in combined if h in by_hash]
    per_byte = [Fraction(t.fee, t.size) for t in counted if t.size]
    return results.Meters(
        fee_bill_ada_by_epoch=by_epoch,
        transaction_count=results.TransactionCount(counted=len(combined), gross_tagged=len(elig.tagged)),
        daily_chart_ada=by_day,
        match=results.Match(
            tag_and_identifier=len(elig.tagged & elig.identified),
            tag_only=len(elig.tagged - elig.identified),
            identifier_only=len(elig.identified - elig.tagged),
        ),
        fee_weight=results.FeeWeight(
            median_fee_ada=statistics.median_low(t.fee for t in counted) if counted else None,
            median_lovelace_per_byte=statistics.median_low(per_byte) if per_byte else None,
        ),
        network_share=network_share,
        cohort=cohort,
        team_funded_wallets=len({w for w in elig.funded if not w.startswith("group:")}),
    )


def rank_cohort(projects: list[results.ProjectResult], params: Params) -> results.Cohort:
    """§9: rank the bonus-eligible teams. Eligibility is only ever true once a project's
    measurement period is complete, so an in-progress run ranks nobody."""
    eligible = []
    for r in projects:
        if r.bonus and r.bonus.eligible:
            assert r.retention is not None  # count_project sets the bonus and the retention together
            eligible.append((r.slug, r.award_ada, r.bonus.ranking_score, r.retention.met))
    return results.Cohort(
        funded_cohort_size=params.bonus.funded_cohort_size,
        winner_slots=params.bonus_winner_count(),
        pool_ada=params.bonus.pool_ada,
        eligible=sorted(slug for slug, *_ in eligible),
        winners=payments.rank_bonus(eligible, params),
    )
