"""Leaderboard inputs: the produced-to-counted funnel, pace, the network denominator, the public export."""

import json
from datetime import date, timedelta
from pathlib import Path
from decimal import Decimal as D
from fractions import Fraction

import pytest
import yaml

from catalyst_tx_verifier import cli, leaderboard
from catalyst_tx_verifier.models.base import ConfigError
from catalyst_tx_verifier.models.results import Cohort, Leaderboard, LeaderboardEntry
from catalyst_tx_verifier.money import LOVELACE as A
from catalyst_tx_verifier.phoenix import Funded
from catalyst_tx_verifier.registry import load_project, load_projects
from catalyst_tx_verifier.sources.base import write_facts
from catalyst_tx_verifier.sources.dbsync import DbSyncSource

from helpers import EXAMPLE, FEED, PARAMS, SCRIPT, USDM, entry, epoch_time, out, project, tx
from test_pipeline import count, usage

P = dict(award=100_000, cats={"cip113": 600}, footprint=[entry("script_hash", SCRIPT, "cip113")])


def test_funnel_from_produced_to_counted():
    txs = [
        tx("ext", epoch_time(682), fee=A, inputs=[out("u1", lovelace=5 * A), out(script=SCRIPT)]),
        tx("own", epoch_time(682, 2), fee=A // 2, inputs=[out("team", lovelace=5 * A), out(script=SCRIPT)]),
    ]
    r = count(project(**P), txs, PARAMS, epoch_time(684))
    f = r["funnel"]
    assert (f["produced_fees_ada"], f["transactions"]) == ("1.500000", 2)
    assert f["not_eligible_ada"] == {"§5.2": "0.500000"} and f["eligible_fees_ada"] == "1.000000"
    assert f["counted_fees_ada"] == r["combined"]["counted_fees_ada"]
    assert Fraction(f["discount_and_daily_cap_removed_ada"]) == 1 - Fraction(f["counted_fees_ada"])
    assert [t["fee_ada"] for t in r["rejections"]["transactions"]] == ["0.500000"]


def pace(tip, per_epoch=(70, 80, 90, 110, 120, 130)):
    return count(project(**P), usage(list(per_epoch)), PARAMS, tip)


def test_pace_compares_the_last_full_epoch_with_what_is_still_needed():
    assert (
        pace(epoch_time(682, 50))["integrations"]["cip113"]["pace"]["on_track"] is None
    )  # nothing finished yet
    r = pace(epoch_time(684, 50))
    p = r["integrations"]["cip113"]["pace"]
    assert (p["last_full_epoch"], p["epochs_left"]) == (683, 4)
    counted = Fraction(r["integrations"]["cip113"]["measurement_period"]["counted_fees_ada"])
    assert Fraction(p["needed_ada_per_epoch"]) == (600 - counted) / 4
    assert p["on_track"] is (Fraction(p["last_full_epoch_ada"]) >= Fraction(p["needed_ada_per_epoch"]))
    assert r["combined"]["on_track"] is p["on_track"]
    assert pace(epoch_time(684, 50), (40, 40, 0, 0, 0, 0))["combined"]["on_track"] is False
    assert pace(epoch_time(686, 50), (400, 400, 0, 0, 0, 0))["combined"]["on_track"] is True  # target reached


def test_network_share_over_the_last_complete_days():
    tip = epoch_time(686, 50)
    last = tip.date() - timedelta(days=1)
    fees = {(last - timedelta(days=i)).isoformat(): 1000 * A for i in range(30)}
    r = count(project(**P), usage([70, 80, 90, 110, 120, 130]), PARAMS, tip, network_fees=fees)
    mine = sum(Fraction(v) for d, v in r["meters"]["daily_chart_ada"].items() if d in fees)
    assert Fraction(r["meters"]["network_share"]) == round(mine / 30_000, 8)
    assert count(project(**P), [], PARAMS, tip, network_fees={})["meters"]["network_share"] is None


class DayFees(DbSyncSource):
    def __init__(self):  # no connection
        self.sql = []

    def _q(self, sql, args):
        self.sql.append(args)
        return [(7 * A,)]


def test_dbsync_network_fees_one_bounded_query_per_day():
    src = DayFees()
    first = epoch_time(682).date()
    fees = src.network_fees(first, first + timedelta(days=2))
    assert list(fees.values()) == [7 * A] * 3 and len(src.sql) == 3
    assert all(a["e"] - a["s"] == timedelta(days=1) for a in src.sql)


def funded(proposal_id, award=200_000, status="onboarded", title="A project"):
    return {
        "proposalId": proposal_id,
        "title": title,
        "requestedAmount": award,
        "awardAmount": award,
        "fundingStatus": status,
        "fundingEffectiveAt": 1790000000000,
    }


AWARDS = {
    "example-project": 140_000,
    "second-project": 200_000,
    "third-project": 150_000,
    "fourth-project": 100_000,
    "fifth-project": 120_000,
    "sixth-project": 180_000,
    "seventh-project": 90_000,
    "early-exit": 160_000,
}


def registry(tmp_path) -> Path:
    """Eight projects made from the example, each at its award; early-exit is offboarded."""
    doc = yaml.safe_load(EXAMPLE.read_text())
    for i, (slug, award) in enumerate(AWARDS.items(), 1):
        ints = [
            {
                **d,
                "program_floor_ada": PARAMS.floor_ada(d["category"], award),
                "wallet_minimum": PARAMS.wallets_required(d["category"], award),
            }
            for d in doc["integrations"]
        ]
        (tmp_path / "registry" / slug).mkdir(parents=True, exist_ok=True)
        (tmp_path / "registry" / slug / "project.yaml").write_text(
            yaml.safe_dump(
                {
                    **doc,
                    "slug": slug,
                    "name": slug.replace("-", " ").capitalize(),
                    "award_ada": award,
                    "integrations": ints,
                    "catalyst": {"proposal_id": f"00000000-0000-4000-8000-{i:012d}"},
                }
            )
        )
    return tmp_path / "registry"


def registry_cohort(tmp_path, **changes) -> list[dict]:
    """The test registry as the platform would list it."""
    projects = load_projects(registry(tmp_path), PARAMS).values()
    return [
        {
            **funded(
                p.proposal_id, p.award_ada, "offboarded" if p.slug == "early-exit" else "onboarded", p.name
            ),
            **changes.get(p.slug, {}),
        }
        for p in projects
    ]


def export(tmp_path, cohort, network_fees=None) -> int:
    tip = {"time": "2027-02-10T12:00:00Z", "block_no": 1, "hash": "00"}
    write_facts(tmp_path / "facts.json", "test", tip, {}, network_fees=network_fees)
    (tmp_path / "cohort.json").write_text(json.dumps(cohort))
    projects = ["--projects", str(registry(tmp_path))]
    assert (
        cli.main(
            [*projects, "count", "--facts", str(tmp_path / "facts.json"), "--out", str(tmp_path / "out")]
        )
        == 0
    )
    return cli.main(
        [
            *projects,
            "export",
            "--results",
            str(tmp_path / "out"),
            "--cohort",
            str(tmp_path / "cohort.json"),
            "--out",
            str(tmp_path / "lb.json"),
        ]
    )


def test_export_keeps_public_fields_only(tmp_path):
    last = date(2027, 2, 9)  # the day before the tip
    fees = {(last - timedelta(days=i)).isoformat(): 500 * A for i in range(400)}
    assert export(tmp_path, registry_cohort(tmp_path), fees) == 0
    doc = json.loads((tmp_path / "lb.json").read_text())
    assert doc["schema"] == 1 and doc["data_as_of"] == "2027-02-10T12:00:00Z"
    assert doc["network_denominator"]["average_daily_fees_ada"] == "500.000000"
    assert doc["network_denominator"]["context_average_daily_fees_ada"] == {
        "90": "500.000000",
        "365": "500.000000",
    }
    assert doc["bonus"]["pool_ada"] == "400000.000000" and len(doc["provenance"]["cohort_sha256"]) == 64
    text = (tmp_path / "lb.json").read_text()
    assert (
        "rejections" not in text and "section_12_finding" not in text and "integrity_record_clean" not in text
    )
    assert all(p["provisional"] and p["proposal_id"] and p["findings"] == [] for p in doc["projects"])


def test_export_lists_exactly_the_cohort(tmp_path, caplog):
    gone = "f0000000-0000-4000-8000-000000000099"  # offboarded before it had a registry entry
    cohort = [c for c in registry_cohort(tmp_path) if c["title"] != "Example project"]
    assert export(tmp_path, [funded(gone, 90_000, "offboarded", "Left early"), *cohort]) == 0
    projects = json.loads((tmp_path / "lb.json").read_text())["projects"]
    assert [p["rank"] for p in projects] == [1, 2, 3, 4, 5, 6, None, None]  # the offboarded take no rank
    assert [p["slug"] for p in projects[6:]] == ["early-exit", gone]
    assert "example-project" not in [p["slug"] for p in projects]
    assert "example-project: counted but not in the cohort" in caplog.text
    left = projects[7]
    assert (left["name"], left["proposal_id"], left["award_ada"]) == ("Left early", gone, "90000.000000")
    assert left["status"] == "milestone-1-not-delivered"
    # no Milestone 1 yet: 0 transactions, not a missing figure
    assert all(
        p["funnel"]["transactions"] == 0 and p["meters"]["transaction_count"]["counted"] == 0
        for p in projects
    )


def test_export_stops_on_a_cohort_it_cannot_follow(tmp_path, capsys):
    assert export(tmp_path, registry_cohort(tmp_path, **{"second-project": {"awardAmount": 150_000}})) == 1
    assert (
        "second-project: the cohort's award is 150000 ADA, the registry's 200000" in capsys.readouterr().err
    )
    # an offboarded project with a registry entry too: floors and payments follow the registry
    assert export(tmp_path, registry_cohort(tmp_path, **{"early-exit": {"awardAmount": 0}})) == 1
    assert "early-exit: the cohort's award is 0 ADA" in capsys.readouterr().err
    assert export(tmp_path, [*registry_cohort(tmp_path), funded("0000-unknown")]) == 1
    assert "onboarded but has no counted project" in capsys.readouterr().err
    assert export(tmp_path, {"data": []}) == 1 and "no list of funded projects" in capsys.readouterr().err
    assert (
        export(tmp_path, [funded("a", status="paused")]) == 1 and "fundingStatus" in capsys.readouterr().err
    )


def test_export_refuses_a_file_over_the_size_the_platform_takes(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(leaderboard, "MAX_BYTES", 1000)
    assert export(tmp_path, registry_cohort(tmp_path)) == 1 and not (tmp_path / "lb.json").exists()
    assert "the file is over 1000 bytes" in capsys.readouterr().err


def test_entries_need_usable_slugs_and_one_project_per_proposal():
    bonus = Cohort(funded_cohort_size=1, winner_slots=1, pool_ada=400_000, eligible=[], winners=[])
    r = count(project(**P), [], PARAMS, epoch_time(700))
    for slug in ("Demo", "a_b", "-a", "a--b", "a" * 101):
        with pytest.raises(ConfigError, match="not usable in a public address"):
            leaderboard.entries(
                [Funded.model_validate(funded("p1", 100_000))],
                [{**r, "slug": slug, "proposal_id": "p1"}],
                bonus,
                r["data_as_of"],
            )
    two = [{**r, "slug": s, "proposal_id": "p1"} for s in ("one", "two")]
    with pytest.raises(ConfigError, match="one and two carry the same proposal id"):
        leaderboard.entries([Funded.model_validate(funded("p1", 100_000))], two, bonus, r["data_as_of"])


def test_the_last_look_for_wallet_identifiers():
    h = "0123456789abcdef"
    for text in (
        "stake1uyg3zyg3zyg3zyg3zyg3zyg3zyg3zyg3zyg3zyg3zyg3zygppv7wd",
        "by_addr1qx2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jh",
        "ADDR_TEST1QX2FXV2UMYHTTKXYXP8X0DLPDT3K6CWNG5PXJ3JH",
        "stake_vkh1qx2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jh",
        "a:Ae2tdPwUPEZFSi1cTyL1ZL6bgixhc2vSy5heg6Zg9uP7PpumkAJ82Qprt8b",
        (h * 4)[:56],
        (h * 4)[:58].upper(),
        (h * 8)[:114],
    ):
        assert leaderboard.WALLET_ID.search(f'"x": "{text}"'), text
    for text in (
        (h * 4)[:64],
        (h * 4)[:40],
        "00000000-0000-4000-8000-000000000001",
        "example-project",
        "data:value",
    ):
        assert not leaderboard.WALLET_ID.search(f'"x": "{text}"'), text


def test_an_offboarded_project_cannot_hold_a_bonus_rank():  # it keeps its numbers, never a rank
    r = count(project(**P), usage([70, 80, 90, 110, 120, 130]), PARAMS, epoch_time(700), [])
    r["proposal_id"] = "p1"
    bonus = Cohort(funded_cohort_size=1, winner_slots=1, pool_ada=400_000, eligible=[], winners=[])
    cohort = [Funded.model_validate(funded("p1", 100_000, "offboarded"))]
    entry = leaderboard.entries(cohort, [r], bonus, r["data_as_of"])[0].document(public=True)
    assert (
        entry["rank"] is None and entry["combined"]["counted_fees_ada"] == r["combined"]["counted_fees_ada"]
    )
    assert leaderboard.problems(entry) == []
    with pytest.raises(ConfigError, match="bonus-eligible but not onboarded"):
        leaderboard.entries(cohort, [r], bonus.model_copy(update={"eligible": ["demo"]}), r["data_as_of"])


def test_export_refuses_a_file_that_does_not_add_up(tmp_path):
    r = count(project(**P), usage([70, 80, 90, 110, 120, 130]), PARAMS, epoch_time(700))
    assert leaderboard.problems(r) == []
    broken = json.loads(json.dumps(r))
    broken["integrations"]["cip113"]["epochs"][3]["counted_ada"] = "1.000000"
    broken["integrations"]["cip113"]["daily"][0]["produced_ada"] = "1.000000"  # not part of a check
    broken["combined"]["counted_twice_ada"] = "0.000001"
    assert leaderboard.problems(broken) == [
        "demo cip113: epoch 683: eligible - discount - daily cap is not counted",
        "demo cip113: the epochs do not add up to the measurement period's counted fees",
        "demo cip113: the window epochs differ from the rhythm's",
        "demo: the integrations' counted fees, less those counted twice, are not the combined total",
    ]
    board = Leaderboard.model_validate(
        {
            "schema": 1,
            "data_as_of": r["data_as_of"],
            "tip": {},
            "network_denominator": None,
            "provenance": {
                "tool_version": "",
                "code_sha": "",
                "params_version": "",
                "params_sha256": "",
                "facts_sha256": "",
                "tip": {},
                "enforce_attestation_verification": False,
            },
            "bonus": {
                "funded_cohort_size": 1,
                "winner_slots": 1,
                "pool_ada": 1,
                "eligible": [],
                "winners": [],
            },
            "projects": [
                {
                    **r,
                    "name": "paid by stake1uyg3zyg3zyg3zyg3zyg3zyg3zyg3zyg3zyg3zyg3zyg3zygppv7wd",
                    "provisional": True,
                    "rank": 1,
                }
            ],
        }
    )
    with pytest.raises(ConfigError, match="a wallet identifier in the public file"):
        leaderboard.write(tmp_path / "lb.json", board)
    assert not (tmp_path / "lb.json").exists()


def test_the_leaderboard_carries_no_wallet_ids():
    r = count(project(**P), usage([70, 80, 90]), PARAMS, epoch_time(685))
    assert '"wallet"' in json.dumps(r)
    public = json.dumps(
        LeaderboardEntry.model_validate({**r, "provisional": True, "rank": 1}).document(public=True)
    )
    assert '"wallet"' not in public and "rejections" not in public


def test_export_needs_a_full_count(tmp_path, capsys):
    (tmp_path / "cohort.json").write_text("[]")
    assert (
        cli.main(
            [
                "export",
                "--results",
                str(tmp_path),
                "--cohort",
                str(tmp_path / "cohort.json"),
                "--out",
                str(tmp_path / "lb.json"),
            ]
        )
        == 1
    )
    assert "full count" in capsys.readouterr().err


def test_ruling_findings_are_published_links(tmp_path):
    rulings = tmp_path / "rulings"
    rulings.mkdir()
    (rulings / "example-project.yaml").write_text(
        'slug: example-project\nfindings: ["https://example.org/findings/1"]\n'
    )
    assert load_project(EXAMPLE, PARAMS, rulings).findings == ["https://example.org/findings/1"]
    (rulings / "example-project.yaml").write_text('slug: example-project\nfindings: ["internal note"]\n')
    with pytest.raises(ConfigError, match="published findings"):
        load_project(EXAMPLE, PARAMS, rulings)


def test_whole_ada_amounts_are_written_as_strings():
    r = count(project(**P), usage([70, 80, 90]), PARAMS, epoch_time(685))
    i, c = r["integrations"]["cip113"], r["combined"]
    assert (r["award_ada"], i["target_ada"], i["floor_ada"]) == ("100000.000000", "600.000000", "141.000000")
    assert (c["targets_ada"], c["floors_ada"]) == ("600.000000", "141.000000")
    back = LeaderboardEntry.model_validate({**r, "provisional": True, "rank": 1})  # read back as whole ADA
    assert back.award_ada == 100_000 and back.document()["award_ada"] == "100000.000000"


def spend(name, when, wallet, ada_fee):
    return tx(
        name, when, fee=ada_fee * A, inputs=[out(wallet, lovelace=(ada_fee + 2) * A), out(script=SCRIPT)]
    )


def test_breakdown_by_epoch_and_day_adds_up_to_the_lovelace():  # §6.2, §6.3 attributed to each fee
    txs = (
        usage([70, 80, 90, 110, 120, 130])
        + [
            spend(f"whale{e}", epoch_time(e, 30), "whale", 120) for e in range(682, 688)
        ]  # beyond 35%: discounted
        + [
            spend(f"rush{i}", epoch_time(685, 60), f"r{i}", 97) for i in range(4)
        ]  # one day beyond 20%: capped
        + [
            spend("ramp", epoch_time(681), "w1", 3),
            spend("own", epoch_time(683), "team", 5),
            spend("late", epoch_time(682) - timedelta(hours=2), "w2", 1),
        ]
    )  # 2027-01-24 19:44:51, epoch 681
    r = count(project(**P), txs, PARAMS, epoch_time(700))
    i = r["integrations"]["cip113"]
    period, epochs, days = i["measurement_period"], i["epochs"], i["daily"]
    assert [(e["epoch"], e["phase"]) for e in epochs] == [(680, "entry"), (681, "entry")] + [
        (e, "window") for e in range(682, 688)
    ]
    assert (epochs[0]["starts_at"], epochs[0]["ends_at"]) == ("2027-01-14T21:44:51Z", "2027-01-19T21:44:51Z")
    assert all(e["floor_ada"] is None and e["status"] is None for e in epochs[:2])
    assert [{k: e[k] for k in ("epoch", "floor_ada", "counted_ada", "status")} for e in epochs[2:]] == i[
        "rhythm"
    ]["epochs"]
    for row in epochs + days:
        assert D(row["eligible_ada"]) - D(row["discount_removed_ada"]) - D(row["daily_cap_removed_ada"]) == D(
            row["counted_ada"]
        )
    for e in epochs:
        assert D(e["produced_ada"]) - sum(map(D, e["not_eligible_ada"].values())) == D(e["eligible_ada"])
    for rows in (epochs, days):
        assert sum(D(x["counted_ada"]) for x in rows) == D(period["counted_fees_ada"])
        assert sum(D(x["eligible_ada"]) for x in rows) == D(period["eligible_fees_ada"])
        assert (
            sum(D(x["discount_removed_ada"]) for x in rows) > 0
            and sum(D(x["daily_cap_removed_ada"]) for x in rows) > 0
        )
    assert sum(e["transactions_counted"] for e in epochs) == period["transactions"]
    assert sum(e["transactions_produced"] for e in epochs) == r["funnel"]["transactions"]
    assert epochs[3]["not_eligible_ada"] == {"§5.2": "5.000000"} and epochs[1]["transactions_produced"] == 2
    capped = [d for d in days if D(d["daily_cap_removed_ada"])]
    assert capped and all(d["counted_ada"] == d["daily_cap_ada"] for d in capped)
    assert {d["date"]: d["daily_cap_removed_ada"] for d in capped} == period["daily_cap_removed_ada"]
    # §1.1: a day spanning two epochs names the one running at 00:00 UTC
    boundary = [d for d in days if d["date"] == "2027-01-24"][0]
    assert boundary["epoch"] == 681 and D(boundary["produced_ada"]) > D(
        epochs[1]["produced_ada"]
    )  # holds 682's first hours


def test_breakdown_leaves_epochs_not_started_at_zero():
    r = count(project(**P), usage([70, 80, 90, 110, 120, 130]), PARAMS, epoch_time(683, 50))
    later = r["integrations"]["cip113"]["epochs"][4:]
    assert [e["status"] for e in later] == ["pending"] * 4
    assert all(
        (e["produced_ada"], e["counted_ada"], e["transactions_produced"]) == ("0.000000", "0.000000", 0)
        for e in later
    )


def test_a_fee_counted_under_two_integrations_is_named_in_the_combined_total():  # A2.3
    p = project(
        award=150_000,
        cats={"oracles": 500, "stablecoins": 500},
        footprint=[
            entry("script_hash", SCRIPT),
            entry("script_hash", FEED, "oracles", role="feed"),
            entry("asset_policy", USDM, "stablecoins", role="filter"),
        ],
    )
    both = dict(scripts=[FEED], outputs=[out("merchant", lovelace=1_000_000, assets={USDM: {"55": 1}})])
    r = count(
        p,
        usage([90] * 6, wallets=40, extra=both)
        + usage([10] * 6, wallets=40, name="o", extra=dict(scripts=[FEED])),
        PARAMS,
        epoch_time(700),
    )
    each = sum(D(i["measurement_period"]["counted_fees_ada"]) for i in r["integrations"].values())
    assert r["combined"]["counted_twice_ada"] == "540.000000"
    assert each - D(r["combined"]["counted_twice_ada"]) == D(r["combined"]["counted_fees_ada"]) == 600
    assert (
        r["integrations"]["stablecoins"]["epochs"][2]["transactions_produced"] == 40
    )  # the oracle-only ones are not its own
