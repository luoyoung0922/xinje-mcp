from __future__ import annotations

import math
import struct
from typing import Literal

DataType = Literal["uint16", "int16", "uint32", "int32", "uint64", "int64", "float32", "float64"]
Order = Literal["big", "little"]
FORMATS = {
    "uint16": "H",
    "int16": "h",
    "uint32": "I",
    "int32": "i",
    "uint64": "Q",
    "int64": "q",
    "float32": "f",
    "float64": "d",
}


def width(dtype: str) -> int:
    if dtype not in FORMATS:
        raise ValueError(f"unsupported data type: {dtype}")
    return struct.calcsize(">" + FORMATS[dtype]) // 2


def _reorder(data: bytes, byte_order: Order, word_order: Order) -> bytes:
    if byte_order not in {"big", "little"} or word_order not in {"big", "little"}:
        raise ValueError("byte_order and word_order must be big or little")
    words = [data[i : i + 2] for i in range(0, len(data), 2)]
    if byte_order == "little":
        words = [part[::-1] for part in words]
    if word_order == "little":
        words.reverse()
    return b"".join(words)


def encode(
    values: list[int | float], dtype: DataType, byte_order: Order = "big", word_order: Order = "big"
) -> list[int]:
    width(dtype)
    result = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("values must be numbers")
        if dtype.startswith(("int", "uint")) and type(value) is not int:
            raise ValueError("integer data types require integer values")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("non-finite floats are not supported")
        try:
            raw = _reorder(struct.pack(">" + FORMATS[dtype], value), byte_order, word_order)
        except (struct.error, OverflowError) as exc:
            raise ValueError(f"value {value} is outside {dtype} range") from exc
        result.extend(struct.unpack(f">{len(raw) // 2}H", raw))
    return result


def decode(
    words: list[int], dtype: DataType, byte_order: Order = "big", word_order: Order = "big"
) -> list[int | float]:
    size = width(dtype)
    if not words or len(words) % size:
        raise ValueError(f"register count must be a positive multiple of {size}")
    result = []
    for start in range(0, len(words), size):
        raw = struct.pack(f">{size}H", *words[start : start + size])
        value = struct.unpack(">" + FORMATS[dtype], _reorder(raw, byte_order, word_order))[0]
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("PLC returned a non-finite floating point value; inspect raw registers")
        result.append(value)
    return result
