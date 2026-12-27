from __future__ import annotations

import argparse
import json
import webbrowser
from pathlib import Path

from aiohttp import WSMsgType, web

from .engine import AudioScopeEngine

STATIC_DIR = Path(__file__).parent / "static"


def create_app() -> web.Application:
    app = web.Application()
    engine = AudioScopeEngine(sample_rate=48000)
    app["engine"] = engine

    async def on_startup(app: web.Application) -> None:
        await app["engine"].start()

    async def on_cleanup(app: web.Application) -> None:
        await app["engine"].stop()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    async def index_handler(_request: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC_DIR / "index.html")

    async def state_handler(request: web.Request) -> web.Response:
        return web.json_response(request.app["engine"].get_state_payload())

    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20.0)
        await ws.prepare(request)

        eng: AudioScopeEngine = request.app["engine"]
        eng.clients.add(ws)
        try:
            await ws.send_str(json.dumps(eng.get_state_payload(), separators=(",", ":")))
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        payload = json.loads(msg.data)
                        if isinstance(payload, dict):
                            await eng.handle_client_message(payload)
                    except Exception:
                        pass
                elif msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
        finally:
            eng.clients.discard(ws)
        return ws

    app.router.add_get("/", index_handler)
    app.router.add_get("/api/state", state_handler)
    app.router.add_get("/ws", ws_handler)
    app.router.add_static("/static", STATIC_DIR, show_index=False)
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="AudioScope — Real-time Oscilloscope & FFT Analyzer")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    parser.add_argument("--open", action="store_true", help="Open browser automatically")
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"
    print(f"\n  AudioScope running at {url}\n  Press Ctrl+C to stop.\n", flush=True)
    if args.open:
        webbrowser.open(url)

    app = create_app()
    web.run_app(app, host=args.host, port=args.port, print=None)
