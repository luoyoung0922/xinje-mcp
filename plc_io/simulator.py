from __future__ import annotations

import argparse
import socketserver
import struct
import threading
from contextlib import contextmanager

from .modbus import ModbusException


class Memory:
    """Four independent 65536-address areas. Demo mapping is NOT a hardware profile."""

    def __init__(self):
        self.lock = threading.RLock()
        self.areas = {
            "coils": [False] * 65536,
            "discrete_inputs": [False] * 65536,
            "holding_registers": [0] * 65536,
            "input_registers": [0] * 65536,
        }
        self.areas["discrete_inputs"][0:4] = [True, False, True, False]
        self.areas["holding_registers"][0:4] = [123, 65535, 0x4148, 0]  # uint16, int16=-1, float32=12.5
        self.areas["input_registers"][0:2] = [250, 500]

    def process(self, pdu: bytes) -> bytes:
        function = pdu[0]
        try:
            with self.lock:
                return bytes([function]) + self._execute(function, pdu[1:])
        except ModbusException as exc:
            return bytes([function | 0x80, exc.code])
        except (struct.error, ValueError, IndexError):
            return bytes([function | 0x80, 3])

    def _execute(self, function: int, payload: bytes) -> bytes:
        if function in {1, 2, 3, 4}:
            if len(payload) != 4:
                raise ModbusException(3)
            address, count = struct.unpack(">HH", payload)
            if not 1 <= count <= (2000 if function <= 2 else 125):
                raise ModbusException(3)
            if address + count > 65536:
                raise ModbusException(2)
            area = {1: "coils", 2: "discrete_inputs", 3: "holding_registers", 4: "input_registers"}[function]
            values = self.areas[area][address : address + count]
            if function <= 2:
                data = bytearray((count + 7) // 8)
                for i, value in enumerate(values):
                    if value:
                        data[i // 8] |= 1 << (i % 8)
                return bytes([len(data)]) + data
            return bytes([count * 2]) + struct.pack(f">{count}H", *values)
        if function in {5, 6}:
            if len(payload) != 4:
                raise ModbusException(3)
            address, value = struct.unpack(">HH", payload)
            if function == 5:
                if value not in {0, 0xFF00}:
                    raise ModbusException(3)
                self.areas["coils"][address] = value == 0xFF00
            else:
                self.areas["holding_registers"][address] = value
            return payload
        if function in {15, 16}:
            if len(payload) < 5:
                raise ModbusException(3)
            address, count, size = struct.unpack(">HHB", payload[:5])
            if not 1 <= count <= (1968 if function == 15 else 123):
                raise ModbusException(3)
            if address + count > 65536:
                raise ModbusException(2)
            expected = (count + 7) // 8 if function == 15 else count * 2
            if size != expected or len(payload) != 5 + size:
                raise ModbusException(3)
            if function == 15:
                self.areas["coils"][address : address + count] = [
                    bool(payload[5 + i // 8] & (1 << (i % 8))) for i in range(count)
                ]
            else:
                self.areas["holding_registers"][address : address + count] = struct.unpack(f">{count}H", payload[5:])
            return struct.pack(">HH", address, count)
        raise ModbusException(1)


def _recv(stream, size):
    result = bytearray()
    while len(result) < size:
        data = stream.recv(size - len(result))
        if not data:
            return None
        result.extend(data)
    return bytes(result)


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(60)
        try:
            while True:
                header = _recv(self.request, 7)
                if header is None:
                    return
                tx, protocol, length, unit = struct.unpack(">HHHB", header)
                if protocol or not 2 <= length <= 254:
                    return
                pdu = _recv(self.request, length - 1)
                if pdu is None:
                    return
                # Wrong-unit requests do not get a response.
                if unit != self.server.unit_id:
                    continue
                response = self.server.memory.process(pdu)
                self.request.sendall(struct.pack(">HHHB", tx, 0, len(response) + 1, unit) + response)
        except (TimeoutError, OSError):
            return


class Simulator(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address=("127.0.0.1", 1502), unit_id=1):
        self.memory = Memory()
        self.unit_id = unit_id
        super().__init__(address, Handler)


@contextmanager
def running_simulator(port=0):
    server = Simulator(("127.0.0.1", port))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def main():
    parser = argparse.ArgumentParser(description="Local Modbus TCP simulator; no real PLC required")
    parser.add_argument("--port", type=int, default=1502)
    parser.add_argument("--unit-id", type=int, default=1, choices=range(1, 248), metavar="1..247")
    args = parser.parse_args()
    with Simulator(("127.0.0.1", args.port), args.unit_id) as server:
        print(f"Demo simulator on 127.0.0.1:{server.server_address[1]} unit={args.unit_id}. Ctrl+C to stop.")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
