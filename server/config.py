"""All tunables live here so the eval harness and the live agent share one source of truth."""
import os

from dotenv import load_dotenv

load_dotenv()

API_KEY = os.environ.get("ASSEMBLYAI_API_KEY", "")

STT_URL = os.environ.get("AAI_STT_URL", "wss://streaming.assemblyai.com/v3/ws")
TTS_URL = os.environ.get("AAI_TTS_URL", "wss://tts.us.assemblyai.com/v1/ws")
TTS_HTTP_URL = os.environ.get("AAI_TTS_HTTP_URL", "https://tts.us.assemblyai.com/v1/speech")
LLM_URL = os.environ.get("AAI_LLM_URL", "https://llmgw.us.assemblyai.com/v1/chat/completions")

STT_MODEL = os.environ.get("STT_MODEL", "assemblyai-stt-3-7-realtime-agent")
LLM_MODEL = os.environ.get("LLM_MODEL", "gemma-4-31b")
TTS_SAMPLE_RATE = 24000

# Turn detection. Learners pause mid-sentence while they search for a word
# ("How do I say... um... 'umbrella'?"). First instinct was to raise max_turn_silence
# (1280 -> 2400 ms). The eval says no: it fixed 1 of 4 pause cases but pushed p95
# end-of-turn from ~1.5 s to ~2.6 s, because many ordinary questions end on the silence
# ceiling, not the semantic check. So we keep the balanced preset and fix pauses one layer
# up, in two ways (agent.py):
#  - HOLD: if a final turn looks unfinished ("How do I say...", "word for, um,"), wait up to
#    HOLD_S for the learner to continue instead of answering a half-question (server/turns.py).
#  - MERGE: if the learner resumes before the tutor has said much, cancel and answer the
#    combined question.
# With those in place, min_latency (max 640 ms) beat balanced in the eval: p95 end-of-turn
# 821 ms vs 1540 ms with no additional splits.
STT_MODE = os.environ.get("STT_MODE", "min_latency")
# Unset = use the mode's preset (min_latency: 128 / 640 ms).
MIN_TURN_SILENCE_MS = int(os.environ["MIN_TURN_SILENCE_MS"]) if os.environ.get("MIN_TURN_SILENCE_MS") else None
MAX_TURN_SILENCE_MS = int(os.environ["MAX_TURN_SILENCE_MS"]) if os.environ.get("MAX_TURN_SILENCE_MS") else None
HOLD_S = float(os.environ.get("HOLD_S", "4"))
# Merge a new turn into the previous one if the tutor had spoken less than this much
# of its reply when the learner resumed talking.
CONTINUATION_MAX_AUDIO_S = float(os.environ.get("CONTINUATION_MAX_AUDIO_S", "1.5"))

LANGUAGES = {
    # code: (name used in prompts, TTS `language` value, native TTS voice)
    "es": ("Spanish", "spanish", "aai-antonioluis"),
    "fr": ("French", "french", "aai-donatien"),
    "de": ("German", "german", "aai-magdalena"),
    "it": ("Italian", "italian", "aai-giada"),
    "pt": ("Portuguese", "portuguese", "aai-nelson"),
}

# One persona speaks both languages: the target language's native voice, with the
# TTS `language` switched per segment so each phrase gets the right phonology.
# Set TUTOR_VOICE_EN to use a separate English voice for explanations instead.
TUTOR_VOICE_EN = os.environ.get("TUTOR_VOICE_EN", "")

# Barge-in filter (from AssemblyAI's voice-agent guide): don't let "mhm"/"okay"
# interrupt the tutor mid-sentence.
BACKCHANNELS = {"mhm", "mm", "hmm", "uh", "um", "uh-huh", "yeah", "yes", "okay", "ok", "right", "sure", "si", "sí", "oui", "ja"}
BARGE_IN_MIN_WORDS = 2
