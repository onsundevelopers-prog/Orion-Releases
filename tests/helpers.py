"""Shared test helpers: temporary homes, configs and a tiny WebSocket client."""

from __future__ import annotations

import base64
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path

from orion.config import Config


class TempHome(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self._old_home = os.environ.get("ORION_HOME")
        os.environ["ORION_HOME"] = str(self.home)

    def tearDown(self) -> None:
        if self._old_home is None:
            os.environ.pop("ORION_HOME", None)
        else:
            os.environ["ORION_HOME"] = self._old_home
        self._tmp.cleanup()

    def config(self, **overrides) -> Config:
        config = Config()
        config.set("tools.allow_local_http", True)
        config.set("tools.root", str(self.home / "workspace"))
        for key, value in overrides.items():
            config.set(key.replace("__", "."), value)
        return config


async def ws_connect(host: str, port: int):
    import asyncio

    reader, writer = await asyncio.open_connection(host, port)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    request = (
        f"GET / HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
    )
    writer.write(request.encode("ascii"))
    await writer.drain()
    response = await reader.readuntil(b"\r\n\r\n")
    if b"101" not in response:
        raise AssertionError(f"handshake failed: {response!r}")
    return reader, writer


async def ws_send(writer, payload) -> None:
    body = json.dumps(payload).encode("utf-8")
    mask = os.urandom(4)
    header = bytearray([0x81])
    if len(body) < 126:
        header.append(0x80 | len(body))
    elif len(body) < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", len(body)))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", len(body)))
    header.extend(mask)
    header.extend(bytes(byte ^ mask[index % 4] for index, byte in enumerate(body)))
    writer.write(bytes(header))
    await writer.drain()


async def ws_recv(reader):
    import asyncio

    first = await asyncio.wait_for(reader.readexactly(2), timeout=10)
    opcode = first[0] & 0x0F
    length = first[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]
    payload = await reader.readexactly(length) if length else b""
    if opcode == 0x8:
        return None
    return json.loads(payload.decode("utf-8"))


async def ws_wait_for(reader, kind: str, limit: int = 20):
    for _ in range(limit):
        message = await ws_recv(reader)
        if message is None:
            raise AssertionError("the socket closed early")
        if message.get("type") == kind:
            return message
    raise AssertionError(f"never saw a {kind} message")
