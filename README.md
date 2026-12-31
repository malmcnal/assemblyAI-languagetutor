# Phrasebook: a voice language tutor on AssemblyAI

A reference voice agent for a language-learning customer evaluating a switch to AssemblyAI. Learners ask *"how do I say X in Spanish?"*; the tutor answers out loud, pronounces the phrase in a native voice, and listens to them try it.

It also ships the thing that actually wins a rip-and-replace: **an eval harness built around how language learners talk**, designed to run the incumbent and AssemblyAI on identical audio.

The git history follows the build: a working conversation → tutoring behaviour → language handling → the eval.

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

Run the eval:

```bash
.venv/bin/python -m eval.run_eval --configs min_latency                      # the live agent's config
.venv/bin/python -m eval.run_eval --configs tuned,min_latency,long_silence   # turn-detection experiment
.venv/bin/python -m eval.run_eval --cases code_switch --voices 3             # accuracy: baseline vs prompt vs prompt+context
.venv/bin/python -m eval.agent_smoke --lang de                               # scripted conversation through the live agent
```

Results land in `eval/results/latest.md` (+ JSON with every transcript). Defaults are set for the free tier (5 new streams/min, low concurrency; concurrent-session errors are retried with backoff). On a paid key pass `--streams-per-min 100 --concurrency 8`.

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
| `eval/` | Test cases, provider adapters (AssemblyAI + incumbent slot), runner and scoring, scripted live-agent test |
| `AGENTS.md`, `.mcp.json` | AssemblyAI's coding-agent instructions and docs MCP server, for anyone extending this with an AI coding agent |

## Key decisions

**1. Cascaded STT → LLM → TTS, not a speech-to-speech black box.** In an evaluation the customer's data science team will ask "which stage is failing?" A cascade lets us measure STT accuracy, turn latency, LLM time and TTS time separately, and swap only the STT to compare against the incumbent. It also lets the customer keep their own LLM and prompts if they want; the STT is the part being replaced.

**2. Stream every stage.** STT partials arrive while the user is talking; the LLM reply is streamed and cut into sentences; each sentence goes to TTS as soon as it's complete, so the first sentence is playing while the LLM is still writing the rest. The TTS WebSocket is opened when the conversation starts and kept alive (there's no prewarm endpoint), which keeps time-to-first-audio low.

**3. Barge-in that ignores "mhm".** If the learner starts talking while the tutor is replying, the reply task is cancelled, TTS gets `Cancel`, and the browser drops queued audio. Learners say "okay… uh-huh" while listening, so it only fires when a partial transcript has 2+ non-backchannel words (AssemblyAI's recommended pattern): the tutor stops when the learner actually starts talking, not when they nod along.

**4. Honest latency numbers.** The panel shows *speech end → final transcript → first LLM token → first audio*. "Speech end" is the last word's audio timestamp mapped back to the wall-clock time that audio was sent, not the time we happened to receive the transcript. (Word timestamps stretch across long pauses, so the eval uses ground-truth speech-end times from the audio it builds instead.)

**5. Clean session hygiene.** STT and TTS sessions are always closed with `Terminate` (abandoned sockets keep billing), and the STT `Begin` message is checked against the requested model, since unknown parameters are silently ignored.

## Tutoring behaviour

**6. A tutor, not an assistant.** The prompt is built for speech: 1-3 sentences, no lists or markdown. When teaching a phrase the tutor says it, gives one plain-English tip (no IPA), and invites the learner to try it.

**7. Honest about pronunciation.** STT will often "correct" a mispronounced attempt into the right spelling, so a transcript that matches is not proof the learner said it well. The tutor is told never to claim pronunciation was perfect; it says what it heard and models the phrase again. Words with confidence below 0.6 are passed to the LLM as a hint so its tip can focus on them. This is **not** pronunciation scoring; real pronunciation assessment is a separate product question for the customer.

**8. Turn detection: my first instinct was wrong, and the eval caught it.** Learners pause mid-sentence: *"What's the German word for… … umbrella?"* Answering the half-question is the worst failure in this product. I first raised `max_turn_silence` from 1280 to 2400 ms. The eval showed that's the wrong lever. The semantic end-of-turn check fires *during* the pause whatever the ceiling (6/6 pause cases still split at 2400 ms), while ordinary questions that end on the ceiling got slower (p95 end-of-turn 1540 → 2650 ms). So the fix moved up a layer, into the agent:
- **Hold.** The formatted transcript usually marks the hesitation itself ("How do I say...", "word for, um,"). If a final turn looks unfinished (`server/turns.py`), the agent waits up to 4 s for the learner to continue instead of answering.
- **Merge.** If the learner resumes before the tutor has said much (< 1.5 s of audio), cancel and answer the combined question. The browser collapses the two bubbles into one.
- With those in place, the fastest STT preset becomes safe: `min_latency` (p95 end-of-turn **829 ms**, vs 1540 ms balanced).

The hold rule was written against these test cases, so it's overfit by construction. On real audio I'd replace it with a small classifier or a cheap LLM check, and track false holds alongside false splits (the eval reports both).

## Language handling

**9. Native pronunciation by routing TTS by language.** The LLM wraps every target-language span in `<t>…</t>`. A streaming segmenter sends English to an English TTS session and tagged spans to a target-language session (TTS language is fixed per session, and the API doesn't auto-detect). Both use the target language's native voice, so it sounds like one bilingual tutor. Segments start synthesizing as soon as they're parsed, so the Spanish phrase is ready while the English lead-in is still playing.

**10. No `language_codes`. Native code-switching plus a descriptive prompt.** Learner speech is English with target-language words mixed in. `language_codes` is a bias, not a filter: pinning `["es"]` pulls the learner's English toward Spanish, and listing `["en","es"]` risks the documented failure where a heavy accent gets transcribed in the wrong language. The realtime-agent model code-switches natively, so the config describes the audio instead ("an English-speaking learner… says Spanish words, sometimes mispronounced"). `language_detection=true` only reports the language per turn (shown in the UI); it doesn't constrain transcription, and nothing in the agent branches on it. Result: the prompt made **no measurable difference** on this set (93% → 93% target-term accuracy on code-switched turns). It's kept because it doesn't hurt, but I'd drop it if the customer's audio shows the same thing. Fewer knobs are easier to defend.

**11. The tutor feeds what it just taught back into STT.** After the tutor says *"Schmetterling"*, the learner's next turn is very likely an attempt at *"Schmetterling"*. Each reply's tagged phrases are added to `keyterms_prompt`, and the reply text goes into `agent_context`, via `UpdateConfiguration`. No reconnect, no extra latency. It turns the hardest recognition case (a beginner mispronouncing a foreign word) into a constrained one. Result: it fixed the one real miss on the code-switch set (*"Is it dischmettling or dischmettling?"* → *"der Schmetterling … die Schmetterling"*), 93% → 100%. That's one case out of 15, so it's directional, not proof.

**12. Switching language mid-session.** Picking a new language re-steers STT with `UpdateConfiguration` (new prompt) on the same stream, and reopens the two TTS sessions with the new language's voice.

## Results (synthetic set, AssemblyAI only)

All numbers are from `eval/results/`, streamed in real time against `assemblyai-stt-3-7-realtime-agent`.

**Live agent config** (`min_latency` + hold + merge), 17 cases:

| Target-term accuracy | Pause turns split by STT | Splits the learner would notice | False holds | End-of-turn p50 / p95 | WER |
|---|---|---|---|---|---|
| 100% | 6/6 | **0/6** (5/6 without hold) | 0 | 408 / 829 ms | 2% |

**Turn-detection experiment** (prompt on, all 17 cases):

| STT config | Pause splits | End-of-turn p95 |
|---|---|---|
| balanced (1280 ms ceiling) | 6/6 | 1540 ms |
| balanced, 2400 ms ceiling | 6/6 | 2650 ms |
| **min_latency (640 ms)** | 6/6 | **821 ms** |

**Accuracy experiment** (code-switched questions, 5 cases × 3 learner voices):

| Config | Target-term accuracy | WER |
|---|---|---|
| defaults | 93% | 4% |
| + audio-description prompt | 93% | 4% |
| + taught phrases as keyterms/agent_context | **100%** | 0% |

Note the gap between the two columns: 4% WER looks excellent, but the miss was the one word the learner asked about.

**Live agent, scripted German conversation** (`eval/agent_smoke.py`): speech end → tutor audio about **1.9 s**:
- end-of-turn: ~0.6 s
- LLM first token: ~1.1 s
- TTS first audio: ~0.13 s

The LLM is the largest slice, and it had one 4.8 s outlier. Only `gemma-4-31b` was available on this account; the next step is testing AssemblyAI's latency-optimised hosted model and adding LLM p95 to the eval.

**What the results don't show.** Repeat-back cases hit 100% under every config, so the synthetic audio is too easy to separate them: a ceiling, not a perfect model. Real learner audio is the only way to get real numbers. Also, an early run reported baseline at 47%. That turned out to be rate-limit errors returning empty transcripts. The harness now retries those and lists every miss with its transcript, so a number can always be traced back to audio.

**The 0/6 doesn't hold on a rerun.** Re-running the six pause cases on the live config a day later (`eval/results/rerun_pause_20261231.md`) gave **1/6** noticeable splits, not 0/6. In `pause-de-01` the STT heard *"What's the German word for, um,"* as *"What's the German word for red?"*, so the turn looked finished and the hold rule never fired. Same audio, a different transcript, and a regex that keys on the transcript's wording breaks. That's the overfitting warned about in decision 8, now with a concrete case. It's also why one run of six cases isn't a result: in the customer evaluation I'd report each number with its spread across repeated runs, and replace the rule with a classifier that doesn't depend on exact wording.

A live mic test points the same way: on a real voice the hold fired on most turns that contained a pause, far more than on the synthetic audio, and it caught every one in that session. Real learner audio will exercise this path much harder than TTS voices do.

## Winning the technical evaluation

What I'd do as the Applied AI Engineer on this deal:

**Week 0: agree the rules before anyone runs anything.**
- Get the *real* failure stories from their team. My guesses, to confirm: foreign words mangled, learners cut off mid-thought, latency that makes it feel like a call center.
- Translate those into success criteria with thresholds both sides sign off on, e.g. target-term accuracy ≥ X%, false turn splits ≤ Y%, p95 speech-end → first audio ≤ Z ms, cost per learner-hour.
- Agree *before* results exist that aggregate WER is a secondary metric. Their data science team will default to it. It's dominated by English filler and hides exactly the errors their users notice. Correcting that methodology up front is worth more than any model improvement.

**Test set: their audio, not ours.** 200–500 real learner turns sampled across languages, proficiency levels and devices, with human transcripts and labelled target terms. The synthetic set in `eval/cases.json` is a scaffold that shows the categories (plain questions, code-switching, repeat-back attempts, thinking pauses). TTS voices aren't learners. I'd say that out loud in the meeting rather than let them discover it.

**Fair head-to-head.** Same audio, same real-time pacing, same scoring code, and each vendor on its own recommended voice-agent settings, documented. `eval/providers.py` has the incumbent adapter slot. Report per category and per language, not just one blended number, and include where AssemblyAI loses. A data science team trusts a vendor that shows its own losses.

**Tune, then pilot.** Run the tuning levers (prompt, keyterms-from-context, turn silence) as separate configs so they can see which change produced which gain. Then a shadow or A/B pilot on a slice of live traffic, measured on product metrics they already track: session length, repeat-requests ("sorry, can you say that again?"), lesson completion.

**Close on what they'd own:** cost per learner-hour at their volume, US/EU data residency (streaming and TTS both have EU endpoints, relevant for EU learners and minors' data), concurrency limits, and a migration plan where only the STT changes on day one if they want to keep their LLM/TTS.

## Limitations / next steps

- The synthetic eval audio is TTS, not learners. Drop real recordings in `eval/audio/real/<case_id>.raw` (16 kHz mono PCM16) and they override the synthetic audio for that case.
- No pronunciation scoring. Possible next step: compare word-level confidence and timings of the learner's attempt against the tutor's reference audio, or partner with a dedicated pronunciation-assessment model.
- The incumbent adapter is a stub until we know the vendor and have their keys.
- `language_detection` is display-only. It labelled *"What's the German word for, um,"* as German, so nothing in the agent branches on it.
- No automatic reconnect. If the STT or TTS connection drops mid-session (seen once in testing, a network reset that took both down), the learner gets an error message and restarts the session; the server no longer crashes the browser connection. Production would reconnect STT with the same prompt/keyterms and reopen TTS transparently.
- Single-process server, no auth. A production version would mint temporary tokens per session and add per-tenant region routing.
