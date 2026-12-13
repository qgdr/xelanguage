"""Checked composition plans. A plan is compiler metadata, not an AST field."""

from dataclasses import dataclass
from typing import Any

from .typesys import CODE_SIGNATURE, NUMERIC, Type

CALL_SCALARS = frozenset(NUMERIC - {"f32", "f64"} | {"bool", "Unit"})


def is_code_pointer(type_: Type) -> bool:
    return type_.name == "ptr" and len(type_.args) == 1 and type_.args[0].name == CODE_SIGNATURE


@dataclass(frozen=True)
class CompositionStage:
    node: dict[str, Any]
    result: Type
    function: str | None
    # Known functions and already-bound chains with an empty environment
    # need no runtime field. The stage still participates in invocation.
    capture: str | None
    closure: Type | None = None


@dataclass(frozen=True)
class CompositionInfo:
    # Every occurrence appears once in source order. The invocation visits
    # those same occurrences in an independent order, even for reverse chains.
    stages: tuple[CompositionStage, ...]
    order: tuple[int, ...]
    copyable: bool
