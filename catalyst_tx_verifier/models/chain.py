"""Chain-neutral transaction facts.

Every chain backend (db-sync, Yaci, a facts file) produces these and nothing else; the rules
only ever read these. A facts file is the JSON form of the same objects, so a count can be
re-run by anyone from the file alone (§6.4).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, model_validator

from ..address import parse_address
from .base import Frozen, UtcTime

Assets = dict[str, dict[str, int]]  # {policy hex: {asset name hex: quantity}}


class Output(Frozen):
    tx: str  # hash of the transaction that created it
    ix: int
    pay: str | None = None  # payment credential, hex
    pay_script: bool = False
    stake: str | None = None  # stake credential, hex
    lovelace: int = 0
    assets: Assets = {}
    datum: Any = None  # inline datum as JSON, when present
    address: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _credentials_from_address(cls, data):
        if isinstance(data, dict) and data.get("pay") is None and data.get("address"):
            return {**data, **parse_address(data["address"]).model_dump(exclude={"stake_script"})}
        return data

    def to_json(self) -> dict:
        # the datum stays out of pydantic, which refuses to write JSON as deep as a chain datum can be
        absent = {k for k in ("assets", "address") if not getattr(self, k)}
        doc = self.model_dump(mode="json", exclude={"datum", *absent})
        return doc if self.datum is None else {**doc, "datum": self.datum}

    @property
    def ref(self) -> tuple[str, int]:
        return (self.tx, self.ix)

    @property
    def wallet(self) -> str | None:
        """A5.3 wallet identity: the stake credential, else the payment credential."""
        if self.stake:
            return "s:" + self.stake
        if self.pay:
            return "p:" + self.pay
        return ("a:" + self.address) if self.address else None

    @property
    def stake_script(self) -> bool:
        """The stake credential is a script. Without an address it can't be told: treated as one."""
        return parse_address(self.address).stake_script if self.address else True

    @property
    def wallet_keys(self) -> set[str]:
        """Every identifier an own-wallet declaration may match."""
        keys = set()
        if self.stake:
            keys.add("s:" + self.stake)
        if self.pay:
            keys.add("p:" + self.pay)
        return keys

    def has_policy(self, policy: str, name: str | None = None) -> bool:
        names = self.assets.get(policy)
        if not names:
            return False
        return name is None or name in names


class Withdrawal(Frozen):
    cred: str | None  # stake credential, hex
    script: bool = False


class Tx(Frozen):
    hash: str
    time: UtcTime  # block time
    fee: int  # lovelace
    valid: bool = True  # phase-2 validity; an invalid transaction ran nothing
    size: int | None = None
    inputs: tuple[Output, ...] = ()
    reference_inputs: tuple[Output, ...] = ()
    outputs: tuple[Output, ...] = ()
    mint: Assets = {}
    scripts: frozenset[str] = frozenset()  # script hashes with a redeemer in this tx
    withdrawals: tuple[Withdrawal, ...] = ()
    metadata: dict[str, Any] = {}  # {label: JSON}
    # {label: hex CBOR of the metadatum value}: what a CIP-0170 digest covers, never the JSON
    metadata_cbor: dict[str, str] = {}
    block_no: int | None = None
    block_index: int = 0  # position inside its block: chain order is (block, block_index)

    def to_json(self) -> dict:
        outputs = ("inputs", "reference_inputs", "outputs")
        return {
            **self.model_dump(mode="json", exclude={*outputs, "metadata"}),
            **{name: [o.to_json() for o in getattr(self, name)] for name in outputs},
            "scripts": sorted(self.scripts),
            "metadata": self.metadata,
        }

    @property
    def order(self) -> tuple:
        return (self.time, self.block_no or 0, self.block_index, self.hash)

    @property
    def executed_scripts(self) -> frozenset:
        """Scripts that ran: redeemers, script-locked inputs spent, minting policies,
        script withdrawals (§5.1 "your contract executes")."""
        ran = set(self.scripts)
        ran.update(o.pay for o in self.inputs if o.pay_script and o.pay)
        ran.update(self.mint.keys())
        ran.update(w.cred for w in self.withdrawals if w.script and w.cred)
        return frozenset(ran)

    def lovelace_by_wallet(self, held) -> tuple[dict, dict]:
        """Wallet-held lovelace spent and received, per wallet. held(output) says whether an output
        is a wallet's."""
        spent: dict[str, int] = {}
        received: dict[str, int] = {}
        for o in self.inputs:
            if held(o) and o.wallet:
                spent[o.wallet] = spent.get(o.wallet, 0) + o.lovelace
        for o in self.outputs:
            if held(o) and o.wallet:
                received[o.wallet] = received.get(o.wallet, 0) + o.lovelace
        return spent, received

    def moves_policy(self, policy: str, name: str | None = None) -> bool:
        """Minted, burned, spent or paid out in this transaction."""
        minted = self.mint.get(policy)
        if minted and (name is None or name in minted):
            return True
        return any(o.has_policy(policy, name) for o in self.inputs + self.outputs)


class Selectors(BaseModel):
    """What a chain backend looks for, for one project."""

    scripts: set[str] = set()  # executed, or holding outputs
    policies: set[str] = set()  # minted or moved
    addresses: set[str] = set()  # bech32
    labels: set[str] = set()  # metadata labels read whole (CIP-0170)
    # CIP-0170 authority records looked for before delivery too: by schema SAID, by signer AID
    authority_schemas: set[str] = set()
    authority_signers: set[str] = set()
    tags: set[str] = set()  # full message-tag strings (CIP-20 msg elements)
    tag_label: str = "674"
    wallets: set[str] = set()  # own wallet keys, for A4.2 transfers
    context_scripts: set[str] = set()  # payment creds whose creating txs are fetched
    datum_scripts: set[str] = set()  # outputs whose inline datum is needed
    mainnet: bool = True  # address and stake-key encodings for discovery (D18)
