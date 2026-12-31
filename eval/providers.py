"""Streaming STT providers under test.

A head-to-head is only fair if every provider sees byte-identical audio at the same pace
and is scored by the same code. Each provider implements `run(pcm, cfg)` and returns a
StreamResult; everything else (audio, pacing, scoring) lives in run_eval.py and is shared.
"""
import asyncio
import json
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode

import websockets

from server import config

CHUNK_MS = 50
CHUNK_BYTES = 16 * 2 * CHUNK_MS  # 16 kHz, 16-bit mono


@dataclass
class TurnEvent:
    text: str
    recv: float  # perf_counter when the final turn arrived
    language: str | None = None
    words: list = field(default_factory=list)


@dataclass
class StreamResult:
    turns: list[TurnEvent]
    first_partial: float | None
    stream_start: float
    model: str | None = None
    error: str | None = None


async def paced_send(send, pcm: bytes, start_evt: list):
    """Send audio in 50 ms chunks at real-time speed, like a live microphone."""
    t0 = time.perf_counter()
    start_evt.append(t0)
    for i, off in enumerate(range(0, len(pcm), CHUNK_BYTES)):
        await send(pcm[off : off + CHUNK_BYTES])
        target = t0 + (i + 1) * CHUNK_MS / 1000
        await asyncio.sleep(max(0, target - time.perf_counter()))


class AssemblyAI:
    name = "assemblyai"

    def __init__(self, label: str, params: dict):
        self.label = label
        self.params = params

    async def run(self, pcm: bytes) -> StreamResult:
        q = {"speech_model": config.STT_MODEL, "sample_rate": 16000, "encoding": "pcm_s16le",
             "language_detection": "true", **self.params}
        if isinstance(q.get("keyterms_prompt"), list):
            q["keyterms_prompt"] = json.dumps(q["keyterms_prompt"])
        url = f"{config.STT_URL}?{urlencode(q)}"
        turns, first_partial, start, model, error = [], None, [], None, None
        async with websockets.connect(url, additional_headers={"Authorization": config.API_KEY}, max_size=None) as ws:
            done = asyncio.Event()

            async def reader():
                nonlocal first_partial, model, error
                async for raw in ws:
                    m = json.loads(raw)
                    now = time.perf_counter()
                    if m.get("type") == "Begin":
                        model = m.get("configuration", {}).get("model")
                    elif m.get("type") == "Turn":
                        if first_partial is None and m.get("transcript"):
                            first_partial = now
                        if m.get("end_of_turn") and m.get("turn_is_formatted"):
                            text = m.get("utterance") or m.get("transcript", "")
                            if text.strip():
                                turns.append(TurnEvent(text, now, m.get("language_code"), m.get("words", [])))
                    elif m.get("type") == "Error":
                        error = f"{m.get('error_code')}: {m.get('error')}"
                        done.set()
                        return
                    elif m.get("type") == "Termination":
                        done.set()
                        return

            rtask = asyncio.create_task(reader())
            try:
                await paced_send(ws.send, pcm, start)
                await ws.send(json.dumps({"type": "Terminate"}))
            except websockets.ConnectionClosed:
                pass
            try:
                await asyncio.wait_for(rtask, timeout=15)
            except asyncio.TimeoutError:
                rtask.cancel()
        if error:
            raise RuntimeError(error)
        return StreamResult(turns, first_partial, start[0], model)


class Incumbent:
    """Adapter slot for the customer's current provider.

    Implement `run()` against their streaming API with the SAME pacing (paced_send) and
    return StreamResult. Use the vendor's recommended voice-agent settings, agreed with the
    customer up front, so nobody can say the comparison was rigged.
    """

    name = "incumbent"
    label = "incumbent"

    async def run(self, pcm: bytes) -> StreamResult:
        raise NotImplementedError("Add the incumbent's streaming client here (see docstring).")
