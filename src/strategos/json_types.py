"""JSON-compatible values and checked accessors for decoded messages."""

from typing import TypeAlias, cast

JsonScalar: TypeAlias = None | bool | int | float | str
JsonValue: TypeAlias = JsonScalar | list['JsonValue'] | dict[str, 'JsonValue']
JsonObject: TypeAlias = dict[str, JsonValue]


def as_object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise TypeError('object')
    return cast(dict[str, object], value)


def as_list(value: object) -> list[object]:
    if not isinstance(value, list):
        raise TypeError('list')
    return cast(list[object], value)


def as_text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError('text')
    return value


def as_int(value: object) -> int:
    if type(value) is not int:
        raise TypeError('int')
    return value
