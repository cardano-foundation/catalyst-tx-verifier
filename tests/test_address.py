"""What the tool accepts as a wallet or an address; pycardano does the decoding."""

import pytest
from pycardano import Address, ScriptHash, VerificationKeyHash
from pycardano.crypto.bech32 import encode

from catalyst_tx_verifier.address import AddressError, Credentials, credential, parse_address

PAY, STAKE = "11" * 28, "22" * 28
KEY, SCRIPT = VerificationKeyHash(bytes.fromhex(PAY)), ScriptHash(bytes.fromhex(PAY))
STAKE_KEY = VerificationKeyHash(bytes.fromhex(STAKE))
BASE = Address(KEY, STAKE_KEY).encode()


BAD_CHECKSUM = BASE[:-1] + ("q" if BASE[-1] != "q" else "p")


@pytest.mark.parametrize(
    "text",
    ["", "not an address", BAD_CHECKSUM, "Ae2tdPwUPEZFRbyhz3cpfC2CumGzNkFBN2L42rcUc2yjQpEkxDbkPodpMAi"],
)
def test_an_address_without_credentials(text):  # the last one is Byron
    assert parse_address(text) == Credentials()


def test_credential():
    assert credential(PAY.upper(), "pay") == PAY
    assert credential(f" {BASE} ", "pay") == PAY
    assert credential(BASE, "stake") == credential(Address(staking_part=STAKE_KEY).encode(), "stake") == STAKE
    assert credential(encode("script", SCRIPT.payload), "pay") == PAY


@pytest.mark.parametrize("value", ["stake1qqqq", BAD_CHECKSUM, Address(KEY).encode()])
def test_a_wallet_without_a_stake_credential_is_an_error(value):
    with pytest.raises(AddressError):
        credential(value, "stake")
