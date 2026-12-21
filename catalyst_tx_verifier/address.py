"""Declared wallets and chain addresses -> 28-byte credentials (hex)."""

from __future__ import annotations

import re
from functools import lru_cache

from pycardano import Address, ScriptHash, VerificationKeyHash
from pycardano.crypto.bech32 import Encoding, bech32_decode, convertbits

from .models.base import Frozen

_HEX56 = re.compile(r"^[0-9a-fA-F]{56}$")


class AddressError(ValueError):
    pass


class Credentials(Frozen):
    pay: str | None = None
    pay_script: bool = False
    stake: str | None = None
    stake_script: bool = False


def _bech32_bytes(text: str) -> bytes:
    # not pycardano's decode(): it also takes bech32m, and fails with a TypeError on a bad checksum
    _, data, encoding = bech32_decode(text.strip())
    raw = convertbits(data, 5, 8, False) if encoding == Encoding.BECH32 else None
    if not raw:
        raise AddressError(f"not valid bech32: {text[:24]}")
    return bytes(raw)


@lru_cache(maxsize=None)
def parse_address(address: str) -> Credentials:
    """Credentials of a Shelley address. Byron and unparseable addresses have none."""
    try:
        parsed = Address.from_primitive(_bech32_bytes(address))
    except Exception:  # pycardano raises anything from AssertionError to its own types
        return Credentials()
    pay, stake = parsed.payment_part, parsed.staking_part
    if not isinstance(stake, (VerificationKeyHash, ScriptHash)):  # none, or a pointer
        stake = None
    return Credentials(
        pay=pay.payload.hex() if pay else None,
        pay_script=isinstance(pay, ScriptHash),
        stake=stake.payload.hex() if stake else None,
        stake_script=isinstance(stake, ScriptHash),
    )


def credential(value: str, part: str) -> str:
    """Declared value -> 28-byte credential hex. part is 'stake' or 'pay'.
    Accepts 56 hex chars, stake1..., addr1..., or a bare credential bech32
    (script1..., addr_vkh1..., stake_vkh1...)."""
    value = str(value).strip()
    if _HEX56.match(value):
        return value.lower()
    raw = _bech32_bytes(value)
    if len(raw) == 28:
        return raw.hex()
    cred = getattr(parse_address(value), part)
    if cred is None:
        raise AddressError(f"{value[:24]}... has no {part} credential")
    return cred
