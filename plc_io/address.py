from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

Area = Literal["coils", "discrete_inputs", "holding_registers", "input_registers"]
BIT_AREAS = {"coils", "discrete_inputs"}
WORD_AREAS = {"holding_registers", "input_registers"}
WRITABLE_AREAS = {"coils", "holding_registers"}


class AddressError(ValueError):
    """Invalid or unconfigured PLC address."""


@dataclass(frozen=True)
class TagAddress:
    tag: str
    area: Area
    address: int
    remaining: int


def normalize_area(area: str) -> Area:
    aliases = {
        "coil": "coils",
        "holding": "holding_registers",
        "discrete": "discrete_inputs",
        "input": "input_registers",
    }
    value = aliases.get(area.strip().lower(), area.strip().lower())
    if value not in BIT_AREAS | WORD_AREAS:
        raise AddressError(f"unsupported Modbus area: {area!r}")
    return value  # type: ignore[return-value]


def validate_range(address: int, count: int, maximum: int = 125) -> None:
    if type(address) is not int or not 0 <= address <= 65535:
        raise AddressError("address must be an integer in 0..65535 (zero-based Modbus PDU address)")
    if type(count) is not int or not 1 <= count <= maximum:
        raise AddressError(f"count must be an integer in 1..{maximum}")
    if address + count > 65536:
        raise AddressError("address range exceeds 65535")


def parse_tag(value: str, mappings: dict, count: int = 1) -> TagAddress:
    """Resolve only explicitly configured mappings; never infer a hardware series."""
    match = re.fullmatch(r"([A-Z]+)([0-9A-F]+)", value.strip().upper())
    if not match:
        raise AddressError("tag must look like X0, M100, D200 or TD0")
    # Hex digits A..F can overlap a prefix; select the longest configured prefix.
    candidates = sorted((p for p in mappings if value.strip().upper().startswith(p)), key=len, reverse=True)
    if not candidates:
        raise AddressError("no verified mapping for this tag; configure mappings or use a raw Modbus address")
    prefix = candidates[0]
    digits = value.strip().upper()[len(prefix) :]
    mapping = mappings[prefix]
    try:
        index = int(digits, mapping.radix)
    except ValueError as exc:
        raise AddressError(f"{prefix} uses base {mapping.radix}; invalid tag {value!r}") from exc
    relative = index - mapping.start
    if type(count) is not int or count < 1 or relative < 0 or relative + count > mapping.count:
        raise AddressError(f"tag range is outside the configured {prefix} mapping")
    address = mapping.offset + relative
    validate_range(address, count, 2000 if mapping.area in BIT_AREAS else 125)
    return TagAddress(value.strip().upper(), mapping.area, address, mapping.count - relative)
