"""What people write in the YAML files: a mistake is an error, never silently ignored."""

import pytest
import yaml

from catalyst_tx_verifier.models.base import ConfigError
from catalyst_tx_verifier.models.chain import Output
from catalyst_tx_verifier.registry import load_params, load_project

from helpers import EXAMPLE, PARAMS, ROOT, h

PROJECT = yaml.safe_load(EXAMPLE.read_text())
FROZEN = yaml.safe_load((ROOT / "params" / "example.yaml").read_text())
TAG = {"kind": "message_tag", "value": "example-project", "declared_at": "2026-12-01"}


def project_with(tmp_path, ruling=None, **changes):
    path = tmp_path / "project.yaml"
    path.write_text(yaml.safe_dump({**PROJECT, **changes}))
    (tmp_path / "example-project.yaml").write_text(yaml.safe_dump(ruling or {}))
    return load_project(path, PARAMS, tmp_path)


def params_with(tmp_path, **changes):
    path = tmp_path / "params.yaml"
    path.write_text(yaml.safe_dump({k: v for k, v in {**FROZEN, **changes}.items() if v is not None}))
    return load_params(path)


@pytest.mark.parametrize("milestones", [None, {}, {"m1_delivery": None}])
def test_a_project_without_a_delivery_date_is_not_delivered(tmp_path, milestones):
    assert project_with(tmp_path, milestones=milestones).delivery is None


def test_ruling_flags_are_read_as_written(tmp_path):
    assert project_with(tmp_path, {"section_12_finding": "false"}).section_12_finding is False
    assert project_with(tmp_path, {"section_12_finding": True}).section_12_finding is True


@pytest.mark.parametrize(
    "ruling",
    [
        {"excluded_wallet": []},
        {"section_12_finding": "maybe"},
        {"excluded_wallets": [{"value": "not a wallet"}]},
    ],
)
def test_ruling_mistakes_are_errors(tmp_path, ruling):
    with pytest.raises(ConfigError, match="example-project.yaml"):
        project_with(tmp_path, ruling)


@pytest.mark.parametrize(
    "changes,message",
    [
        ({"own_wallet": []}, "own_wallet"),
        ({"award_ada": None}, "award_ada"),
        ({"milestones": {"m1_deliver": None}}, "m1_deliver"),
        ({"integrations": [{"category": "stablecoins", "fee_target_ada": 100}]}, "above the floor"),
        (
            {"integrations": [{"category": "stablecoins", "fee_target_ada": 960, "program_floor_ada": 1}]},
            "the Standard gives 301",
        ),
        (
            {"integrations": [{"category": "stablecoins", "fee_target_ada": 960, "program_flor_ada": 1}]},
            "program_flor_ada",
        ),
        ({"catalyst": {"proposal": "x"}}, "catalyst.proposal"),
        ({"footprint": [{**TAG, "kind": "tag"}]}, "kind"),
        ({"footprint": [{**TAG, "declared_at": None}]}, "declared_at"),
        ({"footprint": [{**TAG, "role": "filter"}]}, "always role identifier"),
        ({"footprint": [{**TAG, "value": "Any QR"}]}, "lowercase letters"),
        ({"footprint": [{**TAG, "integration": "oracles"}]}, "undeclared integration"),
        ({"own_wallets": [{"kind": "stake_key", "value": "stake1qqqq"}]}, "own_wallets"),
        (
            {
                "execution_profile": {
                    "declared_at": "2026-12-01",
                    "request_scripts": [h("r")],
                    "charge": {"method": "datum_field"},
                }
            },
            "needs datum_path",
        ),
        (
            {
                "execution_profile": {
                    "declared_at": "2026-12-01",
                    "request_scripts": [h("r")],
                    "charge": {"method": "collection_address"},
                }
            },
            "needs collection_addresses",
        ),
        (
            {
                "integrations": [
                    {"category": "stablecoins", "fee_target_ada": 960},
                    {"category": "stablecoins", "fee_target_ada": 970},
                ]
            },
            "declared twice",
        ),
    ],
)
def test_project_mistakes_are_errors(tmp_path, changes, message):
    with pytest.raises(ConfigError, match=message):
        project_with(tmp_path, **changes)


@pytest.mark.parametrize(
    "changes,message",
    [
        ({"network": None}, "network"),
        ({"message_tag": {"lable": 674, "prefix": "x"}}, "message_tag.lable"),
        ({"categories": {k: v for k, v in FROZEN["categories"].items() if k != "cip170"}}, "cip170"),
        ({"daily_cap": {"share": 0.2}}, "quote ratios"),
        ({"retention": {"epochs": 12}}, "retention.pace_share"),
    ],
)
def test_parameter_mistakes_are_errors(tmp_path, changes, message):
    with pytest.raises(ConfigError, match=message):
        params_with(tmp_path, **changes)


def test_the_published_parameter_hash_covers_the_file_as_written(tmp_path):
    assert params_with(tmp_path).content_hash() == PARAMS.content_hash()


def test_bands_and_winner_rows_cover_every_case(tmp_path):
    assert [PARAMS.band("cip113", 50_000, t) for t in (100, 180, 320, 901)] == [
        "below-credible",
        "credible",
        "ambitious",
        "aggressive",
    ]
    assert [PARAMS.bonus_winner_count(n) for n in (1, 6, 12, 40)] == [1, 2, 3, 4]
    gap = params_with(tmp_path, bonus={**FROZEN["bonus"], "winners": [[1, 5, 1]]})
    with pytest.raises(ConfigError, match="no §9.3 row for cohort size 7"):
        gap.bonus_winner_count()


def test_a_wallet_is_its_stake_key_else_its_payment_credential_else_its_address(tmp_path):
    pay = h("pay")
    p = project_with(tmp_path, own_wallets=[{"kind": "payment_cred", "value": pay}])
    assert p.own == {"p:" + pay}
    byron = "Ae2tdPwUPEZFSi1cTyL1ZL6bgixhc2vSy5heg6Zg9uP7PpumkAJ82Qprt8b"
    assert Output(tx=h("t", 64), ix=0, address=byron).wallet == "a:" + byron  # no credentials to read
    assert Output(tx=h("t", 64), ix=0, pay=pay).wallet == "p:" + pay
