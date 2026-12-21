"""The closed lists of values used in the YAML files and in the counting."""

from enum import StrEnum


class Network(StrEnum):
    MAINNET = "mainnet"
    PREPROD = "preprod"
    PREVIEW = "preview"
    DEVNET = "devnet"


class Category(StrEnum):
    """The integrations of §3.1."""

    ORACLES = "oracles"
    STABLECOINS = "stablecoins"
    CIP113 = "cip113"
    CIP170 = "cip170"


class IdentifierKind(StrEnum):
    """What a footprint entry points at (§4.1)."""

    SCRIPT_HASH = "script_hash"
    MINT_POLICY = "mint_policy"
    ASSET_POLICY = "asset_policy"
    ADDRESS = "address"
    ATTESTATION = "attestation_identifier"  # one signer AID (CIP-0170)
    ATTESTATION_ISSUER = "attestation_issuer"  # the issuer of the signers' credentials (CIP-0170)
    MESSAGE_TAG = "message_tag"


class Role(StrEnum):
    """What a footprint entry is for."""

    IDENTIFIER = "identifier"  # the project's own, newly declared identifier
    # verified stablecoin policy or shared standard contract: required where the category asks for
    # it, never enough alone (A6.3, A6.5)
    FILTER = "filter"
    FEED = "feed"  # the declared oracle feed (A6.4)
    STORED_PRICE = "stored_price"  # a declared output holding a price written from the feed (A6.4)


class WalletKind(StrEnum):
    STAKE_KEY = "stake_key"
    PAYMENT_CRED = "payment_cred"


class WalletRole(StrEnum):
    OPERATOR = "operator"  # executes users' requests (A4.6)


class ChargeMethod(StrEnum):
    """Where the prepaid execution charge is visible (A4.7)."""

    COLLECTION_ADDRESS = "collection_address"
    DATUM_FIELD = "datum_field"


class CreditSource(StrEnum):
    PAID = "paid"
    EXECUTION = "execution"  # A4.6


class Rule(StrEnum):
    """The rule a rejection names: a section of the Standard (§) or an additional guideline (A)."""

    USAGE = "§5.1"
    OWN_WALLET = "§5.2"
    CATEGORY = "§5.3"
    RULING = "§11.3"
    PAYING_WALLET = "A4.1"
    TEAM_FUNDED = "A4.2"
    EXECUTION = "A4.6"
    EXECUTION_PROFILE = "A4.7"
    STABLECOIN = "A6.3"
    FEED = "A6.4"
    REWARD = "A7.2"


class AttestationReason(StrEnum):
    """Why a CIP-0170 attestation does not count (§5.3), from on-chain checks or the verdicts file."""

    NO_AUTH_BEGIN = "no-auth-begin"
    REVOKED = "revoked"
    WRONG_SCHEMA = "wrong-schema"
    WRONG_ISSUER = "wrong-issuer"
    DIGEST_MISMATCH = "digest-mismatch"
    DIGEST_UNVERIFIABLE = "digest-unverifiable"  # no match, but the facts' bytes are a re-encoding (Yaci)
    UNREADABLE_CREDENTIAL = "unreadable-credential"
    CREDENTIAL_NOT_BYTES = "credential-not-bytes"
    NO_ATTESTED_LABEL = "no-attested-label"
    LABEL_NOT_GRANTED = "label-not-granted"
    UNSUPPORTED_DIGEST = "unsupported-digest"
    NO_TX_AUTHORITY = "no-tx-authority"
    MALFORMED_RECORD = "malformed-record"
    NOT_VERIFIED = "not-verified"


class Status(StrEnum):
    """How far a project's result has come."""

    NOT_DELIVERED = "milestone-1-not-delivered"
    DEADLINE_MISSED = "milestone-1-deadline-missed"  # §4.2
    IN_PROGRESS = "in-progress"
    WINDOW_CLOSED = "window-closed"
    FINAL = "final"


class EpochStatus(StrEnum):
    """A window epoch against its floor (§7)."""

    WAIVED = "waived"  # §7.4: after the target was reached
    PENDING = "pending"  # not complete at the data's tip
    MISSED = "missed"
    MET = "met"
