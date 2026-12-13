import asyncio
import http.server
import json
import threading
import unittest

from orion.providers import ModelRouter, ProviderError
from tests.helpers import TempHome


class FakeModel(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self):
        body = json.dumps({"data": [{"id": "fake-model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for piece in ("Hel", "lo ", "there"):
            chunk = {"choices": [{"delta": {"content": piece}}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *args):  # keep the test output clean
        pass


class ProviderTests(TempHome):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def router(self, providers):
        config = self.config(providers=providers, routing__allow_cloud=True)
        return ModelRouter(config), config

    def test_health_reports_the_model(self):
        router, _ = self.router([
            {"id": "fake", "kind": "openai", "base_url": f"http://127.0.0.1:{self.port}/v1", "local": True, "model": ""}
        ])
        statuses = asyncio.run(router.health_all())
        self.assertTrue(statuses[0].reachable)
        self.assertEqual(statuses[0].models, ["fake-model"])
        self.assertEqual(statuses[0].model, "fake-model")

    def test_streaming_returns_text(self):
        router, _ = self.router([
            {"id": "fake", "kind": "openai", "base_url": f"http://127.0.0.1:{self.port}/v1", "local": True, "model": "fake-model"}
        ])

        async def run():
            return "".join([part async for part in router.stream([{"role": "user", "content": "hi"}])])

        self.assertEqual(asyncio.run(run()), "Hello there")
        self.assertEqual(router.status()["active_provider"], "fake")

    def test_falls_back_to_the_next_provider(self):
        router, _ = self.router([
            {"id": "dead", "kind": "openai", "base_url": "http://127.0.0.1:9/v1", "local": True, "model": "none"},
            {"id": "fake", "kind": "openai", "base_url": f"http://127.0.0.1:{self.port}/v1", "local": True, "model": "fake-model"},
        ])

        async def run():
            return "".join([part async for part in router.stream([{"role": "user", "content": "hi"}])])

        self.assertEqual(asyncio.run(run()), "Hello there")
        self.assertEqual(router.status()["active_provider"], "fake")

    def test_cloud_is_excluded_until_enabled(self):
        config = self.config(
            providers=[{"id": "cloud", "kind": "openai", "base_url": "https://api.example.com/v1",
                        "local": False, "model": "x", "api_key_env": "ORION_TEST_MISSING"}],
            routing__allow_cloud=False,
        )
        router = ModelRouter(config)
        self.assertEqual(router.ordered(), [])
        status = asyncio.run(router.health_all())[0]
        self.assertFalse(status.reachable)
        self.assertIn("ORION_TEST_MISSING", status.error)

    def test_no_provider_raises_a_clear_error(self):
        router, _ = self.router([])

        async def run():
            return "".join([part async for part in router.stream([{"role": "user", "content": "hi"}])])

        with self.assertRaises(ProviderError) as caught:
            asyncio.run(run())
        self.assertIn("no model provider", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
