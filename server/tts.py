"""AssemblyAI Streaming TTS session wrapper.

Language and voice are fixed per WebSocket session, so the agent keeps one session per
language it speaks (English explanations + the target language phrase) open for the whole
conversation; there's no prewarm endpoint, so keeping them open is what keeps
time-to-first-audio low.
"""
import asyncio
import json
from typing import AsyncIterator, Optional
from urllib.parse import urlencode

import httpx
import websockets

from . import config


class TtsSession:
    def __init__(self, voice_id: str, language: str):
        self.voice_id = voice_id
        self.language = language
        self.ws = None
        self._ready = asyncio.Event()
        # Segments are spoken one at a time per session, so all Audio belongs to the
        # current segment. (Avoids depending on server flush_id numbering after a Cancel.)
        self._current: Optional[asyncio.Queue] = None
        self._discarding = False  # after Cancel, drop stray Audio until Cancelled arrives
        self._cancel_ack = asyncio.Event()
        self._lock = asyncio.Lock()
        self._reader: Optional[asyncio.Task] = None
        self.error: Optional[dict] = None

    async def connect(self):
        q = {
            "voice_id": self.voice_id,
            "language": self.language,
            "sample_rate": config.TTS_SAMPLE_RATE,
            "encoding": "pcm_s16le",
            "word_boundaries": "false",
        }
        self.ws = await websockets.connect(
            f"{config.TTS_URL}?{urlencode(q)}",
            additional_headers={"Authorization": config.API_KEY},
            max_size=None,
        )
        self._reader = asyncio.create_task(self._read())
        await asyncio.wait_for(self._ready.wait(), timeout=10)  # wait for Begin before sending text
        if self.error:
            raise RuntimeError(f"TTS error: {self.error}")

    async def speak(self, text: str) -> AsyncIterator[str]:
        """Synthesize one segment; yields base64 PCM16 chunks as they stream back."""
        async with self._lock:
            if self._discarding:
                try:
                    await asyncio.wait_for(self._cancel_ack.wait(), timeout=0.5)
                except asyncio.TimeoutError:
                    pass
                self._discarding = False
            q: asyncio.Queue = asyncio.Queue()
            self._current = q
            await self.ws.send(json.dumps({"type": "Generate", "text": text}))
            await self.ws.send(json.dumps({"type": "Flush"}))
            while True:
                item = await q.get()
                if item is None:
                    break
                yield item
            self._current = None

    async def cancel(self):
        """Barge-in: stop generating and release anyone waiting on audio."""
        if self._current is None:
            return
        self._discarding = True
        self._cancel_ack.clear()
        if self.ws:
            await self.ws.send(json.dumps({"type": "Cancel"}))
        self._release()

    def _release(self):
        if self._current is not None:
            self._current.put_nowait(None)
            self._current = None

    async def close(self):
        if self.ws:
            try:
                await self.ws.send(json.dumps({"type": "Terminate"}))
            except Exception:
                pass
            await self.ws.close()

    async def _read(self):
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                t = msg.get("type")
                if t == "Begin":
                    self._ready.set()
                elif t == "Audio":
                    if not self._discarding and self._current is not None:
                        self._current.put_nowait(msg["audio"])
                elif t == "FlushDone":
                    if not self._discarding:
                        self._release()
                elif t == "Cancelled":
                    self._discarding = False
                    self._cancel_ack.set()
                elif t == "Error":
                    self.error = msg
                    self._ready.set()
                    self._release()
        except websockets.ConnectionClosed:
            pass
        finally:
            self._release()


async def synthesize_pcm16k(text: str, voice_id: str, language: str) -> bytes:
    """One-shot HTTP TTS at 16 kHz, used by the eval harness to build test audio."""
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(
            config.TTS_HTTP_URL,
            headers={"Authorization": config.API_KEY},
            json={
                "text": text,
                "voice_id": voice_id,
                "language": language,
                "sample_rate": 16000,
                "encoding": "pcm_s16le",
                "container": "raw",
                "stream": False,
            },
        )
        r.raise_for_status()
        return r.content
