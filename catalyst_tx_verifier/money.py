"""Amounts are whole lovelace (int). Ratios, rates and thresholds are exact Fractions. Never floats."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, getcontext
from fractions import Fraction

LOVELACE = 1_000_000
getcontext().prec = 50


def round_half_up(value, places: int) -> Decimal:
    f = Fraction(value)
    return (Decimal(f.numerator) / Decimal(f.denominator)).quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)


def whole(lovelace) -> int:
    """The nearest whole lovelace, half up."""
    return int(round_half_up(lovelace, 0))


def split(total: int, weights: list[int]) -> list[int]:
    """Whole parts in proportion to the weights, each less than 1 lovelace from its exact share,
    always adding up to the total."""
    everything = sum(weights) or 1
    parts, so_far, given = [], 0, 0
    for weight in weights:
        so_far += weight
        upto = total * so_far // everything
        parts.append(upto - given)
        given = upto
    return parts


def ada(lovelace) -> str:
    """Lovelace (int or Fraction) -> ADA string with 6 decimals, half-up."""
    return format(round_half_up(Fraction(lovelace) / LOVELACE, 6), "f")  # never an exponent


def ratio(f, places: int = 6) -> str:
    return format(round_half_up(f, places), "f")  # never an exponent ("0E-8")
