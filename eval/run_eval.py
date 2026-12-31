"""Language-learner STT eval: the metrics that decide whether THIS product works.

Usage:
  python -m eval.run_eval                 # baseline vs tuned vs tuned+context
  python -m eval.run_eval --sweep         # max_turn_silence sweep for the pause cases
  python -m eval.run_eval --configs tuned --cases pause

Why not just WER? A tutor answer is right or wrong based on whether a handful of words
survived: the foreign word the learner said and the English phrase they asked about.
Aggregate WER is dominated by "how do I say ... in" filler and hides exactly those errors.
We report WER anyway, next to the metrics that matter, so the gap is visible.

Metrics per config:
  term_acc_strict   target terms found verbatim (accents matter: "estación" != "estacion")
  term_acc_lenient  same, accent/case-insensitive (what the LLM can still recover from)
  false_split_rate  pause cases where STT ended the turn early (raw STT behaviour)
  visible_split     ...and the learner resumed AFTER the tutor would have started talking,
                    so the agent's continuation-merge can't hide it (what the user feels)
  eot_p50/p95       ms from end of speech to the final transcript (turn latency)
  wer               classic word error rate, for comparison
"""
import argparse
import asyncio
import json
import statistics
import time
import unicodedata
from datetime import datetime
from pathlib import Path

from server import config
from server.tts import synthesize_pcm16k
from server.turns import looks_incomplete

from .providers import AssemblyAI, Incumbent

ROOT = Path(__file__).resolve().parent
AUDIO = ROOT / "audio"
RESULTS = ROOT / "results"

# Simulated learners: English-native voices. When they speak target-language text we keep
# the English voice (with the TTS language set to the target) to approximate an accented
# learner. This is a proxy, not a substitute for the customer's real user audio; see README.
LEARNER_VOICES = ["aai-montgomery", "aai-selena", "aai-kendra"]

PROMPT = lambda lang: (
    f"An English-speaking language learner talking to a {config.LANGUAGES[lang][0]} tutor. "
    f"The learner speaks mostly English but says {config.LANGUAGES[lang][0]} words and phrases, "
    f"sometimes mispronounced, and pauses while searching for words."
)


def build_configs(case, names, sweep):
    lang = case["lang"]
    out = {}
    if sweep:
        for ms in (1280, 1800, 2400, 3200):
            out[f"max_silence_{ms}"] = AssemblyAI(f"max_silence_{ms}", {
                "mode": "balanced", "prompt": PROMPT(lang), "max_turn_silence": ms})
        return out
    all_cfgs = {
        # Out-of-the-box voice-agent defaults: what a customer gets on day one.
        "baseline": AssemblyAI("baseline", {"mode": "balanced"}),
        # Live-agent config: balanced turn detection + an audio-description prompt.
        "tuned": AssemblyAI("tuned", {
            "mode": "balanced", "prompt": PROMPT(lang),
            "min_turn_silence": 128, "max_turn_silence": 1280}),
        # Faster turn ending (max 640 ms). The live agent's config (with hold + merge on top).
        "min_latency": AssemblyAI("min_latency", {"mode": "min_latency", "prompt": PROMPT(lang)}),
        # Rejected idea, kept for the record: a longer silence ceiling for thinking pauses.
        "long_silence": AssemblyAI("long_silence", {
            "mode": "balanced", "prompt": PROMPT(lang), "max_turn_silence": 2400}),
        # Tuned + the conversational context the live agent feeds back after each reply
        # (the phrase it just taught becomes a keyterm). Only fair for cases where the agent
        # would plausibly have just said the term, i.e. code-switch and repeat-back.
        "tuned+context": AssemblyAI("tuned+context", {
            "mode": "balanced", "prompt": PROMPT(lang),
            "min_turn_silence": 128, "max_turn_silence": 1280,
            **({"keyterms_prompt": case["target_terms"]} if case["category"] in ("code_switch", "repeat_back") else {})}),
        "incumbent": Incumbent(),
    }
    return {n: all_cfgs[n] for n in names}


# ---------- audio ----------------------------------------------------------------

def silence(ms):
    return b"\x00\x00" * int(16 * ms)


def trim_trailing_silence(pcm: bytes, thresh=300) -> bytes:
    import array
    a = array.array("h", pcm)
    win = 160  # 10 ms
    end = len(a)
    while end > win and max(abs(x) for x in a[end - win:end]) < thresh:
        end -= win
    return a[:end].tobytes()


async def case_audio(case, voice_idx):
    """Returns (pcm, speech_end_ms, resume_ms_list). Real recordings in eval/audio/real/<id>.raw
    win (resume times unknown for those, so visible-split isn't scored)."""
    real = AUDIO / "real" / f"{case['id']}.raw"
    if real.exists():
        pcm = real.read_bytes()
        speech = trim_trailing_silence(pcm)
        return pcm + silence(3000), len(speech) / 32, []
    voice = LEARNER_VOICES[voice_idx % len(LEARNER_VOICES)]
    base = case["id"].split("@")[0]
    cache = AUDIO / "tts" / f"{base}__{voice}.raw"
    meta = cache.with_suffix(".json")
    if not (cache.exists() and meta.exists()):
        cache.parent.mkdir(parents=True, exist_ok=True)
        parts, resumes, pos = [], [], 0.0
        for seg in case["segments"]:
            if "pause_ms" in seg:
                parts.append(silence(seg["pause_ms"]))
                pos += seg["pause_ms"]
                resumes.append(pos)
            else:
                lang = config.LANGUAGES[case["voice_lang"]][1] if case.get("voice_lang") else "english"
                pcm = await synthesize_pcm16k(seg["text"], voice, lang)
                parts.append(trim_trailing_silence(pcm))
                pos += len(parts[-1]) / 32
        cache.write_bytes(b"".join(parts))
        meta.write_text(json.dumps({"resumes_ms": resumes}))
    speech = cache.read_bytes()
    # 300 ms lead-in, then 3 s of trailing silence so every turn has room to end naturally.
    pcm = silence(300) + speech + silence(3000)
    resumes = [300 + r for r in json.loads(meta.read_text())["resumes_ms"]]
    return pcm, 300 + len(speech) / 32, resumes


# ---------- scoring --------------------------------------------------------------

def norm(s, lenient):
    s = s.lower()
    if lenient:
        s = "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")
    s = "".join(c if c.isalnum() or c.isspace() or c in "'-" else " " for c in s)
    return " ".join(s.split())


def wer(ref, hyp):
    r, h = norm(ref, True).split(), norm(hyp, True).split()
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)] / max(1, len(r))


AGENT_FIRST_AUDIO_MS = 1100  # measured: LLM first token ~1000 ms + TTS first audio ~120 ms


def visible_split(res, resumes_ms, hold_ms=0):
    """A split the learner notices: STT ended the turn during a pause, and the tutor
    (which starts talking ~AGENT_FIRST_AUDIO_MS after a final turn) would have begun
    speaking before the learner resumed. Uses ground-truth resume times from the audio
    we built; word timestamps after a pause stretch across the silence, so they can't
    be trusted for this."""
    finals = [(t.recv - res.stream_start) * 1000 for t in res.turns]
    prev_resume = 0
    for resume in resumes_ms:
        # finals that landed inside this pause (after speech before it began, before resume)
        inside = [i for i, f in enumerate(finals) if prev_resume < f < resume]
        if inside:
            i = inside[0]
            # With the agent's hold, an unfinished-looking fragment buys HOLD_S of waiting.
            wait = AGENT_FIRST_AUDIO_MS + (hold_ms if hold_ms and looks_incomplete(res.turns[i].text) else 0)
            if finals[i] + wait < resume:
                return True
        prev_resume = resume
    return False


def score(case, res, speech_end_ms, resumes_ms=()):
    hyp = " ".join(t.text for t in res.turns)
    ref = " ".join(s["text"] for s in case["segments"] if "text" in s)
    terms = case["target_terms"]
    strict = sum(norm(t, False) in norm(hyp, False) for t in terms) / len(terms)
    lenient = sum(norm(t, True) in norm(hyp, True) for t in terms) / len(terms)
    eot = None
    if res.turns:
        speech_end_wall = res.stream_start + speech_end_ms / 1000
        eot = (res.turns[-1].recv - speech_end_wall) * 1000
    return {
        "id": case["id"], "category": case["category"], "lang": case["lang"],
        "reference": ref, "hypothesis": hyp, "turns": [t.text for t in res.turns],
        "languages": [t.language for t in res.turns],
        "n_turns": len(res.turns), "false_split": len(res.turns) > case["expect_turns"],
        "visible_split": len(res.turns) > case["expect_turns"] and visible_split(res, resumes_ms),
        "visible_split_with_hold": len(res.turns) > case["expect_turns"] and visible_split(res, resumes_ms, config.HOLD_S * 1000),
        # an answered half-question we'd hold on wrongly is also a cost: track false holds
        "false_hold": len(res.turns) <= case["expect_turns"] and any(looks_incomplete(t.text) for t in res.turns),
        "final_recv_ms": [round((t.recv - res.stream_start) * 1000) for t in res.turns],
        "term_acc_strict": strict, "term_acc_lenient": lenient,
        "eot_ms": eot, "wer": wer(ref, hyp), "model": res.model, "error": res.error,
    }


def pct(xs, p):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def summarize(rows):
    pause = [r for r in rows if r["category"] == "thinking_pause"]
    return {
        "n": len(rows),
        "term_acc_strict": statistics.mean(r["term_acc_strict"] for r in rows),
        "term_acc_lenient": statistics.mean(r["term_acc_lenient"] for r in rows),
        "false_split_rate": (sum(r["false_split"] for r in pause) / len(pause)) if pause else None,
        "visible_split_rate": (sum(r.get("visible_split", False) for r in pause) / len(pause)) if pause else None,
        "visible_with_hold_rate": (sum(r.get("visible_split_with_hold", False) for r in pause) / len(pause)) if pause else None,
        "false_holds": sum(r.get("false_hold", False) for r in rows),
        "eot_p50": pct([r["eot_ms"] for r in rows if r["category"] != "thinking_pause"], 0.5),
        "eot_p95": pct([r["eot_ms"] for r in rows if r["category"] != "thinking_pause"], 0.95),
        "wer": statistics.mean(r["wer"] for r in rows),
        "errors": sum(1 for r in rows if r["error"]),
    }


# ---------- runner ---------------------------------------------------------------

class RateLimiter:
    """Free tier allows 5 new streams/minute; pay-as-you-go 200. Default to safe."""

    def __init__(self, per_min):
        self.gap = 60 / per_min
        self.next = 0.0
        self.lock = asyncio.Lock()

    async def wait(self):
        async with self.lock:
            now = time.monotonic()
            if now < self.next:
                await asyncio.sleep(self.next - now)
            self.next = max(now, self.next) + self.gap


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--configs", default="baseline,tuned,tuned+context")
    ap.add_argument("--cases", default="", help="filter: substring of id or category")
    ap.add_argument("--sweep", action="store_true", help="max_turn_silence sweep")
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--streams-per-min", type=float, default=5)
    ap.add_argument("--voices", type=int, default=1, help="run each case with N learner voices")
    args = ap.parse_args()
    if not config.API_KEY:
        raise SystemExit("Set ASSEMBLYAI_API_KEY in .env")

    cases = json.loads((ROOT / "cases.json").read_text())["cases"]
    if args.cases:
        cases = [c for c in cases if args.cases in c["id"] or args.cases in c["category"]]
    names = args.configs.split(",")
    if args.voices > 1:
        cases = [{**c, "id": f"{c['id']}@v{v}", "_voice": v} for c in cases for v in range(args.voices)]

    print(f"Building audio for {len(cases)} cases...")
    audio = {c["id"]: await case_audio(c, c.get("_voice", i)) for i, c in enumerate(cases)}

    sem, limiter = asyncio.Semaphore(args.concurrency), RateLimiter(args.streams_per_min)
    rows: dict[str, list] = {}

    async def one(case, cfg_name, provider):
        pcm, speech_end, resumes = audio[case["id"]]
        async with sem:
            try:
                for attempt in range(5):
                    await limiter.wait()
                    try:
                        res = await provider.run(pcm)
                        break
                    except RuntimeError as e:
                        # Free tier: a just-closed session can still count against the
                        # concurrency limit for a few seconds. Back off and retry.
                        if "concurrent" not in str(e) or attempt == 4:
                            raise
                        await asyncio.sleep(10 * (attempt + 1))
                row = score(case, res, speech_end, resumes)
            except NotImplementedError:
                return
            except Exception as e:
                row = {"id": case["id"], "category": case["category"], "lang": case["lang"], "error": str(e),
                       "term_acc_strict": 0, "term_acc_lenient": 0, "false_split": False,
                       "visible_split": False, "visible_split_with_hold": False, "false_hold": False, "eot_ms": None,
                       "wer": 1.0, "hypothesis": "", "turns": [], "n_turns": 0}
        rows.setdefault(cfg_name, []).append(row)
        flag = (" SPLIT(visible)" if row.get("visible_split") else " SPLIT(merged)") if row.get("false_split") else ""
        print(f"  [{cfg_name:>14}] {case['id']:<12} terms={row['term_acc_strict']:.2f} "
              f"eot={row['eot_ms'] and round(row['eot_ms'])}ms{flag}  “{row['hypothesis']}”"
              + (f"  ERROR {row['error']}" if row.get("error") else ""))

    jobs = [one(c, n, p) for c in cases for n, p in build_configs(c, names, args.sweep).items()]
    print(f"Running {len(jobs)} streams (real-time paced, {args.streams_per_min}/min)...")
    await asyncio.gather(*jobs)

    summary = {n: summarize(r) for n, r in rows.items()}
    by_cat = {n: {cat: summarize([x for x in r if x["category"] == cat])
                  for cat in sorted({x["category"] for x in r})} for n, r in rows.items()}
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    RESULTS.mkdir(exist_ok=True)
    out = {"stt_model": config.STT_MODEL, "summary": summary, "by_category": by_cat, "rows": rows}
    (RESULTS / f"{stamp}.json").write_text(json.dumps(out, indent=2, ensure_ascii=False))
    md = report_md(out)
    (RESULTS / f"{stamp}.md").write_text(md)
    (RESULTS / "latest.md").write_text(md)
    print("\n" + md)


def report_md(out):
    f = lambda v, pctg=False: "–" if v is None else (f"{v*100:.0f}%" if pctg else f"{v:.0f}")
    lines = [f"# Eval results ({out['stt_model']})", "",
             "| Config | Target terms (strict) | Target terms (lenient) | STT turn splits | Noticeable splits (merge only) | Noticeable splits (hold + merge) | False holds | EOT p50 ms | EOT p95 ms | WER |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for n, s in out["summary"].items():
        lines.append(f"| {n} | {f(s['term_acc_strict'], 1)} | {f(s['term_acc_lenient'], 1)} | "
                     f"{f(s['false_split_rate'], 1)} | {f(s.get('visible_split_rate'), 1)} | {f(s.get('visible_with_hold_rate'), 1)} | {s.get('false_holds', 0)} | {f(s['eot_p50'])} | {f(s['eot_p95'])} | {f(s['wer'], 1)} |")
    lines += ["", "## By category (strict target-term accuracy)", "",
              "| Config | " + " | ".join(sorted(next(iter(out["by_category"].values())).keys())) + " |",
              "|---|" + "---|" * len(next(iter(out["by_category"].values())))]
    for n, cats in out["by_category"].items():
        lines.append(f"| {n} | " + " | ".join(f(cats[c]["term_acc_strict"], 1) for c in sorted(cats)) + " |")
    lines += ["", "## Misses", ""]
    for n, rs in out["rows"].items():
        for r in rs:
            if r["term_acc_strict"] < 1 or r["false_split"]:
                lines.append(f"- **{n} / {r['id']}**: heard “{r['hypothesis']}”" +
                             (f" — split into {r['n_turns']} turns" + (" (learner would notice, even with hold)" if r.get("visible_split_with_hold") else " (hidden by agent hold/merge)") if r["false_split"] else ""))
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    asyncio.run(main())
