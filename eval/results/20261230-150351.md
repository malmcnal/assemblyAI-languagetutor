# Eval results (assemblyai-stt-3-7-realtime-agent)

| Config | Target terms (strict) | Target terms (lenient) | STT turn splits | Splits learner notices | EOT p50 ms | EOT p95 ms | WER |
|---|---|---|---|---|---|---|---|
| baseline | 93% | 93% | – | – | 427 | 1513 | 4% |
| tuned | 93% | 93% | – | – | 431 | 1506 | 4% |
| tuned+context | 100% | 100% | – | – | 402 | 1518 | 0% |

## By category (strict target-term accuracy)

| Config | code_switch |
|---|---|
| baseline | 93% |
| tuned | 93% |
| tuned+context | 100% |

## Misses

- **baseline / cs-es-01@v0**: heard “What does Mariposa mean? In English.” — split into 2 turns (merged by agent)
- **baseline / cs-de-01@v0**: heard “Is it dischmettling or dischmettling?”
- **baseline / cs-fr-01@v0**: heard “When do I use je voudrais? Instead of je veux.” — split into 2 turns (merged by agent)
- **baseline / cs-it-01@v1**: heard “Does Buongiorno work in the evening? Or should I say, buonasera?” — split into 2 turns (merged by agent)
- **tuned / cs-es-01@v0**: heard “What does mariposa mean? In English.” — split into 2 turns (merged by agent)
- **tuned / cs-de-01@v0**: heard “Is it deschmetterling or deschmetterling?”
- **tuned / cs-fr-01@v0**: heard “When do I use je voudrais? instead of je veux?” — split into 2 turns (merged by agent)
- **tuned / cs-it-01@v1**: heard “Does Buongiorno work in the evening? Or should I say, buonasera?” — split into 2 turns (merged by agent)
- **tuned+context / cs-es-01@v0**: heard “What does mariposa mean? In English.” — split into 2 turns (merged by agent)
- **tuned+context / cs-fr-01@v0**: heard “When do I use je voudrais? Instead of je veux.” — split into 2 turns (merged by agent)
- **tuned+context / cs-it-01@v1**: heard “Does buongiorno work in the evening? Or should I say... buonasera?” — split into 3 turns (merged by agent)
