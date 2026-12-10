"""A fake ViewSonic projector speaking the RS-232/LAN Control Protocol V1.5 over TCP.

Implements the commands this integration uses (power, volume, mute, source), from the protocol
spec rather than from the integration's own constants, so tests catch disagreements with the spec.

It also has fault injection for testing error handling, and an optional HTTP control API so tests
running outside the process (the Docker integration suite) can read and change its state.

Standard library only.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from dataclasses import dataclass, field
from typing import Any

_LOGGER = logging.getLogger(__name__)

PACKET_MARKER = 0x14

# Fixed replies from the spec
ACK_REPLY = bytes.fromhex("03 14 00 00 00 14")
DISABLED_REPLY = bytes.fromhex("00 14 00 00 00 14")  # "function disabled (greyed out)"

POWER_CODES = {"off": 0, "on": 1, "warming": 2, "cooling": 3}

SOURCE_CODES = {
    "VGA1": 0x00,
    "HDMI1": 0x03,
    "Composite": 0x05,
    "S-Video": 0x06,
    "HDMI2": 0x07,
    "VGA2": 0x08,
    "HDMI3": 0x09,
    "DVI": 0x0A,
    "Component": 0x0B,
    "HDbaseT": 0x0C,
    "HDMI4/MHL": 0x0E,
    "USB-C": 0x0F,
    "SmartSystem": 0x10,
    "USB1": 0x1A,
    "LAN/WiFi": 0x1B,
    "USBDisplay": 0x1C,
    "USB2": 0x1E,
}
SOURCE_NAMES = {code: name for name, code in SOURCE_CODES.items()}

MAX_VOLUME = 20

# Fault modes, set with MockProjector.fault (or the control API):
FAULTS = {
    None: "Normal operation",
    "silent": "Read commands but never reply (the client times out)",
    "disabled": "Reply 'function disabled' to every command",
    "ack": "Reply 'command accepted' to every command, even queries",
    "garbage": "Reply with bytes that aren't a valid packet header",
    "bad_checksum": "Reply normally but with a wrong checksum",
    "close": "Close the connection when a command arrives",
}


def checksum(packet_without_checksum: bytes) -> int:
    """Low byte of the sum of every byte except the first."""
    return sum(packet_without_checksum[1:]) & 0xFF


def value_reply(value: int) -> bytes:
    """Reply carrying a one-byte value (type 0x05, payload 00 00 <value>)."""
    body = bytes([0x05, PACKET_MARKER, 0x00, 0x03, 0x00, 0x00, 0x00, value])
    return body + bytes([checksum(body)])


@dataclass
class ProjectorState:
    """Everything the fake projector remembers."""

    power: str = "off"
    volume: int = 10
    mute: bool = False
    source: str = "HDMI1"
    fault: str | None = None
    # Seconds spent warming up / cooling down after power on / off (0 = switch immediately)
    warmup: float = 0.0
    cooldown: float = 0.0
    # Hex of every command received, oldest first
    commands: list[str] = field(default_factory=list)


class MockProjector:
    """Fake projector: a TCP control server plus an optional HTTP control API."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self.host = host
        self.port = port
        self.state = ProjectorState()
        self._server: asyncio.Server | None = None
        self._control_server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._transition: asyncio.TimerHandle | None = None
        self.connections = 0  # total connections accepted

    # ----- convenience accessors for in-process tests -----

    @property
    def power(self) -> str:
        return self.state.power

    @power.setter
    def power(self, value: str) -> None:
        if value not in POWER_CODES:
            raise ValueError(f"power must be one of {list(POWER_CODES)}")
        self._cancel_transition()
        self.state.power = value

    @property
    def fault(self) -> str | None:
        return self.state.fault

    @fault.setter
    def fault(self, value: str | None) -> None:
        if value not in FAULTS:
            raise ValueError(f"fault must be one of {list(FAULTS)}")
        self.state.fault = value

    @property
    def commands(self) -> list[bytes]:
        return [bytes.fromhex(c) for c in self.state.commands]

    @property
    def online(self) -> bool:
        return self._server is not None

    # ----- lifecycle -----

    async def start(self) -> None:
        """Start listening for projector control connections."""
        if self._server is not None:
            return
        self._server = await asyncio.start_server(self._handle_client, self.host, self.port)
        # Keep the chosen port so going offline and back online reuses it
        self.port = self._server.sockets[0].getsockname()[1]
        _LOGGER.info("Mock projector listening on %s:%s", self.host, self.port)

    async def stop(self) -> None:
        """Stop listening and drop every connection (the projector 'goes offline')."""
        self._cancel_transition()
        if self._server is not None:
            self._server.close()
            for writer in list(self._writers):
                writer.close()
            await self._server.wait_closed()
            self._server = None
        for writer in list(self._writers):
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()
        self._writers.clear()

    async def drop_connections(self) -> None:
        """Close every open connection but keep listening (like a projector dropping idle clients)."""
        writers = list(self._writers)
        for writer in writers:
            writer.close()
        for writer in writers:
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()

    async def start_control_api(self, host: str = "127.0.0.1", port: int = 0) -> int:
        """Start the HTTP control API; returns its port."""
        self._control_server = await asyncio.start_server(self._handle_http, host, port)
        port = self._control_server.sockets[0].getsockname()[1]
        _LOGGER.info("Mock projector control API on %s:%s", host, port)
        return port

    async def close(self) -> None:
        """Stop everything."""
        await self.stop()
        if self._control_server is not None:
            self._control_server.close()
            await self._control_server.wait_closed()
            self._control_server = None

    def reset(self) -> None:
        """Back to defaults: off, no fault, empty command log."""
        self._cancel_transition()
        self.state = ProjectorState()

    # ----- protocol -----

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        self.connections += 1
        try:
            while True:
                packet = await self._read_packet(reader)
                if packet is None:
                    break
                self.state.commands.append(packet.hex(" "))
                reply = self._reply_for(packet)
                if reply is None:
                    if self.state.fault == "close":
                        break
                    continue  # silent
                writer.write(reply)
                await writer.drain()
        except ConnectionError:
            pass
        finally:
            self._writers.discard(writer)
            writer.close()

    @staticmethod
    async def _read_packet(reader: asyncio.StreamReader) -> bytes | None:
        """Read one framed packet, or None when the client disconnects."""
        try:
            header = await reader.readexactly(5)
            length = int.from_bytes(header[3:5], "little")
            rest = await reader.readexactly(length + 1)
        except asyncio.IncompleteReadError:
            return None
        return header + rest

    def _reply_for(self, packet: bytes) -> bytes | None:
        """Process a command packet and return the reply (None = send nothing)."""
        fault = self.state.fault
        if fault in ("silent", "close"):
            return None
        if fault == "disabled":
            return DISABLED_REPLY
        if fault == "ack":
            return ACK_REPLY
        if fault == "garbage":
            return b"\xff" * 5

        reply = self._process(packet)
        if fault == "bad_checksum":
            reply = reply[:-1] + bytes([(reply[-1] + 1) & 0xFF])
        return reply

    def _process(self, packet: bytes) -> bytes:
        if packet[1] != PACKET_MARKER or checksum(packet[:-1]) != packet[-1]:
            _LOGGER.warning("Bad packet: %s", packet.hex(" "))
            return DISABLED_REPLY
        kind, payload = packet[0], packet[5:-1]
        if kind == 0x06 and len(payload) == 4 and payload[0] == 0x34:
            return self._write(payload[1], payload[2], payload[3])
        if kind == 0x07 and len(payload) == 5 and payload[0] == 0x34:
            return self._read(payload[3], payload[4])
        _LOGGER.warning("Unsupported command: %s", packet.hex(" "))
        return DISABLED_REPLY

    def _write(self, a: int, b: int, c: int) -> bytes:
        s = self.state
        if a == 0x11:  # power: 34 11 00 00 = on, 34 11 01 00 = off
            return self._set_power(on=(b == 0x00))
        # Everything else is greyed out unless the projector is fully on
        if s.power != "on":
            return DISABLED_REPLY
        if a == 0x14 and b == 0x00:  # mute: 34 14 00 <0|1>
            s.mute = bool(c)
        elif a == 0x13 and b == 0x2A:  # volume: 34 13 2A <0-20>
            if c > MAX_VOLUME:
                return DISABLED_REPLY
            s.volume = c
        elif a == 0x13 and b == 0x01:  # source: 34 13 01 <code>
            if c not in SOURCE_NAMES:
                return DISABLED_REPLY
            s.source = SOURCE_NAMES[c]
        else:
            return DISABLED_REPLY
        return ACK_REPLY

    def _read(self, a: int, b: int) -> bytes:
        s = self.state
        if (a, b) == (0x11, 0x00):
            return value_reply(POWER_CODES[s.power])
        if s.power != "on":
            return DISABLED_REPLY
        if (a, b) == (0x14, 0x00):
            return value_reply(int(s.mute))
        if (a, b) == (0x14, 0x03):
            return value_reply(s.volume)
        if (a, b) == (0x13, 0x01):
            return value_reply(SOURCE_CODES[s.source])
        return DISABLED_REPLY

    def _set_power(self, on: bool) -> bytes:
        s = self.state
        if on:
            if s.power in ("on", "warming"):
                return ACK_REPLY
            if s.power == "cooling":
                return DISABLED_REPLY  # can't turn on while cooling down
            self._enter("warming", "on", s.warmup)
        else:
            if s.power in ("off", "cooling"):
                return ACK_REPLY
            if s.power == "warming":
                return DISABLED_REPLY  # can't turn off while warming up
            self._enter("cooling", "off", s.cooldown)
        return ACK_REPLY

    def _enter(self, transitional: str, final: str, duration: float) -> None:
        self._cancel_transition()
        if duration <= 0:
            self.state.power = final
            return
        self.state.power = transitional

        def finish() -> None:
            self._transition = None
            self.state.power = final

        self._transition = asyncio.get_running_loop().call_later(duration, finish)

    def _cancel_transition(self) -> None:
        if self._transition is not None:
            self._transition.cancel()
            self._transition = None

    # ----- HTTP control API -----

    async def _handle_http(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = (await reader.readline()).decode().split()
            headers = {}
            while (line := (await reader.readline()).decode().strip()) != "":
                key, _, value = line.partition(":")
                headers[key.strip().lower()] = value.strip()
            body = await reader.readexactly(int(headers.get("content-length", 0)))
            method, path = request_line[0], request_line[1]
            status, payload = await self._route(method, path, json.loads(body) if body else {})
        except Exception as err:  # noqa: BLE001 - report any bad request to the caller
            status, payload = 400, {"error": str(err)}
        data = json.dumps(payload).encode()
        writer.write(
            f"HTTP/1.1 {status} {'OK' if status == 200 else 'Error'}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode()
            + data
        )
        await writer.drain()
        writer.close()

    async def _route(self, method: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if path == "/state" and method == "GET":
            return 200, self.snapshot()
        if path == "/state" and method in ("POST", "PUT", "PATCH"):
            self.update(body)
            return 200, self.snapshot()
        if path == "/reset" and method == "POST":
            self.reset()
            return 200, self.snapshot()
        if path == "/offline" and method == "POST":
            await self.stop()
            return 200, self.snapshot()
        if path == "/drop" and method == "POST":
            await self.drop_connections()
            return 200, self.snapshot()
        if path == "/online" and method == "POST":
            await self.start()
            return 200, self.snapshot()
        if path == "/health":
            return 200, {"ok": True}
        return 404, {"error": f"No route for {method} {path}"}

    def snapshot(self) -> dict[str, Any]:
        """JSON-friendly view of the current state."""
        s = self.state
        return {
            "power": s.power,
            "volume": s.volume,
            "mute": s.mute,
            "source": s.source,
            "fault": s.fault,
            "warmup": s.warmup,
            "cooldown": s.cooldown,
            "online": self.online,
            "connections": self.connections,
            "commands": list(s.commands),
        }

    def update(self, values: dict[str, Any]) -> None:
        """Change state from a dict (the control API's POST /state body)."""
        for key, value in values.items():
            if key == "power":
                self.power = value
            elif key == "fault":
                self.fault = value
            elif key == "volume":
                if not 0 <= int(value) <= MAX_VOLUME:
                    raise ValueError(f"volume must be 0-{MAX_VOLUME}")
                self.state.volume = int(value)
            elif key == "mute":
                self.state.mute = bool(value)
            elif key == "source":
                if value not in SOURCE_CODES:
                    raise ValueError(f"source must be one of {list(SOURCE_CODES)}")
                self.state.source = value
            elif key in ("warmup", "cooldown"):
                setattr(self.state, key, float(value))
            elif key == "commands" and value == []:
                self.state.commands.clear()
            else:
                raise ValueError(f"Unknown or read-only field: {key}")
