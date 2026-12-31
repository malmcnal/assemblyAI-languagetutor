# Phrasebook: a voice language tutor on AssemblyAI

A reference voice agent for a language-learning customer evaluating a switch to AssemblyAI. Learners ask *"how do I say X in Spanish?"*; the tutor answers out loud and teaches them how to say it.

> **Build status: piece 1 of 3, a working conversation.** Next: tutoring behaviour, then language handling.

```
Browser mic ──PCM16 16kHz──▶ FastAPI ──▶ AssemblyAI Streaming STT (assemblyai-stt-3-7-realtime-agent)
   ▲                            │              │ Turn (end_of_turn)
   │                            │              ▼
   │                            │        LLM Gateway (gemma-4-31b, streamed)
   │                            │              │ split into sentences as they stream
   │                            │              ▼
   └──── PCM 24kHz ◀────────────┴──────── Streaming TTS session (aai-montgomery)
```

Every model call (STT, LLM, TTS) is AssemblyAI, with one API key. The three products are called directly rather than through the Voice Agent API, so each stage can be measured and tuned on its own.

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env   # add ASSEMBLYAI_API_KEY
.venv/bin/uvicorn server.app:app --port 8000
```

Open http://localhost:8000 and click **Start talking**. Use headphones: the browser's echo cancellation helps, but speaker bleed into the mic will trigger barge-in.

## Code map

| Path | What |
|---|---|
| `server/app.py` | FastAPI: serves the client, one browser WebSocket per conversation. The API key never leaves the server. |
| `server/agent.py` | One conversation: turn handling, barge-in, reply pipeline, latency metrics |
| `server/stt.py` | Streaming STT v3 client + its config |
| `server/llm.py` | LLM Gateway streaming + sentence segmenter |
| `server/tts.py` | Streaming TTS session, cancel for barge-in |
| `server/config.py` | Every tunable in one place |
| `static/` | Browser client: AudioWorklet mic capture → 16 kHz PCM, playback, live latency panel |
| `AGENTS.md`, `.mcp.json` | AssemblyAI's coding-agent instructions and docs MCP server, for anyone extending this with an AI coding agent |

## Key decisions

**1. Cascaded STT → LLM → TTS, not a speech-to-speech black box.** In an evaluation the customer's data science team will ask "which stage is failing?" A cascade lets us measure STT accuracy, turn latency, LLM time and TTS time separately, and swap only the STT to compare against the incumbent. It also lets the customer keep their own LLM and prompts if they want; the STT is the part being replaced.

**2. Stream every stage.** STT partials arrive while the user is talking; the LLM reply is streamed and cut into sentences; each sentence goes to TTS as soon as it's complete, so the first sentence is playing while the LLM is still writing the rest. The TTS WebSocket is opened when the conversation starts and kept alive (there's no prewarm endpoint), which keeps time-to-first-audio low.

**3. Barge-in.** If the user starts talking while the agent is replying (a partial transcript with 2+ words), the reply task is cancelled, TTS gets `Cancel`, and the browser drops queued audio.

**4. Honest latency numbers.** The panel shows *speech end → final transcript → first LLM token → first audio*. "Speech end" is the last word's audio timestamp mapped back to the wall-clock time that audio was sent, not the time we happened to receive the transcript.

**5. Clean session hygiene.** STT and TTS sessions are always closed with `Terminate` (abandoned sockets keep billing), and the STT `Begin` message is checked against the requested model, since unknown parameters are silently ignored.
