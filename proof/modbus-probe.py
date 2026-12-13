"""Probe the simulator's real Modbus/TCP handler with hostile frames.

Imports `upstream/orion_pqc_server.py` with its unrelated dependencies
(websockets, alfred_voice) stubbed out, starts the actual `handle_modbus_client`
on a loopback port, and sends frames a misbehaving or malicious client could
send. Every result below is observed behaviour, not speculation.

    python3 proof/modbus-probe.py
"""

import asyncio
import struct
import sys
import types

# --- stub only what we are not testing -------------------------------------
ws = types.ModuleType("websockets")
ws_asyncio = types.ModuleType("websockets.asyncio")
ws_server = types.ModuleType("websockets.asyncio.server")


async def _serve(*args, **kwargs):
    raise RuntimeError("websocket server not used in this probe")


ws_server.serve = _serve
ws_exc = types.ModuleType("websockets.exceptions")


class ConnectionClosed(Exception):
    pass


ws_exc.ConnectionClosed = ConnectionClosed
sys.modules.update(
    {
        "websockets": ws,
        "websockets.asyncio": ws_asyncio,
        "websockets.asyncio.server": ws_server,
        "websockets.exceptions": ws_exc,
    }
)

voice = types.ModuleType("alfred_voice")
voice.DEFAULT_PERSONA = "alfred"


class VoiceEngine:
    def status(self):
        return {}

    async def warmup(self):
        return None

    async def stream(self, text, persona):
        return
        yield  # pragma: no cover


voice.VoiceEngine = VoiceEngine
voice.normalize_persona = lambda value: value
voice.persona_command = lambda value: None
sys.modules["alfred_voice"] = voice

sys.path.insert(0, "upstream")
import orion_pqc_server as srv  # noqa: E402


def mbap(transaction, unit, pdu):
    return struct.pack(">HHHB", transaction, 0, len(pdu) + 1, unit) + pdu


async def probe(port, label, frame, timeout=1.0):
    """Send `frame`, report what came back."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(frame)
    await writer.drain()
    outcome = ""
    try:
        data = await asyncio.wait_for(reader.read(200000), timeout)
        if not data:
            outcome = "NO REPLY - server closed the connection"
        else:
            outcome = f"{len(data)} bytes"
    except asyncio.TimeoutError:
        outcome = "NO REPLY - client would hang until its own timeout"
    except ConnectionResetError:
        outcome = "NO REPLY - server reset the connection"
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
    print(f"  {label:<52} {outcome}")
    return outcome


async def main():
    server = await asyncio.start_server(srv.handle_modbus_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    print(f"handler under test: upstream/orion_pqc_server.py handle_modbus_client (port {port})")
    print("baseline registers:", srv.REGISTERS[1:5])

    print("\n[A] Well-formed traffic")
    await probe(port, "FC3 read 1 register (reg 1)", mbap(1, 1, struct.pack(">BHH", 3, 1, 1)))
    await probe(port, "FC6 write reg 3 = 88 then read it back",
                mbap(2, 1, struct.pack(">BHH", 6, 3, 88)))
    await probe(port, "FC3 read back reg 3", mbap(3, 1, struct.pack(">BHH", 3, 3, 1)))

    print("\n[B] Function codes the simulator does not implement")
    await probe(port, "FC 0x05 write single coil", mbap(4, 1, struct.pack(">BHH", 5, 0, 0xFF00)))
    await probe(port, "FC 0x0F write multiple coils", mbap(5, 1, struct.pack(">BHHB", 0x0F, 0, 8, 1) + b"\xff"))
    await probe(port, "FC 0x2B (unknown)", mbap(6, 1, b"\x2b"))

    print("\n[C] Malformed MBAP length field")
    await probe(port, "length = 0 (illegal: unit id only)", struct.pack(">HHHB", 7, 0, 0, 1))
    await probe(port, "length = 1 (empty PDU)", struct.pack(">HHHB", 8, 0, 1, 1))
    await probe(port, "length = 0xFFFF, no body", struct.pack(">HHHB", 9, 0, 0xFFFF, 1))

    print("\n[D] Out-of-range and oversized requests")
    await probe(port, "FC3 start=65535 count=1 (register does not exist)",
                mbap(10, 1, struct.pack(">BHH", 3, 0xFFFF, 1)))
    await probe(port, "FC3 start=0 count=65535 (spec max is 125)",
                mbap(11, 1, struct.pack(">BHH", 3, 0, 0xFFFF)))
    await probe(port, "FC16 count=2 but byte count=1 and 2 bytes of data",
                mbap(12, 1, struct.pack(">BHHB", 16, 1, 2, 1) + b"\x00\x01"))
    await probe(port, "FC16 count=2, byte count=4, only 2 bytes sent",
                mbap(13, 1, struct.pack(">BHHB", 16, 1, 2, 4) + b"\x00\x01"))

    print("\n[E] State after the malformed writes")
    print("  registers 1-4:", srv.REGISTERS[1:5])
    print("  registers 10-14:", srv.REGISTERS[10:15])

    server.close()
    await server.wait_closed()


asyncio.run(main())
