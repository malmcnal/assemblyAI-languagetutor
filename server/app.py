"""FastAPI entrypoint: serves the web client and bridges one browser WebSocket per tutor session.

The browser never sees the AssemblyAI key. All three AssemblyAI connections (STT, TTS x2,
LLM Gateway) are opened server-side, which is also where a production deployment would put
auth, rate limiting, and per-tenant data-residency routing (US/EU endpoints).
"""
import json
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import config
from .agent import TutorSession

STATIC = Path(__file__).resolve().parent.parent / "static"
app = FastAPI(title="Phrasebook")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    if not config.API_KEY:
        await ws.send_json({"type": "error", "text": "ASSEMBLYAI_API_KEY is not set (see .env.example)"})
        await ws.close()
        return

    async def send(msg: dict):
        try:
            await ws.send_text(json.dumps(msg))
        except Exception:
            pass  # browser went away mid-reply

    session = TutorSession(send)
    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                await session.audio(msg["bytes"])
            elif msg.get("text"):
                data = json.loads(msg["text"])
                if data.get("type") == "start":
                    try:
                        await session.start(data.get("target_language", "es"))
                    except Exception as e:
                        await send({"type": "error", "text": f"failed to start session: {e}"})
                elif data.get("type") == "stop":
                    break
    except WebSocketDisconnect:
        pass
    finally:
        await session.close()
