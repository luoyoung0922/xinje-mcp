from __future__ import annotations

import math
import socket
import struct
import threading
import time
from collections.abc import Sequence

from .address import AddressError, normalize_area, validate_range
from .config import Settings


class ModbusError(RuntimeError):
    """Transport/protocol error. Failed writes may already have reached the PLC."""


class ModbusException(ModbusError):
    def __init__(self, code: int):
        self.code = code
        descriptions = {
            1: "illegal function",
            2: "illegal data address",
            3: "illegal data value",
            4: "device failure",
            5: "acknowledge",
            6: "device busy",
            10: "gateway path unavailable",
            11: "gateway target failed to respond",
        }
        super().__init__(f"Modbus exception {code}: {descriptions.get(code, 'unknown')}")


def crc16(data: bytes) -> bytes:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return struct.pack("<H", crc)


class ModbusClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._stream = None
        self._transaction = 0
        self._lock = threading.RLock()
        self._last_rtu_end = 0.0

    @property
    def connected(self) -> bool:
        # A local handle exists; use an actual read to check remote responsiveness.
        return self._stream is not None

    def connect(self) -> None:
        with self._lock:
            if self._stream is not None:
                return
            cfg = self.settings
            try:
                if cfg.transport == "tcp":
                    self._stream = socket.create_connection((cfg.host, cfg.port), cfg.timeout)
                    self._stream.settimeout(cfg.timeout)
                else:
                    import serial

                    self._stream = serial.Serial(
                        port=cfg.serial_port,
                        baudrate=cfg.baudrate,
                        parity=cfg.parity,
                        stopbits=cfg.stopbits,
                        bytesize=cfg.bytesize,
                        timeout=cfg.timeout,
                        write_timeout=cfg.timeout,
                    )
            except OSError as exc:
                raise ModbusError(f"connection failed: {exc}") from exc

    def close(self) -> None:
        with self._lock:
            stream, self._stream = self._stream, None
            if stream is not None:
                stream.close()

    def _read_exact(self, size: int, deadline: float) -> bytes:
        result = bytearray()
        while len(result) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ModbusError("response deadline exceeded")
            if self.settings.transport == "tcp":
                self._stream.settimeout(remaining)
                part = self._stream.recv(size - len(result))
            else:
                self._stream.timeout = remaining
                part = self._stream.read(size - len(result))
            if not part:
                raise ModbusError("connection closed or response timed out")
            result.extend(part)
        return bytes(result)

    def _exchange(self, function: int, payload: bytes) -> bytes:
        cfg = self.settings
        pdu = bytes([function]) + payload
        deadline = time.monotonic() + cfg.timeout
        if cfg.transport == "tcp":
            self._transaction = (self._transaction + 1) & 0xFFFF
            self._stream.settimeout(cfg.timeout)
            self._stream.sendall(struct.pack(">HHHB", self._transaction, 0, len(pdu) + 1, cfg.unit_id) + pdu)
            header = self._read_exact(7, deadline)
            tx, protocol, length, unit = struct.unpack(">HHHB", header)
            if tx != self._transaction or protocol != 0 or unit != cfg.unit_id or not 2 <= length <= 254:
                raise ModbusError("invalid Modbus TCP header")
            return self._read_exact(length - 1, deadline)
        bits_per_char = 1 + cfg.bytesize + (cfg.parity != "N") + cfg.stopbits
        gap = 0.00175 if cfg.baudrate > 19200 else 3.5 * bits_per_char / cfg.baudrate
        delay = self._last_rtu_end + gap - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self._stream.reset_input_buffer()
        body = bytes([cfg.unit_id]) + pdu
        frame = body + crc16(body)
        if self._stream.write(frame) != len(frame):
            raise ModbusError("incomplete serial write; write outcome may be unknown")
        self._stream.flush()
        head = self._read_exact(2, deadline)
        if head[0] != cfg.unit_id:
            raise ModbusError("unexpected RTU unit id")
        if head[1] & 0x80:
            frame = head + self._read_exact(3, deadline)
        elif head[1] in {1, 2, 3, 4}:
            count = self._read_exact(1, deadline)
            if count[0] > 250:
                raise ModbusError("invalid RTU byte count")
            frame = head + count + self._read_exact(count[0] + 2, deadline)
        elif head[1] in {5, 6, 15, 16}:
            frame = head + self._read_exact(6, deadline)
        else:
            raise ModbusError("unexpected RTU function code")
        self._last_rtu_end = time.monotonic()
        if crc16(frame[:-2]) != frame[-2:]:
            raise ModbusError("RTU CRC mismatch")
        return frame[1:-2]

    def _request(self, function: int, payload: bytes) -> bytes:
        with self._lock:
            try:
                self.connect()
                response = self._exchange(function, payload)
                if response[0] == function | 0x80:
                    if len(response) != 2:
                        raise ModbusError("invalid exception response")
                    raise ModbusException(response[1])
                if response[0] != function:
                    raise ModbusError("unexpected function code")
                return response[1:]
            except ModbusException:
                raise
            except (OSError, ModbusError) as exc:
                self.close()
                if isinstance(exc, ModbusError):
                    raise
                raise ModbusError(f"transport failure: {exc}; writes are never automatically retried") from exc

    def read_bits(self, area: str, address: int, count: int) -> list[bool]:
        area = normalize_area(area)
        if area not in {"coils", "discrete_inputs"}:
            raise AddressError("bit reads require coils or discrete_inputs")
        validate_range(address, count, 2000)
        with self._lock:
            response = self._request(1 if area == "coils" else 2, struct.pack(">HH", address, count))
            if not response or response[0] != (count + 7) // 8 or len(response) != response[0] + 1:
                self.close()
                raise ModbusError("invalid bit response byte count")
            return [bool(response[1 + i // 8] & (1 << (i % 8))) for i in range(count)]

    def read_words(self, area: str, address: int, count: int) -> list[int]:
        area = normalize_area(area)
        if area not in {"holding_registers", "input_registers"}:
            raise AddressError("word reads require holding_registers or input_registers")
        validate_range(address, count, 125)
        with self._lock:
            response = self._request(3 if area == "holding_registers" else 4, struct.pack(">HH", address, count))
            if not response or response[0] != count * 2 or len(response) != 1 + count * 2:
                self.close()
                raise ModbusError("invalid register response byte count")
            return list(struct.unpack(f">{count}H", response[1:]))

    def write_bits(self, area: str, address: int, values: Sequence[bool]) -> None:
        if normalize_area(area) != "coils":
            raise AddressError("only coils can be written as bits")
        values = list(values)
        validate_range(address, len(values), 1968)
        if any(type(v) is not bool for v in values):
            raise AddressError("coil values must be booleans")
        if len(values) == 1:
            payload = struct.pack(">HH", address, 0xFF00 if values[0] else 0)
            function, expected = 5, payload
        else:
            packed = bytearray((len(values) + 7) // 8)
            for i, value in enumerate(values):
                if value:
                    packed[i // 8] |= 1 << (i % 8)
            payload = struct.pack(">HHB", address, len(values), len(packed)) + packed
            function, expected = 15, struct.pack(">HH", address, len(values))
        self._write_checked(function, payload, expected)

    def write_words(self, area: str, address: int, values: Sequence[int]) -> None:
        if normalize_area(area) != "holding_registers":
            raise AddressError("only holding_registers can be written as words")
        values = list(values)
        validate_range(address, len(values), 123)
        if any(type(v) is not int or not 0 <= v <= 65535 for v in values):
            raise AddressError("register values must be integers in 0..65535")
        if len(values) == 1:
            payload = struct.pack(">HH", address, values[0])
            function, expected = 6, payload
        else:
            payload = struct.pack(f">HHB{len(values)}H", address, len(values), len(values) * 2, *values)
            function, expected = 16, struct.pack(">HH", address, len(values))
        self._write_checked(function, payload, expected)

    def _write_checked(self, function: int, payload: bytes, expected: bytes) -> None:
        with self._lock:
            if self._request(function, payload) != expected:
                self.close()
                raise ModbusError("write acknowledgement mismatch; outcome unknown, do not retry blindly")


class ModbusTcpClient(ModbusClient):
    def __init__(self, host: str, port: int = 502, unit_id: int = 1, timeout: float = 3.0):
        if not math.isfinite(timeout):
            raise ValueError("timeout must be finite")
        super().__init__(Settings(host=host, port=port, unit_id=unit_id, timeout=timeout))
