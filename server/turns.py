"""Is this 'final' turn actually a learner trailing off mid-question?

Learners pause while searching for a word, and the STT's end-of-turn can fire during that
pause. But the formatted transcript usually marks the hesitation itself ("How do I say...",
"What's the German word for, um,"). When the turn ends like that, the agent holds instead
of answering.

This is a hand-written rule, so it will be tuned to whatever cases it was written against.
On the customer's real audio I'd replace it with a small classifier or a cheap LLM check,
and measure false holds (complete questions we wrongly waited on) as well as false splits.
"""
import re

_INCOMPLETE = re.compile(
    r"("
    r"\.\.\.|…"                                          # STT marked a trail-off
    r"|\b(um+|uh+|erm|hmm)\b"                            # ends on a filler
    r"|\bhow (do|would|can|should) (i|you|we) say"        # "how do I say" + nothing
    r"|\bhow to say"
    r"|\b(word|phrase|way to say|name) for"               # "the German word for"
    r"|\b(the|a|an|my|your|is|for|to|of|and|or|in)"       # ends on a function word
    r")\W*$",
    re.IGNORECASE,
)


def looks_incomplete(text: str) -> bool:
    return bool(_INCOMPLETE.search(text.strip()))
