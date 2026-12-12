"""Release self-check helper: a fake upstream plus a disposable database.

This file is intentionally outside the packaged application.  The release
script starts it with the system Python, then runs the newly built EXE against
it on alternate ports.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path

from aiohttp import web

from ha_gateway.models import Settings, Upstream
from ha_gateway.storage import Storage


def _json_body(raw: bytes) -> dict:
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


async def _handle(request: web.Request) -> web.StreamResponse:
    raw = await request.read()
    if request.path.rstrip("/") == "/v1/models":
        return web.json_response(
            {
                "object": "list",
                "data": [
                    {
                        "id": "release-smoke",
                        "object": "model",
                        "owned_by": "release-self-check",
                    }
                ],
            }
        )

    body = _json_body(raw)
    stream = body.get("stream") is True
    if not stream:
        return web.json_response(
            {
                "id": "resp_release_smoke",
                "object": "response",
                "model": body.get("model") or "release-smoke",
                "ok": True,
                "output": [{"type": "message", "content": "ok"}],
            }
        )

    resp = web.StreamResponse(
        status=200,
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )
    await resp.prepare(request)
    await resp.write(b'data: {"type":"response.created","id":"resp_release_smoke"}\n\n')
    for i in range(3):
        await resp.write(
            (
                'data: {"type":"response.output_text.delta",'
                f'"delta":"chunk{i}"}}\n\n'
            ).encode("utf-8")
        )
        await asyncio.sleep(0.02)
    await resp.write(b'data: {"type":"response.completed"}\n\n')
    await resp.write(b"data: [DONE]\n\n")
    await resp.write_eof()
    return resp


async def serve(port: int, ready_file: Path) -> None:
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", _handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()
    actual_port = runner.addresses[0][1]
    ready_file.parent.mkdir(parents=True, exist_ok=True)
    ready_file.write_text(
        json.dumps({"port": actual_port}, ensure_ascii=False),
        encoding="utf-8",
    )
    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


def seed(
    db_path: str,
    upstream_port: int,
    key: str,
    gateway_port: int,
    web_port: int,
) -> None:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    storage = Storage(db_path)
    try:
        settings = Settings(
            listen_host="127.0.0.1",
            listen_port=gateway_port,
            web_host="127.0.0.1",
            web_port=web_port,
            precommit_budget_s=5.0,
            upstream_read_timeout_s=30.0,
            upstream_connect_timeout_s=5.0,
            probe_interval_s=30.0,
        )
        storage.save_settings(settings)
        storage.add_upstream(
            Upstream(
                id="release-smoke-upstream",
                name="Release Smoke Upstream",
                provider="release-self-check",
                base_url=f"http://127.0.0.1:{upstream_port}",
                api_key="release-smoke-upstream-key",
                model="release-smoke",
            )
        )
        storage.add_client_key("release-smoke", key)
    finally:
        storage.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)

    serve_parser = sub.add_parser("serve")
    serve_parser.add_argument("--port", type=int, default=0)
    serve_parser.add_argument("--ready-file", required=True)

    seed_parser = sub.add_parser("seed")
    seed_parser.add_argument("--db", required=True)
    seed_parser.add_argument("--upstream-port", type=int, required=True)
    seed_parser.add_argument("--key", required=True)
    seed_parser.add_argument("--gateway-port", type=int, required=True)
    seed_parser.add_argument("--web-port", type=int, required=True)

    args = parser.parse_args()
    if args.command == "serve":
        asyncio.run(serve(args.port, Path(args.ready_file)))
    else:
        seed(
            args.db,
            args.upstream_port,
            args.key,
            args.gateway_port,
            args.web_port,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
