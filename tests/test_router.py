import asyncio
import json
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "router"))
import failover_router as fr  # noqa: E402

try:
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    HAS_AIOHTTP = True
except ImportError:
    HAS_AIOHTTP = False


async def start_mock_backend(handler_state):
    async def models(_req):
        if handler_state.get("busy"):
            return web.json_response(
                {
                    "object": "list",
                    "data": [
                        {
                            "id": handler_state["model"],
                            "available_slots": 0,
                            "total_slots": 2,
                        }
                    ],
                }
            )
        return web.json_response(
            {
                "object": "list",
                "data": [
                    {
                        "id": handler_state["model"],
                        "available_slots": 2,
                        "total_slots": 2,
                    }
                ],
            }
        )

    async def chat(req):
        body = await req.json()
        handler_state["calls"].append(body)
        if handler_state.get("status", 200) != 200:
            return web.Response(status=handler_state["status"], text="error")
        if body.get("stream"):
            if handler_state.get("drop_before_data"):
                resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
                await resp.prepare(req)
                await resp.write(b": keep-alive\n\n")
                await resp.write_eof()
                return resp
            resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await resp.prepare(req)
            await resp.write(b": ping\n\n")
            chunk = {"id": "c1", "model": handler_state["model"], "choices": [{"delta": {"content": handler_state["reply"]}}]}
            await resp.write(f"data: {json.dumps(chunk)}\n\n".encode("utf-8"))
            await resp.write(b"data: [DONE]\n\n")
            await resp.write_eof()
            return resp
        return web.json_response(
            {
                "id": "r1",
                "model": handler_state["model"],
                "choices": [{"message": {"role": "assistant", "content": handler_state["reply"]}}],
            }
        )

    app = web.Application()
    app.router.add_get("/v1/models", models)
    app.router.add_post("/v1/chat/completions", chat)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}/v1"


@unittest.skipUnless(HAS_AIOHTTP, "aiohttp is required for router tests")
class FailoverRouterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.primary = {"model": "m-primary", "reply": "from-primary", "calls": [], "busy": False, "status": 200}
        self.local = {"model": "m-local", "reply": "from-local", "calls": [], "busy": False, "status": 200}
        self.r1, url1 = await start_mock_backend(self.primary)
        self.r2, url2 = await start_mock_backend(self.local)
        self.cfg = {
            "host": "127.0.0.1",
            "port": 0,
            "sock_read_timeout": 10,
            "api_key_env": "",
            "local_pin_pattern": r"(?i)(?:\[local\]|local\s*only)",
            "backends": [
                {
                    "name": "primary",
                    "base_url": url1,
                    "model": "m-primary",
                    "max_concurrency": 2,
                    "allow_secrets": False,
                    "api_key_env": "",
                    "check_models": True,
                    "models_timeout": 2.0,
                },
                {
                    "name": "local",
                    "base_url": url2,
                    "model": "m-local",
                    "max_concurrency": 2,
                    "allow_secrets": True,
                    "api_key_env": "",
                    "check_models": True,
                    "models_timeout": 2.0,
                },
            ],
        }
        self.router = fr.FailoverRouter(self.cfg)
        self.client = TestClient(TestServer(self.router.create_app()))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await self.r1.cleanup()
        await self.r2.cleanup()

    async def test_priority_routing_and_health(self):
        resp = await self.client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hello"}]})
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data["choices"][0]["message"]["content"], "from-primary")
        h = await (await self.client.get("/health")).json()
        self.assertEqual(h["last"], "primary")
        self.assertEqual(h["completed"], 1)
        self.assertEqual(h["failovers"], 0)

    async def test_failover_when_primary_busy_or_503(self):
        self.primary["busy"] = True
        r1 = await self.client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(r1.status, 200)
        self.assertEqual((await r1.json())["choices"][0]["message"]["content"], "from-local")

        self.primary["busy"] = False
        self.primary["status"] = 503
        r2 = await self.client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi2"}]})
        self.assertEqual(r2.status, 200)
        self.assertEqual((await r2.json())["choices"][0]["message"]["content"], "from-local")
        h = await (await self.client.get("/health")).json()
        self.assertEqual(h["failovers"], 2)

    async def test_pre_stream_sse_failover_and_comment_skipping(self):
        self.primary["drop_before_data"] = True
        resp = await self.client.post(
            "/v1/chat/completions",
            json={"stream": True, "messages": [{"role": "user", "content": "stream test"}]},
        )
        self.assertEqual(resp.status, 200)
        text = await resp.text()
        self.assertIn("from-local", text)
        self.assertNotIn(": ping", text)

    async def test_secret_and_local_pin_skip_untrusted_backend(self):
        fake_key = "api_key=demo_secret_value_12345"
        r1 = await self.client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": fake_key}]})
        self.assertEqual(r1.status, 200)
        self.assertEqual((await r1.json())["choices"][0]["message"]["content"], "from-local")
        r2 = await self.client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "[local] analyze"}]})
        self.assertEqual(r2.status, 200)
        self.assertEqual((await r2.json())["choices"][0]["message"]["content"], "from-local")
        self.assertEqual(len(self.primary["calls"]), 0)
        self.assertEqual(len(self.local["calls"]), 2)

    async def test_bearer_auth_enforcement(self):
        os.environ["TEST_AI_ROUTER_KEY"] = "unit-test-key"
        try:
            cfg = {**self.cfg, "api_key_env": "TEST_AI_ROUTER_KEY"}
            r = fr.FailoverRouter(cfg)
            async with TestClient(TestServer(r.create_app())) as c:
                bad = await c.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
                self.assertEqual(bad.status, 401)
                good = await c.post(
                    "/v1/chat/completions",
                    headers={"Authorization": "Bearer unit-test-key"},
                    json={"messages": [{"role": "user", "content": "hi"}]},
                )
                self.assertEqual(good.status, 200)
        finally:
            os.environ.pop("TEST_AI_ROUTER_KEY", None)


if __name__ == "__main__":
    unittest.main()
