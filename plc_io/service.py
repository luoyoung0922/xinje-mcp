from __future__ import annotations

import json
import math
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import Field, StrictBool, StrictInt, model_validator

from .address import BIT_AREAS, WRITABLE_AREAS, Area, normalize_area, parse_tag, validate_range
from .codec import DataType, Order, decode, encode, width
from .config import Model, Settings
from .modbus import ModbusClient


class ReadRequest(Model):
    tag: str | None = None
    area: Area | None = None
    address: int | None = None
    count: int = Field(default=1, ge=1, le=2000)
    signed: bool = False

    @model_validator(mode="after")
    def target_valid(self):
        if self.tag is not None:
            if self.area is not None or self.address is not None:
                raise ValueError("provide tag OR area/address")
        elif self.area is None or self.address is None:
            raise ValueError("provide tag OR both area and address")
        return self


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


class PlcService:
    """One configured endpoint. Calls and connection lifecycle share one lock."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = ModbusClient(settings)
        self.lock = threading.RLock()

    def status(self) -> dict:
        cfg = self.settings
        return {
            "transport": cfg.transport,
            "endpoint": f"{cfg.host}:{cfg.port}" if cfg.transport == "tcp" else cfg.serial_port,
            "unit_id": cfg.unit_id,
            "handle_open": self.client.connected,
            "allow_writes": cfg.allow_writes,
            "write_ranges": [r.model_dump() for r in cfg.write_ranges],
            "mappings": {key: item.model_dump() for key, item in cfg.mappings.items()},
            "note": "handle_open is local state; use plc_ping to test a real Modbus response",
        }

    def connect(self) -> dict:
        with self.lock:
            self.client.connect()
            return {"ok": True, **self.status()}

    def disconnect(self) -> dict:
        with self.lock:
            self.client.close()
            return {"ok": True, "handle_open": False}

    def resolve(self, request: ReadRequest) -> tuple[Area, int]:
        if request.tag is not None:
            parsed = parse_tag(request.tag, self.settings.mappings, request.count)
            return parsed.area, parsed.address
        area = normalize_area(request.area)
        validate_range(request.address, request.count, 2000 if area in BIT_AREAS else 125)
        return area, request.address

    def read(self, request: ReadRequest) -> dict:
        area, address = self.resolve(request)
        with self.lock:
            if area in BIT_AREAS:
                values = self.client.read_bits(area, address, request.count)
            else:
                values = self.client.read_words(area, address, request.count)
                if request.signed:
                    values = [v - 65536 if v >= 32768 else v for v in values]
        return {
            "tag": request.tag,
            "area": area,
            "address": address,
            "count": request.count,
            "values": values,
            "timestamp": timestamp(),
        }

    def batch_read(self, requests: list[ReadRequest]) -> dict:
        if not 1 <= len(requests) <= 64:
            raise ValueError("batch requires 1..64 requests")
        # Validate the whole batch before opening the transport.
        for request in requests:
            self.resolve(request)
        with self.lock:
            started = timestamp()
            results = [self.read(request) for request in requests]
        return {"started_at": started, "finished_at": timestamp(), "atomic": False, "results": results}

    def _check_write(self, area: str, address: int, count: int) -> None:
        if area not in WRITABLE_AREAS:
            raise PermissionError("discrete inputs and input registers are read-only")
        validate_range(address, count, 1968 if area == "coils" else 123)
        if not self.settings.allow_writes:
            raise PermissionError("writes disabled; set allow_writes in startup configuration")
        if not any(
            r.area == area and r.address <= address and address + count <= r.address + r.count
            for r in self.settings.write_ranges
        ):
            raise PermissionError("write is outside configured write_ranges")

    def _audit(self, record: dict) -> None:
        if self.settings.audit_file:
            path = Path(self.settings.audit_file)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(
                    json.dumps({"timestamp": timestamp(), **record}, ensure_ascii=False, allow_nan=False) + "\n"
                )
                stream.flush()

    def write(self, area: Area, address: int, values: list[StrictBool] | list[StrictInt], verify: bool = True) -> dict:
        area = normalize_area(area)
        self._check_write(area, address, len(values))
        if area == "coils":
            if any(type(v) is not bool for v in values):
                raise ValueError("coil values must be booleans")
        elif any(type(v) is not int or not 0 <= v <= 65535 for v in values):
            raise ValueError("register values must be integers in 0..65535")
        with self.lock:
            operation_id = str(uuid.uuid4())
            record = {"operation_id": operation_id, "area": area, "address": address, "values": values}
            # If configured audit storage cannot record intent, no write is sent.
            self._audit({**record, "phase": "intent"})
            acknowledged = False
            try:
                if area == "coils":
                    self.client.write_bits(area, address, values)
                else:
                    self.client.write_words(area, address, values)
                acknowledged = True
                readback = None
                if verify:
                    readback = self.read(ReadRequest(area=area, address=address, count=len(values)))["values"]
                matched = readback == values if verify else None
                result = {
                    **record,
                    "ok": matched if verify else True,
                    "acknowledged": True,
                    "verified": matched,
                    "readback": readback,
                    "timestamp": timestamp(),
                }
            except Exception as exc:
                self._audit(
                    {
                        **record,
                        "phase": "error",
                        "acknowledged": acknowledged,
                        "error": str(exc),
                        "outcome": "unknown; inspect PLC before retrying",
                    }
                )
                raise RuntimeError(
                    f"write {operation_id} failed (acknowledged={acknowledged}); "
                    f"outcome may be unknown, inspect PLC before retrying: {exc}"
                ) from exc
            try:
                self._audit({**result, "phase": "result"})
            except OSError as exc:
                raise RuntimeError(
                    f"write {operation_id} acknowledged={acknowledged}, verified={matched}; "
                    f"audit result could not be saved: {exc}; do not repeat the write"
                ) from exc
            return result

    def write_tag(self, tag: str, values: list, verify: bool = True) -> dict:
        parsed = parse_tag(tag, self.settings.mappings, len(values))
        return {"tag": parsed.tag, **self.write(parsed.area, parsed.address, values, verify)}

    def read_values(
        self, request: ReadRequest, dtype: DataType, byte_order: Order = "big", word_order: Order = "big"
    ) -> dict:
        # count means logical values, so resolve after expanding to register width.
        expanded = request.model_copy(update={"count": request.count * width(dtype), "signed": False})
        area, _ = self.resolve(expanded)
        if area in BIT_AREAS:
            raise ValueError("typed values require a register area")
        result = self.read(expanded)
        return {
            **result,
            "raw_words": result["values"],
            "values": decode(result["values"], dtype, byte_order, word_order),
            "count": request.count,
            "register_count": expanded.count,
            "dtype": dtype,
            "byte_order": byte_order,
            "word_order": word_order,
        }

    def write_values(
        self,
        request: ReadRequest,
        values: list[int | float],
        dtype: DataType,
        byte_order: Order = "big",
        word_order: Order = "big",
        verify: bool = True,
    ) -> dict:
        if not values or len(values) > 123:
            raise ValueError("typed writes require 1..123 values within 123 registers")
        words = encode(values, dtype, byte_order, word_order)
        expanded = request.model_copy(update={"count": len(words)})
        area, address = self.resolve(expanded)
        if area != "holding_registers":
            raise ValueError("typed writes require holding_registers")
        return {**self.write(area, address, words, verify), "dtype": dtype, "typed_values": values}

    def watch(
        self, requests: list[ReadRequest], samples: int = 5, interval: float = 1.0, changes_only: bool = False
    ) -> dict:
        if type(samples) is not int or not 1 <= samples <= 60:
            raise ValueError("samples must be 1..60")
        if not math.isfinite(interval) or not 0.1 <= interval <= 10 or (samples - 1) * interval > 30:
            raise ValueError("interval must be 0.1..10 seconds; total scheduled duration must be <=30 seconds")
        if not 1 <= len(requests) <= 16:
            raise ValueError("watch requires 1..16 requests")
        for request in requests:
            self.resolve(request)
        rows, previous = [], None
        started = time.monotonic()
        for index in range(samples):
            if index:
                time.sleep(max(0, started + index * interval - time.monotonic()))
            result = self.batch_read(requests)
            current = [row["values"] for row in result["results"]]
            if not changes_only or previous != current:
                rows.append({"sample": index, **result})
            previous = current
            # Transport time counts against the monitoring budget too.
            if time.monotonic() - started >= 30:
                break
        return {
            "requested_samples": samples,
            "completed_samples": index + 1,
            "changes_only": changes_only,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "samples": rows,
        }


Capability = Literal["supported", "unimplemented"]
CAPABILITIES = {
    "xdppro_background_jobs": "supported",
    "xdppro_offline_project_generation": "supported",
    "xdppro_start_stop_template": "supported",
    "xdppro_attach": "supported",
    "xdppro_status": "supported",
    "xdppro_ui_inspection": "supported",
    "xdppro_find": "supported",
    "xdppro_menu_inspection": "supported",
    "xdppro_tree_navigation": "supported",
    "xdppro_ladder_editing": "unimplemented",
    "modbus_tcp": "supported",
    "modbus_rtu": "supported",
    "raw_read_write": "supported",
    "configured_tags": "supported",
    "typed_registers": "supported",
    "bounded_monitoring": "supported",
    "snapshots_csv": "supported",
    "local_simulator": "supported",
    "read_only_dashboard": "supported",
    "usb_programming": "unimplemented",
    "program_upload_download": "unimplemented",
    "run_stop": "unimplemented",
    "ladder_compile": "unimplemented",
    "firmware_update": "unimplemented",
}
