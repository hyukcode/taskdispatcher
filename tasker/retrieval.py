"""Small, per-graph lexical index. No external embedding service."""
from __future__ import annotations

from collections import Counter
import logging
import math
import re


def terms(text):
    for word in re.findall(r"[a-z0-9]+|[一-鿿]+", text.casefold()):
        if word.isascii():
            yield word
        else:
            for i in range(len(word) - 1):
                yield word[i:i+2]


def documents(root, paths):
    if not root:
        return
    for name in paths:
        try:
            path = (root / name).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                continue
            with path.open("rb") as stream:
                data = stream.read(128 * 1024)
            yield name, data.decode("utf-8", errors="replace")
        except (OSError, RuntimeError, ValueError):
            logging.getLogger(__name__).warning("无法读取检索文件 %s", name)


class RetrievalIndex:
    def __init__(self, sources):
        self.chunks = []
        self.df = Counter()
        total = 0
        for source, text in sources:
            for start in range(0, len(text), 720):
                chunk = text[start:start+800]
                counts = Counter(terms(chunk))
                length = sum(counts.values())
                if length:
                    self.chunks.append((source, start, chunk, counts, length))
                    self.df.update(counts.keys())
                    total += length
                if start + 800 >= len(text):
                    break
        self.average = total / max(1, len(self.chunks))

    def search(self, query, limit=3):
        words = sorted(set(terms(query)) & self.df.keys())
        ranked = []
        for source, start, chunk, counts, length in self.chunks:
            # BM25, k1=1.2, b=0.75
            norm = 1.2 * (0.25 + 0.75 * length / self.average)
            score = sum(
                math.log((len(self.chunks)+1) / (self.df[w]+0.5)) * counts[w] * 2.2 / (counts[w]+norm)
                for w in words if w in counts
            )
            if score:
                ranked.append((score, f"[{source}@{start}] {chunk}"))
        ranked.sort(key=lambda pair: -pair[0])
        return [text for _, text in ranked[:limit]]
