"""End-to-end: WebSocket client -> engine -> provider -> tool -> answer.

The provider is a real HTTP server on loopback that speaks the OpenAI streaming
shape. Everything between it and the socket is the production code path.
"""

import asyncio
import http.server
import json
import os
import threading
import unittest

from orion.server import OrionServer
from tests.helpers import TempHome, ws_connect, ws_recv, ws_send, ws_wait_for


class ScriptedModel(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    replies = [
        json.dumps({"tool": "fs.write", "args": {"path": "briefing.md", "text": "# Briefing\nAll good."}}),
        "The briefing is saved to briefing.md.",
    ]
    calls = 0
    lock = threading.Lock()

    def do_GET(self):
        body = json.dumps({"data": [{"id": "scripted"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        with ScriptedModel.lock:
            index = min(ScriptedModel.calls, len(ScriptedModel.replies) - 1)
            reply = ScriptedModel.replies[index]
            ScriptedModel.calls += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for start in range(0, len(reply), 12):
            chunk = {"choices": [{"delta": {"content": reply[start:start + 12]}}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *args):
        pass


class IntegrationTests(TempHome):
    @classmethod
    def setUpClass(cls):
        cls.model = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
        cls.model_port = cls.model.server_address[1]
        threading.Thread(target=cls.model.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.model.shutdown()
        cls.model.server_close()

    def test_command_streams_a_tool_call_and_a_saved_file(self):
        os.environ.pop("ORION_TOKEN", None)
        ScriptedModel.calls = 0
        config = self.config(
            providers=[{"id": "scripted", "kind": "openai", "local": True, "model": "scripted",
                        "base_url": f"http://127.0.0.1:{self.model_port}/v1"}],
            agent__max_steps=3,
        )
        server = OrionServer(config)

        async def scenario():
            port = await server.start("127.0.0.1", 0)
            reader, writer = await ws_connect("127.0.0.1", port)
            try:
                await ws_send(writer, {"type": "hello", "conversation": "e2e"})
                await ws_wait_for(reader, "hello_ack")
                await ws_send(writer, {"type": "command", "text": "prepare a briefing"})

                saw_tool = False
                saw_delta = False
                while True:
                    message = await asyncio.wait_for(ws_recv(reader), timeout=20)
                    kind = message["type"]
                    if kind == "assistant_delta":
                        saw_delta = True
                    elif kind == "approval_request":
                        await ws_send(writer, {"type": "approve", "id": message["id"], "allow": True})
                    elif kind == "tool_start":
                        saw_tool = True
                    elif kind == "assistant_done":
                        final = message
                        break
                    elif kind == "error":
                        self.fail(message["message"])
                self.assertTrue(saw_delta, "the answer streamed")
                self.assertTrue(saw_tool, "the tool ran")
                self.assertIn("saved", final["text"])
                path = config.tool_root() / "briefing.md"
                self.assertTrue(path.exists())
                self.assertIn("All good", path.read_text())
            finally:
                writer.close()
                await server.stop()

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
