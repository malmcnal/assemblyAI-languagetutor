# Eval results (assemblyai-stt-3-7-realtime-agent)

| Config | Target terms (strict) | Target terms (lenient) | STT turn splits | Splits learner notices | EOT p50 ms | EOT p95 ms | WER |
|---|---|---|---|---|---|---|---|
| baseline | 100% | 100% | – | – | 387 | 427 | 2% |
| tuned | 100% | 100% | – | – | 392 | 428 | 2% |
| tuned+context | 100% | 100% | – | – | 390 | 446 | 0% |

## By category (strict target-term accuracy)

| Config | repeat_back |
|---|---|
| baseline | 100% |
| tuned | 100% |
| tuned+context | 100% |

## Misses

- **baseline / rep-fr-01@v0**: heard “Je voudrais un croissant. S'il vous plaît.” — split into 2 turns (merged by agent)
- **tuned / rep-fr-01@v0**: heard “Je voudrais un croissant. S'il vous plaît.” — split into 2 turns (merged by agent)
- **tuned+context / rep-fr-01@v0**: heard “Je voudrais un croissant. S'il vous plaît.” — split into 2 turns (merged by agent)
