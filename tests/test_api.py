"""Tests for the LAN control client (api.py): framing, checksums, timeouts and reconnects."""

from __future__ import annotations

import asyncio
import logging
import socket
import threading
from unittest.mock import patch

import pytest

from custom_components.viewsonic_projector.api import (
    ProtocolError,
    ViewSonicClient,
    async_can_connect,
    bytes_to_readable_string,
    send_recv,
)
from mock_projector import MockProjector

from .conftest import HOST

POWER_QUERY = bytes.fromhex("07 14 00 05 00 34 00 00 11 00 5E")
POWER_ON_REPLY = bytes.fromhex("05 14 00 03 00 00 00 01 18")
POWER_OFF_REPLY = bytes.fromhex("05 14 00 03 00 00 00 00 17")
ACK = bytes.fromhex("03 14 00 00 00 14")


@pytest.fixture
def sock_pair():
    """A connected socket pair: (client side, fake projector side)."""
    client, server = socket.socketpair()
    client.settimeout(0.3)
    yield client, server
    client.close()
    server.close()


# ----- send_recv: reading one reply from a byte stream -----


def test_send_recv_reads_one_packet(sock_pair) -> None:
    client, server = sock_pair
    server.sendall(POWER_ON_REPLY)
    assert send_recv(client, POWER_QUERY) == POWER_ON_REPLY
    assert server.recv(64) == POWER_QUERY


def test_send_recv_leaves_next_packet_in_buffer(sock_pair) -> None:
    """Two replies arriving together are read one at a time."""
    client, server = sock_pair
    server.sendall(POWER_ON_REPLY + ACK)
    assert send_recv(client, POWER_QUERY) == POWER_ON_REPLY
    assert send_recv(client, POWER_QUERY) == ACK


def test_send_recv_reassembles_split_packet(sock_pair) -> None:
    client, server = sock_pair
    for part in (POWER_ON_REPLY[:2], POWER_ON_REPLY[2:6], POWER_ON_REPLY[6:]):
        server.sendall(part)
    assert send_recv(client, POWER_QUERY) == POWER_ON_REPLY


def test_send_recv_closed_connection(sock_pair) -> None:
    """Closed before any reply: a plain connection error (safe to retry)."""
    client, server = sock_pair
    server.shutdown(socket.SHUT_WR)
    with pytest.raises(ConnectionError, match="closed") as err:
        send_recv(client, POWER_QUERY)
    assert not isinstance(err.value, ProtocolError)


def test_send_recv_closed_mid_reply(sock_pair) -> None:
    """Closed partway through a reply: a protocol error (the projector saw the command)."""
    client, server = sock_pair
    server.sendall(POWER_ON_REPLY[:6])
    server.shutdown(socket.SHUT_WR)
    with pytest.raises(ProtocolError, match="closed"):
        send_recv(client, POWER_QUERY)


def test_send_recv_closed_mid_header(sock_pair) -> None:
    client, server = sock_pair
    server.sendall(POWER_ON_REPLY[:3])
    server.shutdown(socket.SHUT_WR)
    with pytest.raises(ProtocolError, match="closed"):
        send_recv(client, POWER_QUERY)


def test_send_recv_bad_header(sock_pair) -> None:
    client, server = sock_pair
    server.sendall(b"\xff" * 5)
    with pytest.raises(ProtocolError, match="Malformed"):
        send_recv(client, POWER_QUERY)


def test_send_recv_oversized_length(sock_pair) -> None:
    client, server = sock_pair
    server.sendall(bytes.fromhex("05 14 00 ff 00"))
    with pytest.raises(ProtocolError, match="Malformed"):
        send_recv(client, POWER_QUERY)


def test_send_recv_bad_checksum(sock_pair) -> None:
    client, server = sock_pair
    server.sendall(POWER_ON_REPLY[:-1] + b"\x00")
    with pytest.raises(ProtocolError, match="checksum"):
        send_recv(client, POWER_QUERY)


def test_send_recv_timeout(sock_pair) -> None:
    client, _ = sock_pair
    with pytest.raises(TimeoutError):
        send_recv(client, POWER_QUERY)


def test_bytes_to_readable_string() -> None:
    assert bytes_to_readable_string(b"\x03\x14") == "0x03 0x14"
    assert bytes_to_readable_string(None) == ""


# ----- ViewSonicClient against the mock projector -----


@pytest.fixture
async def client(projector: MockProjector):
    client = ViewSonicClient(HOST, projector.port, 0.3)
    yield client
    client.close()


async def test_client_send(client: ViewSonicClient, projector: MockProjector) -> None:
    assert not client.is_connected
    assert await client.async_send(POWER_QUERY) == POWER_OFF_REPLY
    assert client.is_connected
    # The connection is reused
    assert await client.async_send(POWER_QUERY) == POWER_OFF_REPLY
    assert projector.connections == 1


async def test_client_connect_refused(projector: MockProjector) -> None:
    await projector.stop()
    client = ViewSonicClient(HOST, projector.port, 0.3)
    assert await client.async_send(POWER_QUERY) is None
    assert not client.is_connected


@pytest.mark.parametrize(
    ("fault", "sent"),
    [
        ("silent", 1),  # timeouts aren't retried
        ("garbage", 1),  # nor bad replies: the projector may have run the command
        ("bad_checksum", 1),
        ("close", 2),  # no reply on a reused connection: retried once on a fresh one
    ],
)
async def test_client_fault_disconnects_then_recovers(
    client: ViewSonicClient, projector: MockProjector, fault: str, sent: int
) -> None:
    """Any bad or missing reply drops the connection; the next command reconnects."""
    assert await client.async_send(POWER_QUERY) == POWER_OFF_REPLY
    projector.fault = fault
    assert await client.async_send(POWER_QUERY) is None
    assert not client.is_connected
    assert len(projector.commands) == 1 + sent

    projector.fault = None
    assert await client.async_send(POWER_QUERY) == POWER_OFF_REPLY
    assert projector.connections == 1 + sent


async def test_client_retries_dropped_connection(
    client: ViewSonicClient, projector: MockProjector, caplog: pytest.LogCaptureFixture
) -> None:
    """A connection the projector dropped while idle is replaced without failing the command."""
    assert await client.async_send(POWER_QUERY) == POWER_OFF_REPLY
    await projector.drop_connections()
    await asyncio.sleep(0.05)  # let the close reach the client's socket
    assert await client.async_send(POWER_QUERY) == POWER_OFF_REPLY
    assert client.is_connected
    assert projector.connections == 2
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_client_fresh_connection_not_retried(client: ViewSonicClient, projector: MockProjector) -> None:
    """A failure on a connection opened for this command isn't retried (the projector is refusing it)."""
    projector.fault = "close"
    assert await client.async_send(POWER_QUERY) is None
    assert projector.connections == 1
    assert len(projector.commands) == 1


async def test_client_timeout_does_not_desync(client: ViewSonicClient, projector: MockProjector) -> None:
    """A late reply to a timed-out command must not be read as the reply to the next one."""
    projector.fault = "silent"
    assert await client.async_send(POWER_QUERY) is None
    projector.fault = None
    projector.power = "on"
    assert await client.async_send(POWER_QUERY) == POWER_ON_REPLY


async def test_client_close_interrupts_command(client: ViewSonicClient, projector: MockProjector) -> None:
    """close() wakes a command blocked waiting for a reply, and stops reconnects."""
    projector.fault = "silent"
    await client.async_send(POWER_QUERY)  # connect; times out
    task = asyncio.create_task(client.async_send(POWER_QUERY))
    await asyncio.sleep(0.05)
    client.close()
    assert await asyncio.wait_for(task, 0.2) is None
    assert client.closed

    projector.fault = None
    connections = projector.connections
    assert await client.async_send(POWER_QUERY) is None
    assert projector.connections == connections


async def test_async_can_connect(projector: MockProjector) -> None:
    assert await async_can_connect(HOST, projector.port, 0.3)
    await projector.stop()
    assert not await async_can_connect(HOST, projector.port, 0.3)


async def test_client_close_during_connect(projector: MockProjector) -> None:
    """A connection that completes after close() is closed, not used (e.g. unload mid-connect)."""
    client = ViewSonicClient(HOST, projector.port, 0.3)
    connecting, release = threading.Event(), threading.Event()
    created: list[socket.socket] = []
    real_connect = socket.create_connection  # the patch below replaces it on the shared module

    def slow_connect(*args, **kwargs) -> socket.socket:
        connecting.set()
        release.wait(2)
        created.append(real_connect(*args, **kwargs))
        return created[0]

    with patch("custom_components.viewsonic_projector.api.socket.create_connection", slow_connect):
        task = asyncio.create_task(client.async_send(POWER_QUERY))
        assert await asyncio.to_thread(connecting.wait, 2)
        client.close()
        release.set()
        assert await asyncio.wait_for(task, 2) is None

    assert not client.is_connected
    assert created[0].fileno() == -1  # the late socket was closed
    assert projector.commands == []  # and nothing was sent on it
