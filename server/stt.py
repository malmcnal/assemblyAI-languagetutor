"""Thin async client for AssemblyAI Streaming STT v3.

Audio goes up as raw PCM16 binary frames; we read Begin / SpeechStarted / Turn /
Termination events and hand them to a callback.
"""
import asyncio
import bisect
import json
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional
from urllib.parse import urlencode

import websockets

from . import config


@dataclass
class SttOptions:
    mode: str = config.STT_MODE
    min_turn_silence_ms: Optional[int] = config.MIN_TURN_SILENCE_MS
    max_turn_silence_ms: Optional[int] = config.MAX_TURN_SILENCE_MS

    def query(self) -> dict:
        q = {
            "speech_model": config.STT_MODEL,
            "sample_rate": 16000,
            "encoding": "pcm_s16le",
            "mode": self.mode,
        }
        if self.min_turn_silence_ms is not None:
            q["min_turn_silence"] = self.min_turn_silence_ms
        if self.max_turn_silence_ms is not None:
            q["max_turn_silence"] = self.max_turn_silence_ms
        return q


EventHandler = Callable[[dict], Awaitable[None]]


class SttStream:
    def __init__(self, opts: SttOptions, on_event: EventHandler):
        self.opts = opts
        self.on_event = on_event
        self.ws = None
        self._reader: Optional[asyncio.Task] = None
        self.begin: Optional[dict] = None
        # (audio_ms_sent, wall_clock) pairs, so we can convert a word's audio timestamp
        # back to the wall-clock moment that audio was captured. That's how we measure
        # "user stopped speaking -> final transcript" honestly.
        self._audio_ms = 0.0
        self._clock: list[tuple[float, float]] = []
        self.closed = asyncio.Event()

    async def connect(self):
        url = f"{config.STT_URL}?{urlencode(self.opts.query())}"
        self.ws = await websockets.connect(
            url, additional_headers={"Authorization": config.API_KEY}, max_size=None
        )
        self._reader = asyncio.create_task(self._read())

    async def send_audio(self, pcm: bytes):
        if not self.ws:
            return
        self._audio_ms += len(pcm) / 32.0  # 16 kHz * 2 bytes = 32 bytes per ms
        self._clock.append((self._audio_ms, time.perf_counter()))
        await self.ws.send(pcm)

    def wall_time_of(self, audio_ms: float) -> Optional[float]:
        """Wall-clock time at which the audio at `audio_ms` was sent upstream."""
        if not self._clock:
            return None
        i = bisect.bisect_left(self._clock, (audio_ms, 0.0))
        i = min(i, len(self._clock) - 1)
        sent_ms, wall = self._clock[i]
        return wall - (sent_ms - audio_ms) / 1000.0

    async def update(self, **fields):
        if self.ws:
            await self.ws.send(json.dumps({"type": "UpdateConfiguration", **fields}))

    async def force_endpoint(self):
        if self.ws:
            await self.ws.send(json.dumps({"type": "ForceEndpoint"}))

    async def close(self):
        if not self.ws:
            return
        try:
            await self.ws.send(json.dumps({"type": "Terminate"}))
            # Keep reading until Termination, or we lose the last transcript.
            await asyncio.wait_for(self.closed.wait(), timeout=5)
        except Exception:
            pass
        await self.ws.close()

    async def _read(self):
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if msg.get("type") == "Begin":
                    self.begin = msg
                    got = msg.get("configuration", {}).get("model")
                    if got and got != config.STT_MODEL:
                        # Unknown params are silently ignored, so verify what we got.
                        msg = {**msg, "warning": f"requested {config.STT_MODEL}, got {got}"}
                msg["_recv"] = time.perf_counter()
                await self.on_event(msg)
        except websockets.ConnectionClosed:
            pass
        finally:
            self.closed.set()
