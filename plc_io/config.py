from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .address import Area


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Mapping(Model):
    area: Area
    offset: int = Field(ge=0, le=65535)
    count: int = Field(ge=1, le=65536)
    start: int = Field(default=0, ge=0)
    radix: Literal[8, 10, 16] = 10

    @model_validator(mode="after")
    def range_valid(self):
        if self.offset + self.count > 65536:
            raise ValueError("mapping exceeds Modbus address space")
        return self


class WriteRange(Model):
    area: Literal["coils", "holding_registers"]
    address: int = Field(ge=0, le=65535)
    count: int = Field(ge=1, le=65536)

    @model_validator(mode="after")
    def range_valid(self):
        if self.address + self.count > 65536:
            raise ValueError("write range exceeds Modbus address space")
        return self


class Settings(Model):
    transport: Literal["tcp", "rtu"] = "tcp"
    host: str = "127.0.0.1"
    port: int = Field(default=502, ge=1, le=65535)
    unit_id: int = Field(default=1, ge=1, le=247)
    timeout: float = Field(default=3.0, gt=0, le=30)
    serial_port: str = "COM1"
    baudrate: int = Field(default=19200, ge=300, le=4000000)
    parity: Literal["N", "E", "O"] = "E"
    stopbits: Literal[1, 2] = 1
    bytesize: Literal[7, 8] = 8
    allow_writes: bool = False
    write_ranges: list[WriteRange] = Field(default_factory=list)
    mappings: dict[str, Mapping] = Field(default_factory=dict)
    audit_file: str | None = None

    @model_validator(mode="after")
    def valid_settings(self):
        if not self.host.strip() or not self.serial_port.strip():
            raise ValueError("host and serial_port cannot be blank")
        if not math.isfinite(self.timeout):
            raise ValueError("timeout must be finite")
        if any(not key.isalpha() or not key.isascii() or key != key.upper() for key in self.mappings):
            raise ValueError("mapping prefixes must be uppercase ASCII letters")
        if self.transport == "rtu" and self.bytesize != 8:
            raise ValueError("Modbus RTU requires 8 data bits")
        return self


def load_settings(path: str | Path | None = None) -> Settings:
    selected = path or os.getenv("XINJE_CONFIG")
    data = json.loads(Path(selected).read_text(encoding="utf-8-sig")) if selected else {}
    if not isinstance(data, dict):
        raise ValueError("configuration must be a JSON object")
    converters = {
        "host": str,
        "port": int,
        "unit_id": int,
        "timeout": float,
        "transport": str,
        "serial_port": str,
        "baudrate": int,
        "parity": str,
        "stopbits": int,
        "bytesize": int,
        "audit_file": str,
    }
    for key, convert in converters.items():
        raw = os.getenv(f"XINJE_PLC_{key.upper()}")
        if raw is not None:
            data[key] = convert(raw)
    raw_writes = os.getenv("XINJE_ALLOW_WRITES")
    if raw_writes is not None:
        if raw_writes.lower() not in {"true", "false", "1", "0"}:
            raise ValueError("XINJE_ALLOW_WRITES must be true/false or 1/0")
        data["allow_writes"] = raw_writes.lower() in {"true", "1"}
    return Settings.model_validate(data)
