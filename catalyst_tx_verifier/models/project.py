"""A project: what its project.yaml and its ruling declare, and the two merged for counting."""

from __future__ import annotations

import re
from datetime import datetime
from functools import cached_property
from typing import Annotated

from keri.core.coring import Matter
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator

from ..address import credential, parse_address
from .base import Declared, Frozen, UtcTime
from .enums import Category, ChargeMethod, IdentifierKind, Role, WalletKind, WalletRole

SCRIPT_KINDS = {IdentifierKind.SCRIPT_HASH, IdentifierKind.MINT_POLICY, IdentifierKind.ASSET_POLICY}
# Identifiers that show a contract, token or attestation exists: when an integration declares
# none of these, the message tag is the primary identifier (§4.1).
ATTESTATION_KINDS = {IdentifierKind.ATTESTATION, IdentifierKind.ATTESTATION_ISSUER}
CONTRACT_KINDS = SCRIPT_KINDS | ATTESTATION_KINDS

_EmptyIfNull = BeforeValidator(lambda v: [] if v is None else v)
Hex = Annotated[str, BeforeValidator(lambda v: v if v is None else str(v).lower())]


class Entry(Declared):
    """Footprint entry (§4.1), one per identifier."""

    background = {"note"}

    integration: Category | None = None  # omitted for project-wide entries (message tag)
    kind: IdentifierKind
    role: Role = Role.IDENTIFIER
    value: str  # hash / policy id / address / identifier; for message_tag the id after the program prefix
    declared_at: UtcTime  # counts from 00:00 UTC of this day (§4.1)
    asset_name: Hex | None = None  # asset_policy only
    # CIP-0170: the leaf credential's schema SAID and the metadata label the attestations cover.
    # Both required for attestation_issuer, optional for attestation_identifier.
    credential_schema: str | None = None
    attested_label: int | None = None

    @field_validator("value")
    @classmethod
    def _normalised(cls, value, info):
        kind = info.data.get("kind")
        if kind in SCRIPT_KINDS:
            value = value.lower()
            return value if len(value) == 56 else credential(value, "pay")
        if kind == IdentifierKind.MESSAGE_TAG and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,43}", value):
            raise ValueError(
                f"message tag id '{value}' must be lowercase letters, digits and '-', "
                "at most 44 characters (CIP-20 limit with the program prefix)"
            )
        return value

    @model_validator(mode="after")
    def _always_an_identifier(self):
        if self.kind in {IdentifierKind.MESSAGE_TAG, *ATTESTATION_KINDS} and self.role != Role.IDENTIFIER:
            raise ValueError(f"a {self.kind} entry is always role identifier")
        return self

    @model_validator(mode="after")
    def _attestation_fields(self):
        declared = self.credential_schema is not None, self.attested_label is not None
        if self.kind == IdentifierKind.ATTESTATION_ISSUER and not all(declared):
            raise ValueError("an attestation_issuer entry needs credential_schema and attested_label")
        if self.kind not in ATTESTATION_KINDS and any(declared):
            raise ValueError(f"credential_schema and attested_label don't apply to a {self.kind} entry")
        if self.attested_label == 170:
            raise ValueError("attested_label is the label the attestations cover, never 170 itself")
        for name in ("value", "credential_schema") if self.kind in ATTESTATION_KINDS else ():
            if (text := getattr(self, name)) is not None:
                try:  # a mistyped identifier would silently match nothing
                    whole = Matter(qb64=text).qb64 == text  # keripy ignores what follows the primitive
                except Exception:
                    whole = False
                if not whole:
                    raise ValueError(f"{name} is not a CESR identifier (qb64)")
        return self

    @cached_property
    def pay(self) -> str | None:
        """Payment credential of an address entry."""
        return parse_address(self.value).pay if self.kind == IdentifierKind.ADDRESS else None

    def active(self, when: datetime) -> bool:
        return when >= self.declared_at


class Wallet(Declared):
    background = {"note"}

    kind: WalletKind = WalletKind.STAKE_KEY
    value: str
    role: WalletRole | None = None

    @model_validator(mode="after")
    def _holds_a_credential(self):
        _ = self.key  # raises when it doesn't
        return self

    @cached_property
    def key(self) -> str:
        if self.kind == WalletKind.STAKE_KEY:
            return "s:" + credential(self.value, "stake")
        return "p:" + credential(self.value, "pay")


class WalletGroup(Declared):  # A5.1, A5.3
    name: str
    members: list[Wallet] = []


def _split_path(value):
    return tuple(p for p in value.split(".") if p) if isinstance(value, str) else value


class Charge(Declared):  # A4.7
    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)

    method: ChargeMethod
    collection_creds: frozenset[str] = Field(default=frozenset(), alias="collection_addresses")
    datum_path: Annotated[tuple[str, ...], BeforeValidator(_split_path)] = ()

    @field_validator("collection_creds")
    @classmethod
    def _payment_credentials(cls, addresses):
        return frozenset(credential(a, "pay") for a in addresses)

    @model_validator(mode="after")
    def _complete(self):
        if self.method == ChargeMethod.COLLECTION_ADDRESS and not self.collection_creds:
            raise ValueError("a collection_address charge needs collection_addresses")
        if self.method == ChargeMethod.DATUM_FIELD and not self.datum_path:
            raise ValueError("a datum_field charge needs datum_path")
        return self


class ExecutionProfile(Declared):  # A4.6 / A4.7
    request_scripts: frozenset[Hex] = Field(min_length=1)
    chain_scripts: frozenset[Hex] = frozenset()
    charge: Charge
    max_chain_length: int = 1
    declared_at: UtcTime  # A4.7: declared before the window opens; nothing before it counts


class IntegrationDeclaration(Declared):
    background = {"label", "expected_txs", "band", "target_over_floor"}

    category: Category
    fee_target_ada: int
    program_floor_ada: int | None = None
    wallet_minimum: int | None = None


class Milestones(Declared):
    background = {
        "m1_deadline",
        "program_end",
        "entry_epoch",
        "window_start_epoch",
        "window_end_epoch",
        "window_epochs",
        "kicker_epochs",
    }

    m1_delivery: UtcTime | None = None  # none yet: not delivered


class CatalystRecord(Declared):
    background = {"state", "proposer_stake_key", "submitted", "finalized", "export", "selection_feedback"}

    proposal_id: str | None = None  # the proposal on the submission platform


class ProjectDeclaration(Declared):
    """projects/<slug>/project.yaml."""

    background = {
        "tagline",
        "applicant",
        "submitting_as",
        "contact",
        "award_scale",
        "combined_fee_target_ada",
        "combined_floor_ada",
        "exceptions",
        "links",
        "source",
        "data",
        "log",
    }

    slug: str
    name: str | None = None
    status: str = ""
    award_ada: int
    integrations: list[IntegrationDeclaration] = Field(min_length=1)
    milestones: Annotated[Milestones, BeforeValidator(lambda v: {} if v is None else v)] = Milestones()
    footprint: Annotated[list[Entry], _EmptyIfNull] = []
    own_wallets: Annotated[list[Wallet], _EmptyIfNull] = []
    wallet_groups: Annotated[list[WalletGroup], _EmptyIfNull] = []
    execution_profile: ExecutionProfile | None = None
    catalyst: CatalystRecord | None = None

    @model_validator(mode="after")
    def _consistent(self):
        categories = [i.category for i in self.integrations]
        if len(set(categories)) < len(categories):
            raise ValueError("an integration is declared twice")
        for e in self.footprint:
            if e.integration is not None and e.integration not in categories:
                raise ValueError(f"footprint entry for undeclared integration '{e.integration}'")
        return self


class ExcludedInterval(Declared):  # A7.2
    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)

    start: UtcTime = Field(alias="from")
    end: UtcTime = Field(alias="to")
    integration: Category | None = None

    def covers(self, when: datetime, category: str) -> bool:
        return self.start <= when < self.end and self.integration in (None, category)


class Ruling(Declared):
    """rulings/<slug>.yaml: confirmed review outcomes (§11.3, §11.4)."""

    slug: str | None = None
    findings: Annotated[list[str], _EmptyIfNull] = []
    excluded_wallets: Annotated[list[Wallet], _EmptyIfNull] = []
    excluded_txs: Annotated[list[Hex], _EmptyIfNull] = []
    excluded_intervals: Annotated[list[ExcludedInterval], _EmptyIfNull] = []
    wallet_groups: Annotated[list[WalletGroup], _EmptyIfNull] = []
    integrity_finding: bool = False
    section_12_finding: bool = False

    @field_validator("findings")
    @classmethod
    def _published(cls, findings):
        if any(not u.startswith("https://") for u in findings):
            raise ValueError("findings are links to the published findings (https://...)")
        return findings


class Integration(Frozen):
    category: Category
    target_ada: int
    floor_ada: int
    wallet_minimum: int


class Project(BaseModel):
    """A declaration and its ruling, merged and ready to count."""

    slug: str
    name: str
    status: str
    award_ada: int
    integrations: dict[Category, Integration]
    delivery: datetime | None
    footprint: list[Entry]
    own: set[str] = set()  # wallet keys ("s:<cred>" / "p:<cred>")
    operators: set[str] = set()
    groups: dict[str, str] = {}  # wallet key -> group name (A5.1, A5.3)
    profile: ExecutionProfile | None = None
    excluded_wallets: set[str] = set()
    excluded_txs: set[str] = set()
    excluded_intervals: list[ExcludedInterval] = []
    integrity_finding: bool = False  # §9.1
    section_12_finding: bool = False  # §12.1
    raw_hash: str = ""
    proposal_id: str | None = None
    findings: list[str] = []  # §11.4 published findings behind the rulings

    def entries(self, integration: str, role: Role, when: datetime | None = None) -> list[Entry]:
        return [
            e
            for e in self.footprint
            if e.role == role and e.integration in (None, integration) and (when is None or e.active(when))
        ]

    def group_of(self, wallet: str) -> str:
        return self.groups.get(wallet, wallet)
