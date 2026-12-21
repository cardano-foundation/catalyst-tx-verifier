"""The command line's own checks: what each command refuses, and what it prints when the
registry says something unusual."""

import json
import subprocess

import yaml

from catalyst_tx_verifier import cli
from catalyst_tx_verifier.sources.base import write_facts

from helpers import EXAMPLE

TIP = {"time": "2027-02-10T12:00:00Z", "block_no": 1, "hash": "00"}


def facts(tmp_path, doc=None):
    path = tmp_path / "facts.json"
    write_facts(path, "test", TIP, {})
    if doc is not None:
        path.write_text(json.dumps({**json.loads(path.read_text()), **doc}))
    return str(path)


def registry(tmp_path, **projects):
    """The example under each slug given, with the changes given."""
    doc = yaml.safe_load(EXAMPLE.read_text())
    for slug, changes in projects.items():
        (tmp_path / "projects" / slug).mkdir(parents=True)
        (tmp_path / "projects" / slug / "project.yaml").write_text(
            yaml.safe_dump({**doc, "slug": slug, **changes})
        )
    return ["--projects", str(tmp_path / "projects")]


def test_enforced_attestation_checks_need_the_verdicts(tmp_path, capsys):
    out = str(tmp_path / "out")
    assert (
        cli.main(["count", "--facts", facts(tmp_path), "--out", out, "--enforce-attestation-verification"])
        == 1
    )
    assert "attestation verification is enforced: pass --attestation-verdicts" in capsys.readouterr().err
    verdicts = tmp_path / "verdicts.json"
    verdicts.write_text(json.dumps({"AB" * 32: {"Esigner": True}}))
    argv = ["count", "--facts", facts(tmp_path), "--out", out, "--enforce-attestation-verification"]
    assert cli.main([*argv, "--attestation-verdicts", str(verdicts)]) == 0
    manifest = json.loads((tmp_path / "out" / "example-project.json").read_text())["manifest"]
    assert manifest["enforce_attestation_verification"] is True


def test_a_facts_file_of_an_unknown_format_is_refused(tmp_path, capsys):
    assert (
        cli.main(["count", "--facts", facts(tmp_path, {"format": 99}), "--out", str(tmp_path / "out")]) == 1
    )
    assert "unsupported facts format 99" in capsys.readouterr().err


def test_export_needs_a_full_count_with_its_manifest(tmp_path, capsys):
    results, cohort = tmp_path / "out", tmp_path / "cohort.json"
    results.mkdir()
    cohort.write_text("[]")
    argv = ["export", "--results", str(results), "--cohort", str(cohort), "--out", str(tmp_path / "lb.json")]
    assert cli.main(argv) == 1
    assert "_cohort.json missing: export needs a full count (no --project)" in capsys.readouterr().err
    (results / "_cohort.json").write_text(
        json.dumps(
            {"funded_cohort_size": 7, "winner_slots": 2, "pool_ada": "400000", "eligible": [], "winners": []}
        )
    )
    assert cli.main(argv) == 1
    assert "_cohort.json: manifest: Field required" in capsys.readouterr().err
    assert not (tmp_path / "lb.json").exists()


def test_a_delivery_after_the_deadline_opens_no_window(tmp_path, capsys):
    assert cli.main(["schedule", "--project", "example-project", "--delivery", "2027-02-01"]) == 0
    assert "the window never opens (§4.2)" in capsys.readouterr().out
    late = registry(tmp_path, late={"milestones": {"m1_delivery": "2027-02-01"}})
    assert cli.main([*late, "validate"]) == 0
    assert "late  award 140,000  M1 2027-02-01  DEADLINE MISSED" in capsys.readouterr().out


def test_the_registry_skips_underscore_folders_and_refuses_broken_yaml(tmp_path, capsys):
    reg = registry(tmp_path, kept={}, _draft={"award_ada": "not a number"})
    assert cli.main([*reg, "validate"]) == 0
    printed = capsys.readouterr().out
    assert "kept  award" in printed and "_draft" not in printed and "1 project(s) OK" in printed
    (tmp_path / "projects" / "kept" / "project.yaml").write_text("slug: [unclosed\n")
    assert cli.main([*reg, "validate"]) == 1
    assert "project.yaml: invalid YAML" in capsys.readouterr().err


def test_without_git_the_commit_is_unknown(monkeypatch):
    def no_git(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(subprocess, "run", no_git)
    assert cli._code_sha() == "unknown"
