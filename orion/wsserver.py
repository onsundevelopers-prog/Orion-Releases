"""A small RFC 6455 WebSocket server, standard library only.

Only what Orion needs: one text message at a time, fragmentation, ping/pong and
a clean close. No extensions, no compression.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import struct
from typing import Any, Awaitable, Callable, Optional

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 4 * 1024 * 1024
OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


class WebSocketError(RuntimeError):
    pass


class WebSocketConnection:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, peer: str = "") -> None:
        self.reader = reader
        self.writer = writer
        self.peer = peer
        self.closed = False
        self.headers: dict[str, str] = {}

    async def handshake(self, allowed_origins: Optional[Callable[[str], bool]] = None) -> None:
        try:
            request = await asyncio.wait_for(self.reader.readuntil(b"\r\n\r\n"), timeout=10)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError) as exc:
            raise WebSocketError("incomplete handshake") from exc
        lines = request.decode("latin-1").split("\r\n")
        if not lines or not lines[0].startswith("GET "):
            await self._reject(400, "Bad Request")
            raise WebSocketError("not a GET request")
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                key, _, value = line.partition(":")
                headers[key.strip().lower()] = value.strip()
        self.headers = headers
        if headers.get("upgrade", "").lower() != "websocket":
            await self._reject(400, "Bad Request")
            raise WebSocketError("missing Upgrade: websocket")
        key = headers.get("sec-websocket-key")
        if not key:
            await self._reject(400, "Bad Request")
            raise WebSocketError("missing Sec-WebSocket-Key")
        origin = headers.get("origin", "")
        if allowed_origins is not None and origin and not allowed_origins(origin):
            await self._reject(403, "Forbidden")
            raise WebSocketError(f"origin rejected: {origin}")
        accept = base64.b64encode(hashlib.sha1((key + GUID).encode("ascii")).digest()).decode("ascii")
        response = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        )
        self.writer.write(response.encode("ascii"))
        await self.writer.drain()

    async def _reject(self, code: int, reason: str) -> None:
        try:
            self.writer.write(f"HTTP/1.1 {code} {reason}\r\nConnection: close\r\nContent-Length: 0\r\n\r\n".encode())
            await self.writer.drain()
        except (ConnectionError, OSError):
            pass
        self.writer.close()

    async def recv(self) -> Optional[str]:
        """Return the next text message, or None when the peer closes."""
        parts: list[bytes] = []
        opcode: Optional[int] = None
        while True:
            try:
                first = await self.reader.readexactly(2)
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                return None
            byte1, byte2 = first[0], first[1]
            fin = bool(byte1 & 0x80)
            frame_opcode = byte1 & 0x0F
            masked = bool(byte2 & 0x80)
            length = byte2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", await self.reader.readexactly(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", await self.reader.readexactly(8))[0]
            if length > MAX_MESSAGE:
                await self.close(1009, "message too big")
                return None
            mask = await self.reader.readexactly(4) if masked else b""
            payload = await self.reader.readexactly(length) if length else b""
            if masked:
                payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
            if frame_opcode == OP_CLOSE:
                await self.close(1000, "")
                return None
            if frame_opcode == OP_PING:
                await self._send_frame(OP_PONG, payload)
                continue
            if frame_opcode == OP_PONG:
                continue
            if frame_opcode in (OP_TEXT, OP_BINARY):
                opcode = frame_opcode
                parts = [payload]
            elif frame_opcode == OP_CONT:
                parts.append(payload)
            else:
                continue
            if fin:
                if parts:
                    return b"".join(parts).decode("utf-8", "replace")
                return ""

    async def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self.closed:
            raise WebSocketError("the socket is closed")
        header = bytearray([0x80 | opcode])
        length = len(payload)
        if length < 126:
            header.append(length)
        elif length < 65536:
            header.append(126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(127)
            header.extend(struct.pack("!Q", length))
        self.writer.write(bytes(header) + payload)
        await self.writer.drain()

    async def send_json(self, payload: Any) -> None:
        await self._send_frame(OP_TEXT, json.dumps(payload, default=str).encode("utf-8"))

    async def close(self, code: int = 1000, reason: str = "") -> None:
        if self.closed:
            return
        self.closed = True
        try:
            await self._send_frame(OP_CLOSE, struct.pack("!H", code) + reason.encode("utf-8")[:120])
        except (WebSocketError, ConnectionError, OSError):
            pass
        try:
            self.writer.close()
        except OSError:
            pass
