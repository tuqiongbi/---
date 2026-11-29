"""In-process BM25 index over approved, citable passages."""
import heapq
import math
import re
from collections import Counter, defaultdict

WORDS = re.compile(r"[\u3400-\u9fff]+|[a-z0-9]+(?:\.[a-z0-9]+)*", re.I)

def terms(text):
    for word in WORDS.findall(text.lower()):
        if not ('\u3400' <= word[0] <= '\u9fff') or len(word) == 1:
            yield word
        else:
            yield from (word[n:n+2] for n in range(len(word)-1))

class ClauseIndex:
    def __init__(self, rows):
        self.rows = rows
        self.postings = defaultdict(list)
        lengths = []
        for key, row in enumerate(rows):
            body = Counter(terms(row["text"]))
            length = sum(body.values())
            body.update(terms(row["ref"]))
            body.update(terms(row["ref"]))
            for word, frequency in body.items():
                self.postings[word].append((key, frequency))
            lengths.append(length)
        average = sum(lengths) / max(1,len(rows)) or 1
        self.norm = [1.2 * (0.25 + 0.75 * length / average) for length in lengths]
        self.idf = {word: math.log1p((len(rows)-len(hits)+0.5)/(len(hits)+0.5))
                    for word,hits in self.postings.items()}

    def search(self, query, limit=7):
        scores = defaultdict(float)
        for word in set(terms(query)):
            for key,frequency in self.postings.get(word,()):
                scores[key] += self.idf[word] * frequency * 2.2 / (frequency + self.norm[key])
        top = heapq.nsmallest(limit,scores,key=lambda key: (-scores[key],key))
        return [self.rows[key] for key in top]
