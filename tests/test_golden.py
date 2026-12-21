"""The golden scenario (tests/golden/scenario.py) end to end: `count`, then `export`, compared byte
for byte with tests/golden/expected/. Any change to a figure, a field or the file layout shows as a
failing diff here.

When a change is meant, regenerate the files and review their diff before committing it:

    UPDATE_GOLDEN=1 uv run pytest tests/test_golden.py
"""

import json
import os
import random
from decimal import Decimal
from pathlib import Path

import pytest

from catalyst_tx_verifier import cli
from catalyst_tx_verifier.sources.base import read_facts, write_facts

from golden import scenario

EXPECTED = Path(__file__).parent / "golden" / "expected"
UPDATE = os.environ.get("UPDATE_GOLDEN") == "1"


@pytest.fixture(autouse=True)
def pinned(monkeypatch):
    """The manifest names the version and the commit that ran: fixed, so only the counting differs."""
    monkeypatch.setattr(cli, "_code_sha", lambda: "0" * 40)
    monkeypatch.setattr(cli, "__version__", "golden")


def run(folder: Path, facts: Path | None = None) -> dict[str, str]:
    """The scenario's files in `folder`, counted and exported: {file name: text}."""
    paths = scenario.write(folder)
    registry = ["--projects", str(paths["projects"]), "--rulings", str(paths["rulings"])]
    out, board = folder / "out", folder / "leaderboard.json"
    assert cli.main([*registry, "count", "--facts", str(facts or paths["facts"]), "--out", str(out)]) == 0
    export = ["export", "--results", str(out), "--cohort", str(paths["cohort"]), "--out", str(board)]
    assert cli.main([*registry, *export]) == 0
    files = {f.name: f.read_text(encoding="utf-8") for f in sorted(out.iterdir())}
    return {**files, board.name: board.read_text(encoding="utf-8")}


def test_the_golden_scenario_counts_and_exports_as_recorded(tmp_path):
    files = run(tmp_path)
    if UPDATE:
        for old in EXPECTED.glob("*.json"):
            old.unlink()
        EXPECTED.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (EXPECTED / name).write_text(text, encoding="utf-8")
    recorded = {f.name: f.read_text(encoding="utf-8") for f in sorted(EXPECTED.glob("*.json"))}
    assert sorted(files) == sorted(recorded)
    for name, text in files.items():
        assert text == recorded[name], f"{name} differs from tests/golden/expected/{name}"


def test_the_same_facts_in_another_order_give_the_same_files(tmp_path):
    first = run(tmp_path / "first")
    projects, _, tip, digest, fees, _ = read_facts(tmp_path / "first" / "facts.json")
    for i, txs in enumerate(projects.values()):
        random.Random(i).shuffle(txs)
    shuffled = tmp_path / "shuffled.json"
    write_facts(shuffled, "golden", tip, projects, network="mainnet", network_fees=fees)
    again = run(tmp_path / "again", facts=shuffled)
    other = read_facts(shuffled)[3]
    assert digest != other  # another file, so another hash in the manifests; nothing else differs (§6.4)
    assert {n: t.replace(other, digest) for n, t in again.items()} == first


def test_the_scenario_reaches_the_rules_it_is_written_for():
    """The recorded results still show what each project is there for (see scenario.py)."""
    doc = {
        slug: json.loads((EXPECTED / f"{slug}.json").read_text()) for slug in ("steady", "bumpy", "twofold")
    }
    steady, bumpy, twofold = doc["steady"], doc["bumpy"], doc["twofold"]
    assert steady["funnel"]["not_eligible_ada"] == {"§5.2": "9.000000"}
    assert steady["kicker"]["payment_ada"] == "10000.000000" and steady["bonus"]["eligible"]

    period = bumpy["integrations"]["cip113"]["measurement_period"]
    assert Decimal(period["after_concentration_discount_ada"]) < Decimal(period["eligible_fees_ada"])  # §6.2
    assert period["daily_cap_removed_ada"]  # §6.3
    rhythm = bumpy["integrations"]["cip113"]["rhythm"]
    assert rhythm["misses_beyond_allowance"] == 1 and rhythm["factor"] == "0.850000"  # §7.2
    assert set(bumpy["funnel"]["not_eligible_ada"]) == {"§11.3", "A7.2"}
    assert bumpy["findings"] == ["https://example.org/findings/bumpy-1"] and not bumpy["bonus"]["eligible"]

    counted = {c: i["measurement_period"]["counted_fees_ada"] for c, i in twofold["integrations"].items()}
    assert counted == {"cip113": "522.000000", "stablecoins": "450.000000"}
    assert twofold["combined"]["counted_fees_ada"] == "522.000000"  # A2.3: the shared fees once
    board = json.loads((EXPECTED / "leaderboard.json").read_text())
    winners = {w["slug"]: w for w in board["bonus"]["winners"]}
    assert set(winners) == {"steady", "twofold"} and not winners["twofold"]["retention_met"]  # §9.5
    assert [p["rank"] for p in board["projects"]] == [1, 2, 3, None]  # the project that left: unranked
