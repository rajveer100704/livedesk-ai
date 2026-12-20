"""Word error rate with a Whisper-style normaliser (lower case, no punctuation).

WER = (substitutions + deletions + insertions) / reference words, by Levenshtein
alignment over words. Numbers are not spelled out, so "2" vs "two" counts as an error;
the LibriSpeech references used here spell numbers in words.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_PUNCT = re.compile(r"[^\w\s']")
_SPACE = re.compile(r"\s+")


def normalize(text: str) -> list[str]:
    text = _PUNCT.sub(" ", text.lower()).replace("'", "")
    return [w for w in _SPACE.split(text) if w]


@dataclass(frozen=True, slots=True)
class WerResult:
    errors: int
    words: int

    @property
    def wer(self) -> float:
        return self.errors / self.words if self.words else 0.0


def word_errors(reference: str, hypothesis: str) -> WerResult:
    ref, hyp = normalize(reference), normalize(hypothesis)
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return WerResult(prev[-1], len(ref))


def corpus_wer(pairs: list[tuple[str, str]]) -> WerResult:
    results = [word_errors(r, h) for r, h in pairs]
    return WerResult(sum(x.errors for x in results), sum(x.words for x in results))
