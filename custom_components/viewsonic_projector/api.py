"""LAN control client for ViewSonic projectors.

Standard library only (no Home Assistant imports), so it can be tested on its own.
"""
from __future__ import annotations

import asyncio
import logging
import socket
from functools import partial

_LOGGER = logging.getLogger(__name__)

# Every packet is: type, 0x14, 0x00, payload length (2 bytes, little-endian), payload, checksum
PACKET_HEADER_LEN = 5
PACKET_MARKER = 0x14
MAX_PAYLOAD_LEN = 64


class ProtocolError(ConnectionError):
    """The projector replied, but the reply was unusable (the command may have run)."""


def bytes_to_readable_string(data: bytes | None) -> str:
    """Format bytes as space-separated hex for logging."""
    if data is None:
        return ''
    return ' '.join(format(d, '#04x') for d in data)


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    """Blocking read of exactly `size` bytes."""
    data = b''
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            if data:
                # Part of a reply arrived, so the projector saw the command
                raise ProtocolError('Connection closed by projector mid-reply')
            raise ConnectionError('Connection closed by projector')
        data += chunk
    return data


def send_recv(sock: socket.socket, command: bytes) -> bytes:
    """Blocking send, then read one complete, checksum-verified response packet."""
    sock.sendall(command)
    header = _recv_exact(sock, PACKET_HEADER_LEN)
    payload_len = int.from_bytes(header[3:5], 'little')
    if header[1] != PACKET_MARKER or payload_len > MAX_PAYLOAD_LEN:
        # Not the start of a packet; the stream is out of sync
        raise ProtocolError(f'Malformed response header: {bytes_to_readable_string(header)}')
    try:
        packet = header + _recv_exact(sock, payload_len + 1)  # payload + checksum
    except ConnectionError as err:
        raise ProtocolError(f'Connection closed mid-reply: {err}') from err
    # Checksum is the low byte of the sum of every byte except the first and the checksum itself
    if sum(packet[1:-1]) & 0xFF != packet[-1]:
        raise ProtocolError(f'Bad checksum in response: {bytes_to_readable_string(packet)}')
    return packet


async def async_can_connect(host: str, port: int, socket_timeout: float) -> bool:
    """Return True if the projector's control port accepts a connection."""
    try:
        sock = await asyncio.get_running_loop().run_in_executor(
            None, partial(socket.create_connection, (host, port), timeout=socket_timeout)
        )
    except OSError as err:
        _LOGGER.debug('Cannot connect to projector at %s: %s', host, err)
        return False
    sock.close()
    return True


class ViewSonicClient:
    """Persistent connection to one projector. Commands are sent one at a time."""

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self._host = host
        self._port = port
        self._timeout = timeout
        self._sock: socket.socket | None = None
        self._lock = asyncio.Lock()
        # Set by close(); stops in-flight commands from reconnecting
        self._closed = False

    @property
    def host(self) -> str:
        """Projector host."""
        return self._host

    @property
    def is_connected(self) -> bool:
        """Return True while the socket is open."""
        return self._sock is not None

    @property
    def closed(self) -> bool:
        """Return True once close() has been called."""
        return self._closed

    async def async_send(self, command: bytes) -> bytes | None:
        """Send a command and return the projector's reply, or None on failure."""
        async with self._lock:
            # A reused connection may have been dropped by the projector since the last command
            # (some close idle connections, or reset them in standby). Retry once on a fresh one.
            for attempt in range(2):
                reused = self._sock is not None
                await self._async_connect()
                if self._sock is None:
                    return None

                loop = asyncio.get_running_loop()
                try:
                    return await loop.run_in_executor(None, send_recv, self._sock, command)
                except TimeoutError:
                    # Reconnect so a late reply to this command can't be read as the reply to the next one
                    # Debug only: a projector that stops answering would log this on every poll, and the
                    # media player already logs once when it becomes unavailable
                    _LOGGER.debug('Command (%s) timed out; reconnecting', bytes_to_readable_string(command))
                    self._disconnect()
                    return None
                except ProtocolError as err:
                    # The projector answered, so it may have run the command; don't send it again
                    _LOGGER.debug('Bad reply to command (%s): %s', bytes_to_readable_string(command), err)
                    self._disconnect()
                    return None
                except OSError as err:
                    self._disconnect()
                    if self._closed:
                        return None
                    if reused and attempt == 0:
                        # No reply at all, e.g. connection reset or broken pipe: the projector most likely
                        # dropped the idle connection before this command arrived, so it didn't run
                        _LOGGER.debug(
                            'Connection lost on command (%s): %s; reconnecting and retrying',
                            bytes_to_readable_string(command),
                            err,
                        )
                        continue
                    # Debug only, like timeouts: the media player logs outages once
                    _LOGGER.debug('Socket error on command (%s): %s', bytes_to_readable_string(command), err)
                    return None
            return None

    def close(self) -> None:
        """Close the connection for good; later commands fail without reconnecting."""
        self._closed = True
        self._disconnect()

    async def _async_connect(self) -> None:
        """Open the connection if it isn't open."""
        if self._sock is not None or self._closed:
            return
        try:
            sock = await asyncio.get_running_loop().run_in_executor(
                None, partial(socket.create_connection, (self._host, self._port), timeout=self._timeout)
            )
        except OSError as err:
            _LOGGER.debug('Failed to connect to projector at %s: %s', self._host, err)
            return
        if self._closed:
            # close() ran while connecting (e.g. the entry unloaded); don't keep the connection,
            # since many projectors accept only one and the reloaded entry needs it
            sock.close()
            return
        self._sock = sock

    def _disconnect(self) -> None:
        """Close the socket if it's open."""
        if self._sock is None:
            return
        try:
            # shutdown() wakes a recv() blocked in the executor; close() alone may not
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass
        self._sock = None
