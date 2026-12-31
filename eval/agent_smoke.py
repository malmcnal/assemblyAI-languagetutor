"""Scripted end-to-end test of the LIVE agent (server must be running).

Acts as the browser: connects to /ws, streams a learner's turns as real-time audio, and
prints every event plus the per-turn latency breakdown. Turn 2 is the learner repeating
the phrase the tutor just taught, which exercises the keyterm/agent_context feedback loop.

  .venv/bin/uvicorn server.app:app --port 8000
  .venv/bin/python -m eval.agent_smoke --lang de
"""
import argparse
import asyncio
import json

import websockets

from server import config
from server.tts import synthesize_pcm16k

from .providers import paced_send
from .run_eval import silence, trim_trailing_silence

SCRIPTS = {
    "de": [("english", "How do I say where is the train station in German?"),
           ("german", "Wo ist der Bahnhof?"),
           # thinking pause: exercises the agent's hold on an unfinished-looking turn
           [("english", "What's the German word for, um,"), 3000, ("english", "receipt?")]],
    "es": [("english", "How do I say where is the train station in Spanish?"),
           ("spanish", "¿Dónde está la estación de tren?")],
    "fr": [("english", "How do you say I would like a croissant in French?"),
           ("french", "Je voudrais un croissant.")],
}
LEARNER = "aai-selena"  # English-native voice, so turn 2 sounds like a learner, not a native


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", default="de", choices=SCRIPTS)
    ap.add_argument("--url", default="ws://localhost:8000/ws")
    args = ap.parse_args()

    turns = []
    for turn in SCRIPTS[args.lang]:
        parts = []
        for seg in (turn if isinstance(turn, list) else [turn]):
            if isinstance(seg, int):
                parts.append(silence(seg))
            else:
                parts.append(trim_trailing_silence(await synthesize_pcm16k(seg[1], LEARNER, seg[0])))
        turns.append(b"".join(parts))

    async with websockets.connect(args.url, max_size=None) as ws:
        await ws.send(json.dumps({"type": "start", "target_language": args.lang}))
        done = asyncio.Event()
        audio_s = 0.0

        async def reader():
            nonlocal audio_s
            async for raw in ws:
                m = json.loads(raw)
                t = m["type"]
                if t == "audio":
                    audio_s += len(m["data"]) * 3 / 4 / 2 / m["sample_rate"]
                elif t == "partial":
                    pass
                elif t == "agent_done":
                    print(f"  TUTOR (raw): {m['text']}\n  tutor audio: {audio_s:.1f}s")
                    audio_s = 0.0
                    done.set()
                elif t == "metrics":
                    print(f"  latency: eot={m['eot_ms'] and round(m['eot_ms'])}ms  llm={m['llm_ms'] and round(m['llm_ms'])}ms  "
                          f"tts={m['tts_ms'] and round(m['tts_ms'])}ms  TOTAL speech-end→audio={m['total_ms'] and round(m['total_ms'])}ms")
                elif t == "user_turn":
                    print(f"\nLEARNER: {m['text']}   (detected: {m['languages']}{', MERGED' if m.get('merged') else ''})")
                else:
                    print(f"  [{t}] {m.get('text', '')}"[:300])

        rtask = asyncio.create_task(reader())
        await asyncio.sleep(1.5)  # let STT + TTS sessions open
        for pcm in turns:
            done.clear()
            await paced_send(ws.send, silence(300) + pcm + silence(2500), [])
            # keep the mic "open" with silence while the tutor answers, like a real browser
            while not done.is_set():
                await ws.send(silence(50))
                await asyncio.sleep(0.05)
            # tutor audio plays in real time in a browser; wait roughly that long before the learner replies
            await paced_send(ws.send, silence(4000), [])
        await ws.send(json.dumps({"type": "stop"}))
        rtask.cancel()


if __name__ == "__main__":
    asyncio.run(main())
