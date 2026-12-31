# Phrasebook: a voice language tutor on AssemblyAI

A reference voice agent for a language-learning customer evaluating a switch to AssemblyAI. Learners ask *"how do I say X in Spanish?"*; the tutor answers out loud, pronounces the phrase in a native voice, and listens to them try it.

> **Build status: pieces 1-3 done** (working conversation → tutoring behaviour → language handling). Next: the evaluation harness.

```
Browser mic ──PCM16 16kHz──▶ FastAPI ──▶ AssemblyAI Streaming STT (assemblyai-stt-3-7-realtime-agent)
   ▲                            │              │ Turn (end_of_turn)
   │                            │              ▼
   │                            │        LLM Gateway (gemma-4-31b, streamed)  
   │                            │              │ "In Spanish you say <t>¿Dónde está…?</t> …"
   │                            │              ▼  split by language
   │                            │     ┌── English segments ──▶ TTS session (language=english)
   └──── PCM 24kHz ◀────────────┴─────┴── <t> segments ─────▶ TTS session (language=spanish)
                                         taught phrases ──▶ STT keyterms + agent_context (next turn)
```

Every model call (STT, LLM, TTS) is AssemblyAI, with one API key. The three products are called directly rather than through the Voice Agent API, so each stage can be measured and tuned on its own.

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env   # add ASSEMBLYAI_API_KEY
.venv/bin/uvicorn server.app:app --port 8000
```

Open http://localhost:8000, pick a language, click **Start talking**. Use headphones: the browser's echo cancellation helps, but speaker bleed into the mic will trigger barge-in.

## Code map

| Path | What |
|---|---|
| `server/app.py` | FastAPI: serves the client, one browser WebSocket per conversation. The API key never leaves the server. |
| `server/agent.py` | One conversation: turn handling (hold + merge), barge-in, reply pipeline, latency metrics, context feedback into STT |
| `server/stt.py` | Streaming STT v3 client + the STT config (prompt, turn silence, language handling) |
| `server/llm.py` | LLM Gateway streaming, tutor prompt, and the `<t>` segmenter that splits replies by language |
| `server/turns.py` | "Does this final turn look unfinished?" rule used to hold turns |
| `server/tts.py` | Streaming TTS session (one per spoken language), cancel for barge-in |
| `server/config.py` | Every tunable in one place |
| `static/` | Browser client: AudioWorklet mic capture → 16 kHz PCM, playback, live latency panel |
| `AGENTS.md`, `.mcp.json` | AssemblyAI's coding-agent instructions and docs MCP server, for anyone extending this with an AI coding agent |

## Key decisions

**1. Cascaded STT → LLM → TTS, not a speech-to-speech black box.** In an evaluation the customer's data science team will ask "which stage is failing?" A cascade lets us measure STT accuracy, turn latency, LLM time and TTS time separately, and swap only the STT to compare against the incumbent. It also lets the customer keep their own LLM and prompts if they want; the STT is the part being replaced.

**2. Stream every stage.** STT partials arrive while the user is talking; the LLM reply is streamed and cut into sentences; each sentence goes to TTS as soon as it's complete, so the first sentence is playing while the LLM is still writing the rest. The TTS WebSocket is opened when the conversation starts and kept alive (there's no prewarm endpoint), which keeps time-to-first-audio low.

**3. Barge-in that ignores "mhm".** If the learner starts talking while the tutor is replying, the reply task is cancelled, TTS gets `Cancel`, and the browser drops queued audio. Learners say "okay… uh-huh" while listening, so it only fires when a partial transcript has 2+ non-backchannel words (AssemblyAI's recommended pattern): the tutor stops when the learner actually starts talking, not when they nod along.

**4. Honest latency numbers.** The panel shows *speech end → final transcript → first LLM token → first audio*. "Speech end" is the last word's audio timestamp mapped back to the wall-clock time that audio was sent, not the time we happened to receive the transcript.

**5. Clean session hygiene.** STT and TTS sessions are always closed with `Terminate` (abandoned sockets keep billing), and the STT `Begin` message is checked against the requested model, since unknown parameters are silently ignored.

## Tutoring behaviour

**6. A tutor, not an assistant.** The prompt is built for speech: 1-3 sentences, no lists or markdown. When teaching a phrase the tutor says it, gives one plain-English tip (no IPA), and invites the learner to try it.

**7. Honest about pronunciation.** STT will often "correct" a mispronounced attempt into the right spelling, so a transcript that matches is not proof the learner said it well. The tutor is told never to claim pronunciation was perfect; it says what it heard and models the phrase again. Words with confidence below 0.6 are passed to the LLM as a hint so its tip can focus on them. This is **not** pronunciation scoring; real pronunciation assessment is a separate product question for the customer.

**8. Learners pause mid-question, so turn handling lives in the agent.** *"What's the German word for… … umbrella?"* Answering the half-question is the worst failure in this product. The obvious lever is a longer `max_turn_silence`, but that makes every ordinary question wait for the longer ceiling too. Instead:
- **Hold.** The formatted transcript usually marks the hesitation itself ("How do I say...", "word for, um,"). If a final turn looks unfinished (`server/turns.py`), the agent waits up to 4 s for the learner to continue instead of answering.
- **Merge.** If the learner resumes before the tutor has said much (< 1.5 s of audio), cancel and answer the combined question. The browser collapses the two bubbles into one.
- With pauses handled there, STT can run on the fastest preset, `min_latency` (640 ms silence ceiling vs 1280 ms for `balanced`).

The hold rule is hand-written, so it's only as good as the phrasings it anticipates. On real audio I'd replace it with a small classifier or a cheap LLM check, and track false holds alongside false splits.

## Language handling

**9. Native pronunciation by routing TTS by language.** The LLM wraps every target-language span in `<t>…</t>`. A streaming segmenter sends English to an English TTS session and tagged spans to a target-language session (TTS language is fixed per session, and the API doesn't auto-detect). Both use the target language's native voice, so it sounds like one bilingual tutor. Segments start synthesizing as soon as they're parsed, so the Spanish phrase is ready while the English lead-in is still playing.

**10. No `language_codes`. Native code-switching plus a descriptive prompt.** Learner speech is English with target-language words mixed in. `language_codes` is a bias, not a filter: pinning `["es"]` pulls the learner's English toward Spanish, and listing `["en","es"]` risks the documented failure where a heavy accent gets transcribed in the wrong language. The realtime-agent model code-switches natively, so the config describes the audio instead ("an English-speaking learner… says Spanish words, sometimes mispronounced"). `language_detection=true` only reports the language per turn (shown in the UI); it doesn't constrain transcription, and nothing in the agent branches on it.

**11. The tutor feeds what it just taught back into STT.** After the tutor says *"Schmetterling"*, the learner's next turn is very likely an attempt at *"Schmetterling"*. Each reply's tagged phrases are added to `keyterms_prompt`, and the reply text goes into `agent_context`, via `UpdateConfiguration`. No reconnect, no extra latency. It turns the hardest recognition case (a beginner mispronouncing a foreign word) into a constrained one.

**12. Switching language mid-session.** Picking a new language re-steers STT with `UpdateConfiguration` (new prompt) on the same stream, and reopens the two TTS sessions with the new language's voice.
