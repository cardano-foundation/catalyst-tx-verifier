"""Reads the files people maintain: the parameter set, projects/<slug>/project.yaml (facts) and
rulings/<slug>.yaml (confirmed review outcomes). The tool never writes any of them."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml

from .models.base import ConfigError, validated
from .models.enums import WalletRole
from .models.params import Params
from .models.project import (
    Integration,
    IntegrationDeclaration,
    Project,
    ProjectDeclaration,
    Ruling,
    WalletGroup,
)


def _read_yaml(path: Path):
    try:
        return yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: invalid YAML: {e}") from e


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def load_params(path: Path) -> Params:
    return validated(Params, _read_yaml(path), path)


def _groups(groups: list[WalletGroup]) -> dict:
    return {wallet.key: f"group:{g.name}" for g in groups for wallet in g.members}


def _integration(item: IntegrationDeclaration, award_ada: int, params: Params, where) -> Integration:
    """The declared target, with the floor and wallet minimum the Standard gives (A2.2: full award)."""
    cat = item.category
    floor, minimum = params.floor_ada(cat, award_ada), params.wallets_required(cat, award_ada)
    for key, computed in (("program_floor_ada", floor), ("wallet_minimum", minimum)):
        declared = getattr(item, key)
        if declared is not None and declared != computed:
            raise ConfigError(f"{where}: {cat} {key} is {declared}, the Standard gives {computed}")
    if item.fee_target_ada <= floor:
        raise ConfigError(f"{where}: {cat} target must be above the floor {floor} (§3.1)")
    return Integration(category=cat, target_ada=item.fee_target_ada, floor_ada=floor, wallet_minimum=minimum)


def _apply_ruling(project: Project, path: Path) -> None:
    raw = _read_yaml(path) or {}
    r = validated(Ruling, raw, path)
    project.excluded_wallets = {w.key for w in r.excluded_wallets}
    project.excluded_txs = set(r.excluded_txs)
    project.excluded_intervals = r.excluded_intervals
    project.groups.update(_groups(r.wallet_groups))
    project.integrity_finding = r.integrity_finding
    project.section_12_finding = r.section_12_finding
    project.findings = r.findings
    project.raw_hash = _sha256(project.raw_hash + json.dumps(raw, sort_keys=True, default=str))


def load_project(path: Path, params: Params, rulings_dir: Path | None = None) -> Project:
    raw = _read_yaml(path)
    d = validated(ProjectDeclaration, raw, path)
    project = Project(
        slug=d.slug,
        name=d.name or d.slug,
        status=d.status,
        award_ada=d.award_ada,
        integrations={i.category: _integration(i, d.award_ada, params, path) for i in d.integrations},
        delivery=d.milestones.m1_delivery,
        footprint=d.footprint,
        own={w.key for w in d.own_wallets},
        operators={w.key for w in d.own_wallets if w.role == WalletRole.OPERATOR},
        groups=_groups(d.wallet_groups),
        profile=d.execution_profile,
        raw_hash=_sha256(json.dumps(raw, sort_keys=True, default=str)),
        proposal_id=d.catalyst.proposal_id if d.catalyst else None,
    )
    if rulings_dir is not None and (ruling := rulings_dir / f"{d.slug}.yaml").exists():
        _apply_ruling(project, ruling)
    return project


def load_projects(projects_dir: Path, params: Params, rulings_dir: Path | None = None) -> dict:
    """Every active project (folders starting with '_' are not projects)."""
    out = {}
    for path in sorted(Path(projects_dir).glob("*/project.yaml")):
        if path.parent.name.startswith("_"):
            continue
        project = load_project(path, params, rulings_dir)
        out[project.slug] = project
    return out
