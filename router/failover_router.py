"""Generic N-backend OpenAI-compatible priority failover router.

Features:
- Ordered backend priority with per-backend concurrency semaphores.
- Optional /models slot/busy pre-check (compatible with vLLM, llama.cpp, QALT-style metadata).
- Secret/credential & local-pin guard: skips backends with allow_secrets=false automatically.
- Pre-stream SSE failover: skips leading blank/comment lines before committing response headers.
- Long prefill support via configurable sock_read_timeout (default 600s).
- Never forwards client auth headers to backends without an explicit api_key_env.
"""
import argparse
import asyncio
import hmac
import json
import os
from pathlib import Path
import re
import time

BUSY_STATUSES = {408, 429, 500, 502, 503, 504}
MAX_LOG_BYTES = 200 * 1024
ALLOWED_REQUEST_KEYS = (
    "stream",
    "stream_options",
    "max_tokens",
    "max_completion_tokens",
    "temperature",
    "top_p",
    "reasoning_effort",
    "tools",
    "tool_choice",
    "parallel_tool_calls",
    "response_format",
    "stop",
    "seed",
    "frequency_penalty",
    "presence_penalty",
    "reasoning",
)

SECRET_RE = re.compile(
    r"(?i)(?:-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"\b(?:sk|gh[pousr]|AKIA|xox[baprs])[-_][A-Za-z0-9._-]{8,}|"
    r"\bgithub_pat_[A-Za-z0-9._-]{8,}|"
    r"bearer\s+\S{8,}|"
    r"(?:password|api[_-]?key|access[_-]?token)\s*[:=]\s*\S{4,})"
)


class BusyError(Exception):
    pass


class InvalidBackendError(Exception):
    pass


def load_router_config(config_path=None):
    if config_path is None:
        env_path = os.environ.get("AI_ROUTER_CONFIG", "").strip()
        if env_path:
            config_path = Path(env_path)
        else:
            here = Path(__file__).resolve().parent
            local_cfg = here / "router.json"
            config_path = local_cfg if local_cfg.is_file() else here / "router.example.json"
    else:
        config_path = Path(config_path)

    raw = json.loads(config_path.read_text(encoding="utf-8-sig"))
    backends = raw.get("backends")
    if not isinstance(backends, list) or not backends:
        raise ValueError("router config must define a non-empty 'backends' array")

    norm_backends = []
    for idx, b in enumerate(backends):
        name = str(b.get("name") or f"backend-{idx + 1}").strip()
        base_url = str(b.get("base_url") or "").rstrip("/")
        model = str(b.get("model") or "").strip()
        if not base_url or not model:
            raise ValueError(f"backend '{name}' requires 'base_url' and 'model'")
        norm_backends.append(
            {
                "name": name,
                "base_url": base_url,
                "model": model,
                "max_concurrency": max(1, int(b.get("max_concurrency") or 2)),
                "allow_secrets": bool(b.get("allow_secrets", False)),
                "api_key_env": str(b.get("api_key_env") or "").strip(),
                "check_models": bool(b.get("check_models", True)),
                "models_timeout": float(b.get("models_timeout") or 4.0),
            }
        )

    return {
        "host": str(raw.get("host") or "127.0.0.1"),
        "port": int(raw.get("port") or 18194),
        "sock_read_timeout": float(raw.get("sock_read_timeout") or 600),
        "api_key_env": str(raw.get("api_key_env") or "").strip(),
        "local_pin_pattern": str(raw.get("local_pin_pattern") or r"(?i)(?:\[local\]|local\s*only)"),
        "backends": norm_backends,
    }


def _extract_text(content):
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if not isinstance(part, dict) or part.get("type") != "text":
                return None
            parts.append(str(part.get("text", "")))
        return "\n".join(parts)
    return None


def inspect_request(body, local_pin_re):
    """Inspect messages for secrets, non-text multimodal parts, or local-pin markers.

    Returns (requires_trusted_backend: bool, sanitized_messages: list | None).
    """
    messages = body.get("messages")
    if not isinstance(messages, list):
        return True, None

    last_user_text = ""
    sanitized = []
    requires_trusted = False
    for m in messages:
        if not isinstance(m, dict):
            return True, None
        role = m.get("role")
        if role not in ("system", "developer", "user", "assistant", "tool"):
            return True, None
        text = _extract_text(m.get("content"))
        if text is None:
            requires_trusted = True
        else:
            if SECRET_RE.search(text):
                requires_trusted = True
            if role == "user":
                last_user_text = text
        if m.get("tool_calls"):
            tc_blob = json.dumps(m["tool_calls"], ensure_ascii=False)
            if SECRET_RE.search(tc_blob):
                requires_trusted = True
        sanitized.append(dict(m))

    if last_user_text and local_pin_re and local_pin_re.search(last_user_text):
        requires_trusted = True

    return requires_trusted, sanitized


class EventLogger:
    """Non-sensitive single-line rotating event logger (no prompts or secrets)."""

    def __init__(self, log_file=None):
        self.path = Path(log_file) if log_file else None

    def write(self, target, reason, elapsed_s, status="ok"):
        if not self.path:
            return
        try:
            if self.path.exists() and self.path.stat().st_size > MAX_LOG_BYTES:
                bak = self.path.with_suffix(self.path.suffix + ".1")
                if bak.exists():
                    bak.unlink(missing_ok=True)
                self.path.replace(bak)
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            line = f"{ts} target={target} reason={reason} dt={elapsed_s:.2f}s status={status}\n"
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line)
        except OSError:
            pass


class FailoverRouter:
    def __init__(self, config, log_file=None):
        self.config = config
        self.backends = config["backends"]
        self.local_pin_re = re.compile(config["local_pin_pattern"]) if config.get("local_pin_pattern") else None
        self.semaphores = {b["name"]: asyncio.BoundedSemaphore(b["max_concurrency"]) for b in self.backends}
        self.logger = EventLogger(log_file)
        self.session = None
        self.status = {
            "service": "ai-hud-failover-router",
            "version": 1,
            "backends": [b["name"] for b in self.backends],
            "last": None,
            "reason": None,
            "completed": 0,
            "failovers": 0,
        }

    async def lifetime(self, _app):
        import aiohttp

        timeout = aiohttp.ClientTimeout(
            total=None,
            sock_connect=4,
            sock_read=self.config["sock_read_timeout"],
        )
        async with aiohttp.ClientSession(
            timeout=timeout,
            trust_env=False,
            cookie_jar=aiohttp.DummyCookieJar(),
        ) as session:
            self.session = session
            yield

    def _authorized(self, auth_header):
        env_name = self.config.get("api_key_env") or ""
        if not env_name:
            return True
        expected = os.environ.get(env_name, "")
        if not expected:
            return False
        got_bytes = (auth_header or "").encode("utf-8", errors="ignore")
        exp_bytes = f"Bearer {expected}".encode("utf-8")
        return hmac.compare_digest(got_bytes, exp_bytes)

    def _backend_headers(self, backend):
        env_name = backend.get("api_key_env") or ""
        if not env_name:
            return {}
        key = os.environ.get(env_name, "")
        if not key:
            return {}
        return {"Authorization": f"Bearer {key}"}

    async def check_backend_ready(self, backend):
        if not backend["check_models"]:
            return
        headers = self._backend_headers(backend)
        async with self.session.get(
            backend["base_url"] + "/models",
            headers=headers,
            timeout=backend["models_timeout"],
            allow_redirects=False,
        ) as resp:
            if resp.status in BUSY_STATUSES:
                raise BusyError(f"http_{resp.status}")
            if resp.status != 200:
                raise InvalidBackendError(f"http_{resp.status}")
            data = await resp.json(content_type=None)
            items = data.get("data") if isinstance(data, dict) else None
            if not isinstance(items, list):
                raise InvalidBackendError("invalid_models_response")
            target = next((m for m in items if isinstance(m, dict) and m.get("id") == backend["model"]), None)
            if target is None:
                # Some servers list aliases or different casing; treat missing id as invalid only if non-empty list
                if items:
                    raise InvalidBackendError("model_not_found")
                return
            state = target.get("status")
            if isinstance(state, dict):
                state = state.get("value")
            avail = target.get("available_slots")
            if (
                state in ("busy", "loading", "unloading", "reserved", "generating", "prefilling")
                or target.get("busy") is True
                or target.get("active") is True
                or (avail is not None and avail <= 0)
            ):
                raise BusyError("busy")
            if state not in (None, "ready", "loaded", "unloaded", "idle"):
                raise InvalidBackendError(f"state_{state}")

    async def serve(self, req):
        import aiohttp
        from aiohttp import web

        if req.path == "/health":
            return web.json_response(self.status)

        if not self._authorized(req.headers.get("Authorization", "")):
            raise web.HTTPUnauthorized()

        if req.path == "/v1/models":
            seen = set()
            data = []
            for b in self.backends:
                if b["model"] in seen:
                    continue
                seen.add(b["model"])
                data.append({"id": b["model"], "object": "model", "owned_by": b["name"]})
            return web.json_response({"object": "list", "data": data})

        try:
            body = await req.json()
            if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
                raise ValueError("invalid body")
        except (ValueError, TypeError):
            raise web.HTTPBadRequest() from None

        requires_trusted, sanitized_msgs = inspect_request(body, self.local_pin_re)
        sent = False

        async def forward(backend, reason):
            nonlocal sent
            t0 = time.monotonic()
            payload = {k: body[k] for k in ALLOWED_REQUEST_KEYS if k in body}
            payload["model"] = backend["model"]
            payload["messages"] = body["messages"] if backend["allow_secrets"] else sanitized_msgs
            headers = self._backend_headers(backend)
            try:
                async with self.session.post(
                    backend["base_url"] + "/chat/completions",
                    json=payload,
                    headers=headers,
                    allow_redirects=False,
                ) as resp:
                    if resp.status in BUSY_STATUSES:
                        raise BusyError(f"http_{resp.status}")
                    if resp.status != 200:
                        raise InvalidBackendError(f"http_{resp.status}")
                    if payload.get("stream"):
                        if "text/event-stream" not in (resp.content_type or ""):
                            raise InvalidBackendError("bad_content_type")
                        first = b""
                        while True:
                            line = await resp.content.readline()
                            if not line:
                                raise BusyError("empty_stream")
                            if line.strip() and not line.startswith(b":"):
                                first = line
                                break
                        out = web.StreamResponse(
                            headers={
                                "Content-Type": "text/event-stream; charset=utf-8",
                                "Cache-Control": "no-cache",
                            }
                        )
                        sent = True
                        await out.prepare(req)
                        await out.write(first)
                        async for piece in resp.content.iter_any():
                            await out.write(piece)
                        await out.write_eof()
                    else:
                        data = await resp.json(content_type=None)
                        if not isinstance(data, dict) or not data.get("choices"):
                            raise InvalidBackendError("empty_choices")
                        out = web.json_response(data)
                    self.status["last"] = backend["name"]
                    self.status["reason"] = reason
                    self.status["completed"] += 1
                    if reason != "primary":
                        self.status["failovers"] += 1
                    self.logger.write(backend["name"], reason, time.monotonic() - t0, "ok")
                    return out
            except Exception as ex:
                self.logger.write(backend["name"], reason, time.monotonic() - t0, type(ex).__name__)
                raise

        candidates = [b for b in self.backends if (b["allow_secrets"] or not requires_trusted)]
        if not candidates:
            return web.json_response(
                {"error": {"message": "No trusted backend available for sensitive or local-pinned request"}},
                status=400,
            )

        last_err = None
        for idx, backend in enumerate(candidates):
            reason = "local_pin" if requires_trusted else ("primary" if idx == 0 else "failover")
            sem = self.semaphores[backend["name"]]
            if sem.locked() and idx < len(candidates) - 1:
                continue
            try:
                async with sem:
                    await self.check_backend_ready(backend)
                    return await forward(backend, reason)
            except (aiohttp.ClientSSLError, aiohttp.ServerFingerprintMismatch) as ex:
                if sent:
                    raise
                last_err = ex
                continue
            except (
                BusyError,
                InvalidBackendError,
                asyncio.TimeoutError,
                aiohttp.ClientConnectionError,
                aiohttp.ClientPayloadError,
                aiohttp.ServerDisconnectedError,
                ConnectionError,
                OSError,
            ) as ex:
                if sent:
                    raise
                last_err = ex
                continue

        return web.json_response(
            {"error": {"message": f"All backends unavailable ({type(last_err).__name__ if last_err else 'none'})"}},
            status=503,
        )

    def create_app(self):
        from aiohttp import web

        app = web.Application(client_max_size=64 * 1024 * 1024)
        app.cleanup_ctx.append(self.lifetime)
        app.router.add_get("/health", self.serve)
        app.router.add_get("/v1/models", self.serve)
        app.router.add_post("/v1/chat/completions", self.serve)
        return app


def main(argv=None):
    parser = argparse.ArgumentParser(description="Generic OpenAI-compatible priority failover router")
    parser.add_argument("--config", help="Path to router JSON config (default: router.json or router.example.json)")
    parser.add_argument("--log-file", help="Optional path for non-sensitive routing event log")
    args = parser.parse_args(argv)

    from aiohttp import web

    config = load_router_config(args.config)
    router = FailoverRouter(config, log_file=args.log_file)
    web.run_app(
        router.create_app(),
        host=config["host"],
        port=config["port"],
        access_log=None,
        handler_cancellation=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
