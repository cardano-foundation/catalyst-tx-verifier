"""What every model shares: the two base classes, the field types and the error."""

from __future__ import annotations

from datetime import date, datetime, timezone
from fractions import Fraction
from typing import Annotated, ClassVar

from pydantic import BaseModel, BeforeValidator, ConfigDict, ValidationError, model_validator


class ConfigError(Exception):
    pass


class Frozen(BaseModel):
    """A value: never changes once built."""

    model_config = ConfigDict(frozen=True)


class Declared(Frozen):
    """A value a person writes in a YAML file: an unknown key is an error, not something to ignore."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, coerce_numbers_to_str=True)
    background: ClassVar[set[str]] = set()  # keys the file may hold that the counting never reads

    @model_validator(mode="before")
    @classmethod
    def _drop_background(cls, data):
        return {k: v for k, v in data.items() if k not in cls.background} if isinstance(data, dict) else data


def parse_time(value) -> datetime:
    """ISO date or datetime -> aware UTC datetime. A bare date is 00:00:00 UTC of that day."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime(value.year, value.month, value.day)
    else:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _utc(value) -> datetime | None:
    return None if value is None else parse_time(value)


def _exact(value):
    if isinstance(value, float):
        raise ValueError('quote ratios ("0.35"), so they are read as exact fractions')
    return value


UtcTime = Annotated[datetime, BeforeValidator(_utc)]
Ratio = Annotated[Fraction, BeforeValidator(_exact)]


def validated[M: BaseModel](model: type[M], data, where) -> M:
    """The model, or a ConfigError naming the file and every field that is wrong."""
    try:
        return model.model_validate(data)
    except ValidationError as e:
        problems = [f"{'.'.join(map(str, p['loc'])) or 'file'}: {p['msg']}" for p in e.errors()]
        raise ConfigError(f"{where}: {'; '.join(problems)}") from e
