# Eval results (assemblyai-stt-3-7-realtime-agent)

| Config | Target terms (strict) | Target terms (lenient) | STT turn splits | Noticeable splits (merge only) | Noticeable splits (hold + merge) | False holds | EOT p50 ms | EOT p95 ms | WER |
|---|---|---|---|---|---|---|---|---|---|
| min_latency | 100% | 100% | 100% | 83% | 0% | 0 | 408 | 829 | 2% |

## By category (strict target-term accuracy)

| Config | ask_en | code_switch | repeat_back | thinking_pause |
|---|---|---|---|---|
| min_latency | 100% | 100% | 100% | 100% |

## Misses

- **min_latency / cs-es-01**: heard “What does mariposa mean? In English.” — split into 2 turns (merged by agent)
- **min_latency / pause-es-01**: heard “How do I say... I'm allergic to peanuts in Spanish?” — split into 2 turns (learner would notice)
- **min_latency / pause-de-01**: heard “What's the German word for...? Umbrella?” — split into 2 turns (learner would notice)
- **min_latency / pause-fr-01**: heard “Is it lee or law? For the word voiture?” — split into 2 turns (merged by agent)
- **min_latency / pause-it-01**: heard “Can you tell me how to say um? I'm lost in Italian.” — split into 2 turns (learner would notice)
- **min_latency / pause-es-02**: heard “How do you say... My suitcase is lost in Spanish.” — split into 2 turns (learner would notice)
- **min_latency / pause-de-02**: heard “What's the German word for, um, Receipt?” — split into 2 turns (learner would notice)
