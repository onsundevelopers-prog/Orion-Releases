import asyncio
import json
import os
import unittest

from orion.server import OrionServer
from tests.helpers import TempHome, ws_connect, ws_recv, ws_send, ws_wait_for


class ServerTests(TempHome):
    def test_hello_status_and_memory_over_websocket(self):
        os.environ.pop("ORION_TOKEN", None)
        config = self.config(providers=[])
        server = OrionServer(config)

        async def scenario():
            port = await server.start("127.0.0.1", 0)
            reader, writer = await ws_connect("127.0.0.1", port)
            try:
                await ws_send(writer, {"type": "hello", "conversation": "test-1"})
                ack = await ws_wait_for(reader, "hello_ack")
                self.assertEqual(ack["conversation"], "test-1")
                self.assertIn("streaming", ack["capabilities"])
                self.assertIn("voice", ack["status"])
                self.assertIn("security", ack["status"])
                self.assertFalse(ack["status"]["model"]["local"] or False)

                await ws_send(writer, {"type": "ping"})
                pong = await ws_wait_for(reader, "pong")
                self.assertIn("at", pong)

                await ws_send(writer, {"type": "memory.save", "text": "the user likes tea", "kind": "preference"})
                saved = await ws_wait_for(reader, "memory")
                self.assertIn("saved", saved)

                await ws_send(writer, {"type": "memory.search", "query": "tea"})
                found = await ws_wait_for(reader, "memory")
                self.assertEqual(found["items"][0]["text"], "the user likes tea")

                await ws_send(writer, {"type": "status"})
                status = await ws_wait_for(reader, "status")
                self.assertEqual(status["engine"], "orion")
                self.assertFalse(status["scheduler"]["running"] is False)
            finally:
                writer.close()
                await server.stop()

        asyncio.run(scenario())

    def test_legacy_hud_register_still_gets_a_status(self):
        os.environ.pop("ORION_TOKEN", None)
        server = OrionServer(self.config(providers=[]))

        async def scenario():
            port = await server.start("127.0.0.1", 0)
            reader, writer = await ws_connect("127.0.0.1", port)
            try:
                await ws_send(writer, {"type": "hud_register"})
                status = await ws_wait_for(reader, "status")
                self.assertEqual(status["engine"], "orion")
            finally:
                writer.close()
                await server.stop()

        asyncio.run(scenario())

    def test_bad_json_gets_an_error_not_a_crash(self):
        os.environ.pop("ORION_TOKEN", None)
        server = OrionServer(self.config(providers=[]))

        async def scenario():
            port = await server.start("127.0.0.1", 0)
            reader, writer = await ws_connect("127.0.0.1", port)
            try:
                body = b"not json"
                mask = b"\x00\x00\x00\x00"
                writer.write(bytes([0x81, 0x80 | len(body)]) + mask + body)
                await writer.drain()
                error = await ws_wait_for(reader, "error")
                self.assertIn("JSON", error["message"])
                await ws_send(writer, {"type": "ping"})
                await ws_wait_for(reader, "pong")
            finally:
                writer.close()
                await server.stop()

        asyncio.run(scenario())

    def test_every_reply_is_json(self):
        os.environ.pop("ORION_TOKEN", None)
        server = OrionServer(self.config(providers=[]))

        async def scenario():
            port = await server.start("127.0.0.1", 0)
            reader, writer = await ws_connect("127.0.0.1", port)
            try:
                await ws_send(writer, {"type": "security.status"})
                message = await ws_wait_for(reader, "security")
                json.dumps(message)
                self.assertIn("available", message)
            finally:
                writer.close()
                await server.stop()

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
