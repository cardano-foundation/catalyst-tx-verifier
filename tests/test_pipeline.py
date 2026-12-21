"""End to end: facts -> result, through the facts file and the CLI."""

import json
import logging
import re
import subprocess
from datetime import datetime, timedelta, timezone

from catalyst_tx_verifier import cli
from catalyst_tx_verifier.models.base import parse_time
from catalyst_tx_verifier.money import LOVELACE
from catalyst_tx_verifier.pipeline import count_project, rank_cohort
from catalyst_tx_verifier.registry import load_projects
from catalyst_tx_verifier.sources.base import ChainSource, extract, read_facts, write_facts

from helpers import PARAMS, ROOT, SCRIPT, USDM, FEED, entry, epoch_time, out, project, tx

A = LOVELACE
END = PARAMS.epoch_end(699)


def count(*args, **kwargs) -> dict:
    """A project's result as it is written."""
    return count_project(*args, **kwargs).document()


def usage(per_epoch, wallets=25, epochs=range(682, 688), extra=None, name="u"):
    """per_epoch ADA of fees in each epoch, spread over `wallets` wallets and all five days."""
    txs = []
    for e, total in zip(epochs, per_epoch):
        n = wallets
        for i in range(n):
            txs.append(
                tx(
                    f"{name}{e}-{i}",
                    epoch_time(e, 1 + (i % 5) * 24 + i % 7),
                    fee=total * A // n,
                    inputs=[out(f"w{i}", lovelace=total * A // n + 2 * A), out(script=SCRIPT)],
                    **(extra or {}),
                )
            )
    return txs


def test_target_reached_then_pace_held():
    p = project(award=100_000, cats={"cip113": 600}, footprint=[entry("script_hash", SCRIPT, "cip113")])
    txs = usage([70, 80, 90, 110, 120, 130]) + usage([60] * 12, epochs=range(688, 700), name="k")
    result = count_project(p, txs, PARAMS, END)
    r = result.document()
    i = r["integrations"]["cip113"]
    assert r["status"] == "final" and i["target_reached"] and i["rhythm"]["misses"] == []
    assert r["adoption"]["payment_ada"] == "40000.000000"
    assert r["retention"]["window_pace_ada_per_epoch"] == "100.000000" and r["retention"]["met"]
    assert r["kicker"]["payment_ada"] == "20000.000000" and r["bonus"]["eligible"]
    cohort = rank_cohort([result], PARAMS).document()
    assert cohort["winners"][0]["bonus_ada"] == "50000.000000"
    assert cohort["winners"][0]["paid_after_retention_ada"] == "20000.000000"
    assert json.dumps(r, sort_keys=True) == json.dumps(
        count(p, list(reversed(txs)), PARAMS, END), sort_keys=True
    )  # §6.4 deterministic


def test_wallet_minimum_and_broken_rhythm():  # §6.1, §7.2, §8.2 scenario C
    p = project(award=100_000, cats={"cip113": 600}, footprint=[entry("script_hash", SCRIPT, "cip113")])
    few = count(p, usage([100] * 6, wallets=10), PARAMS, END)
    assert not few["integrations"]["cip113"]["measurement_period"]["wallet_minimum_met"]
    assert few["adoption"]["payment_ada"] == "0.000000" and not few["kicker"]["eligible"]
    c = count(
        p, usage([0, 0, 120, 120, 120, 120]) + usage([60] * 12, epochs=range(688, 700), name="k"), PARAMS, END
    )
    assert c["integrations"]["cip113"]["rhythm"]["misses_beyond_allowance"] == 1
    # 40,000 x 0.85 x (480 - 141) / (600 - 141): the cip113 floor at 100k is 141
    assert c["adoption"]["payment_ada"] == "25111.111111"
    assert c["kicker"]["payment_ada"] == "0.000000" and not c["bonus"]["eligible"]


def test_in_progress_run_leaves_open_epochs_pending():
    p = project(award=100_000, cats={"cip113": 600}, footprint=[entry("script_hash", SCRIPT, "cip113")])
    r = count(p, usage([70, 80, 90, 110, 120, 130]), PARAMS, epoch_time(684, 50))
    states = [e["status"] for e in r["integrations"]["cip113"]["rhythm"]["epochs"]]
    assert r["status"] == "in-progress" and states == [
        "met",
        "met",
        "pending",
        "pending",
        "pending",
        "pending",
    ]
    assert r["retention"]["met"] is None


def test_one_transaction_two_integrations_counts_once_combined():  # A2.3, §5.4
    usd = {USDM: {"55": 1}}
    p = project(
        award=150_000,
        cats={"oracles": 500, "stablecoins": 500},
        footprint=[
            entry("script_hash", SCRIPT),
            entry("script_hash", FEED, "oracles", role="feed"),
            entry("asset_policy", USDM, "stablecoins", role="filter"),
        ],
    )
    both = dict(scripts=[FEED], outputs=[out("merchant", lovelace=1_000_000, assets=usd)])
    r = count(p, usage([90] * 6, wallets=40, extra=both), PARAMS, END)
    o, s = r["integrations"]["oracles"], r["integrations"]["stablecoins"]
    assert (
        o["measurement_period"]["counted_fees_ada"]
        == s["measurement_period"]["counted_fees_ada"]
        == "540.000000"
    )
    assert r["combined"]["counted_fees_ada"] == "540.000000"
    assert o["target_reached"] and s["target_reached"] and r["adoption"]["fraction"] == "1.000000"


def test_cohort_meter_first_epoch_is_project_wide():  # §11.1.9
    # "late" first counts under stablecoins in 682, under oracles (the first integration) only in 683
    p = project(
        award=150_000,
        cats={"oracles": 500, "stablecoins": 500},
        footprint=[
            entry("script_hash", SCRIPT),
            entry("script_hash", FEED, "oracles", role="feed"),
            entry("asset_policy", USDM, "stablecoins", role="filter"),
        ],
    )
    stable = dict(outputs=[out("merchant", lovelace=1_000_000, assets={USDM: {"55": 1}})])
    txs = [
        tx("s682", epoch_time(682), inputs=[out("late"), out(script=SCRIPT)], **stable),
        tx("o683", epoch_time(683), inputs=[out("late"), out(script=SCRIPT)], scripts=[FEED]),
    ]
    cohort = count(p, txs, PARAMS, END)["meters"]["cohort"]
    assert cohort == {"682": {"new": 1, "returning": 0}, "683": {"new": 0, "returning": 1}}


def test_section_12_finding_forfeits():  # §12.1, §8.3
    p = project(
        award=100_000,
        cats={"cip113": 600},
        footprint=[entry("script_hash", SCRIPT, "cip113")],
        section_12_finding=True,
    )
    r = count(p, usage([100] * 6) + usage([60] * 12, epochs=range(688, 700), name="k"), PARAMS, END)
    assert r["adoption"]["payment_ada"] == "0.000000" and r["kicker"]["payment_ada"] == "0.000000"
    assert not r["bonus"]["eligible"]


def test_example_registry_loads_and_matches_the_standard():
    projects = load_projects(ROOT / "projects", PARAMS, ROOT / "rulings")
    assert list(projects) == ["example-project"]
    assert projects["example-project"].integrations["stablecoins"].floor_ada == 301
    assert all(len(p.own) >= 1 for p in projects.values())


def test_facts_file_round_trip_and_cli(tmp_path, capsys):
    txs = usage([100] * 6)
    write_facts(
        tmp_path / "facts.json",
        "test",
        {"time": "2027-04-25T00:00:00Z", "block_no": 1, "hash": "00"},
        {"demo": txs},
    )
    facts, tip, _, digest, _, source = read_facts(tmp_path / "facts.json")
    assert source == "test"
    assert [t.model_dump() for t in facts["demo"]] == [t.model_dump() for t in txs]
    assert cli.main(["validate"]) == 0
    assert cli.main(["count", "--facts", str(tmp_path / "facts.json"), "--out", str(tmp_path / "out")]) == 0
    doc = json.loads((tmp_path / "out" / "example-project.json").read_text())
    assert doc["status"] == "milestone-1-not-delivered" and doc["manifest"]["facts_sha256"] == digest
    assert cli.main(["schedule", "--project", "example-project", "--delivery", "2026-12-01"]) == 0
    assert "window epochs 673-687 (15), allowance 2" in capsys.readouterr().out


def test_a_deeply_nested_datum_does_not_stop_the_extraction(tmp_path):
    datum = 0
    for _ in range(200):
        datum = {"fields": [datum]}
    t = tx("deep", epoch_time(682), outputs=[out("w", datum=datum)], metadata={"1": datum})
    write_facts(tmp_path / "f.json", "test", {"time": "2027-04-25T00:00:00Z"}, {"demo": [t]})
    assert read_facts(tmp_path / "f.json")[0]["demo"] == [t]


def test_write_facts_creates_missing_parent_dirs(tmp_path):
    path = tmp_path / "nested" / "out" / "facts.json"
    write_facts(path, "test", {"time": "2027-04-25T00:00:00Z", "block_no": 1, "hash": "00"}, {})
    assert path.is_file()


def test_the_commit_comes_from_the_image_stamp_when_there_is_one(tmp_path, monkeypatch):
    stamp, built = tmp_path / "COMMIT", "b0" * 20
    monkeypatch.setattr(cli, "STAMP", stamp)
    monkeypatch.setenv("PATH", str(tmp_path))  # no git, as in the image
    assert cli._code_sha() == "unknown"
    for text, sha in (
        (built + "\n", built),
        (built + "-dirty", built + "-dirty"),
        ("", "unknown"),
        ("main", "unknown"),
    ):
        stamp.write_text(text)
        assert cli._code_sha() == sha


def test_git_wins_over_a_stray_stamp_in_a_checkout(tmp_path, monkeypatch):
    for var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):  # set when the suite runs from a git hook
        monkeypatch.delenv(var, raising=False)

    def git(*args):
        return subprocess.run(
            ["git", "-C", tmp_path, *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q")
    git(
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-q",
        "--no-verify",
        "--allow-empty",
        "-m",
        "x",
    )
    stamp = tmp_path / "catalyst_tx_verifier" / "COMMIT"
    stamp.parent.mkdir()
    stamp.write_text("b0" * 20 + "\n")
    monkeypatch.setattr(cli, "STAMP", stamp)
    monkeypatch.setattr(cli, "TOOL", tmp_path)
    assert cli._code_sha() == git("rev-parse", "HEAD") + "-dirty"  # the stray file shows as an edit, unused


def test_progress_flag_is_off_by_default(capsys):
    log = logging.getLogger("catalyst_tx_verifier.sources.base")

    cli.configure_logging()
    log.info("silent")
    assert capsys.readouterr().out == ""
    cli.configure_logging(progress=True, fmt="text")
    log.info("loud", extra={"event": "test"})
    assert capsys.readouterr().out == "loud\n"
    cli.configure_logging(progress=True, fmt="json")
    log.info("json-line", extra={"event": "test_event", "chunk": 2, "chunks": 5, "absent": None})
    line = capsys.readouterr().out.strip()
    doc = json.loads(line)
    assert doc["msg"] == "json-line" and doc["event"] == "test_event"
    assert doc["service"] == "catalyst-tx-verifier" and doc["chunk"] == 2
    assert (
        sorted(doc) == ["chunk", "chunks", "event", "level", "msg", "service", "ts"]
        and doc["level"] == "info"
    )
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", doc["ts"])
    cli.configure_logging()


DEC_1 = datetime(2026, 12, 1, tzinfo=timezone.utc)


class Ended(ChainSource):
    name = "fake"

    def __init__(self, txs=()):
        self.ends, self.txs = [], list(txs)

    def tip(self):
        return {"block_no": 200, "hash": "bb", "time": "2027-01-20T00:00:00Z"}

    def block(self, block_no):
        return {"block_no": block_no, "hash": "aa", "time": "2027-01-10T00:00:00Z"}

    def discover(self, sel, start, end):
        self.ends.append(end)
        return {t.hash for t in self.txs}  # like Yaci's script and label listings: every one, whenever

    def fetch(self, hashes, sel):
        return [t for t in self.txs if t.hash in hashes]


def test_extract_until_ends_at_that_block_not_the_tip(tmp_path, monkeypatch):
    source = Ended()
    monkeypatch.setattr(cli, "_source", lambda *_: source)
    monkeypatch.setattr(cli, "_load", lambda ctx: (PARAMS, {"demo": project(delivery=DEC_1)}))
    facts = tmp_path / "facts.json"
    run = ["extract", "--source", "dbsync", "--out", str(facts)]
    assert cli.main([*run, "--until", "100"]) == 0
    assert json.loads(facts.read_text())["tip"] == source.block(100)
    assert source.ends == [parse_time("2027-01-10T00:00:01Z")]  # the block itself is included
    assert cli.main(run) == 0 and json.loads(facts.read_text())["tip"] == source.tip()


def test_extract_drops_what_a_backend_lists_past_the_end():
    until = datetime(2027, 1, 10, tzinfo=timezone.utc)
    last, later = tx("last", until), tx("later", until + timedelta(seconds=1))
    assert extract(Ended([later, last]), project(delivery=DEC_1), PARAMS, until) == [last]


def test_cli_rejects_bad_arguments(tmp_path, capsys):
    assert cli.main(["extract", "--source", "csv", "--out", str(tmp_path / "f.json")]) == 2
    assert (
        cli.main(
            ["extract", "--source", "dbsync", "--statement-timeout", "0", "--out", str(tmp_path / "f.json")]
        )
        == 2
    )
    assert (
        cli.main(["extract", "--source", "dbsync", "--until", "-1", "--out", str(tmp_path / "f.json")]) == 2
    )
    assert cli.main(["count"]) == 2
    assert cli.main(["count", "--facts", str(tmp_path / "missing.json")]) == 2
    assert cli.main(["schedule", "--project", "example-project", "--delivery", "tomorrow"]) == 2
    assert cli.main(["schedule", "--project", "nobody", "--delivery", "2026-12-01"]) == 1
    assert capsys.readouterr().err.endswith("error: unknown project 'nobody'\n")


def test_no_bonus_eligibility_or_winners_before_window_close():  # §9.1
    p = project(award=100_000, cats={"cip113": 600}, footprint=[entry("script_hash", SCRIPT, "cip113")])
    r = count_project(p, usage([400, 400, 0, 0, 0, 0]), PARAMS, epoch_time(684, 50))
    assert r.integrations["cip113"].target_reached
    assert (r.bonus.eligible, r.bonus.decided) == (False, False)
    assert rank_cohort([r], PARAMS).winners == []


def test_a_result_leaves_out_what_it_did_not_reach():
    r = count(project(delivery=None), [], PARAMS, END)
    assert set(r) == {"slug", "name", "proposal_id", "findings", "award_ada", "data_as_of", "status"}
    assert (
        r["proposal_id"] is None and r["status"] == "milestone-1-not-delivered"
    )  # empty is null, unreached is absent
    late = count(project(delivery=PARAMS.epoch_start(685)), [], PARAMS, END)
    assert late["status"] == "milestone-1-deadline-missed" and late["bonus_eligible"] is False
    assert "integrations" not in late and "schedule" in late
