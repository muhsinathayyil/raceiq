"""Retrieval over the FIA 2024 Formula 1 Sporting Regulations (the "R" in RAG).

1. Load:   download the official PDF from fia.com (not stored in the repo).
2. Chunk:  split the text at article numbers (e.g. "30.5") so each chunk is
           one rule, labelled with its article and section title.
3. Index:  BM25 keyword scoring by default (no API needed). If an Azure
           OpenAI embeddings deployment is configured, chunks are also
           embedded and search uses cosine similarity (vector search),
           blended with BM25 (hybrid search).
4. Search: return the top chunks with their article numbers, so the agent can
           cite the exact rule it relied on.
"""

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
import requests

from raceiq.config import REGS_DIR, REGS_PDF, REGS_URL

CHUNKS_JSON = REGS_DIR / "chunks.json"
EMBEDDINGS_NPY = REGS_DIR / "embeddings.npy"

_HEADER = re.compile(r"^(2024 Formula 1 Sporting Regulations|.*F.d.ration Internationale|\s*Issue \d)", re.I)
_SECTION = re.compile(r"^(\d{1,2})\)\s+([A-Z][A-Z ,/&'\-\(\)]+)$")
_ARTICLE = re.compile(r"^(\d{1,2}\.\d{1,2})\s+(.*)")

STOPWORDS = set("""a an the of to in on for and or is are be by with as at any from that this which
it its into than then will may must shall not no each such other all who whose when where""".split())


@dataclass
class Chunk:
    article: str
    section: str
    text: str


def download_pdf() -> None:
    REGS_DIR.mkdir(parents=True, exist_ok=True)
    if REGS_PDF.exists():
        return
    resp = requests.get(REGS_URL, timeout=120)
    resp.raise_for_status()
    REGS_PDF.write_bytes(resp.content)


def _clean(text: str) -> str:
    text = text.replace("�", "'").replace("�", "'")
    return re.sub(r"\s+", " ", text).strip()


MAX_CHUNK_CHARS = 1000
_SUBCLAUSE = re.compile(r"(?:(?<=\s)|^)([a-z])\)\s")


def _split_long(article: str, section: str, text: str) -> list[Chunk]:
    """Long articles are split at their lettered sub-clauses, e.g. 30.5 m).

    Smaller chunks give sharper search results and shorter, exact citations.
    """
    if len(text) <= MAX_CHUNK_CHARS:
        return [Chunk(article, section, text)]
    starts = [m.start() for m in _SUBCLAUSE.finditer(text)]
    if not starts:
        starts = [0]
    if starts[0] != 0:
        starts = [0] + starts
    pieces = [text[a:b].strip() for a, b in zip(starts, starts[1:] + [len(text)])]
    out = []
    for piece in pieces:
        m = re.match(r"([a-z])\)\s", piece)
        label = f"{article} {m.group(1)})" if m else article
        # very long pieces (e.g. tables) are cut into windows
        for i in range(0, len(piece), MAX_CHUNK_CHARS):
            part = piece[i:i + MAX_CHUNK_CHARS]
            if len(part) > 40:
                out.append(Chunk(label, section, part))
    return out


def chunk_pdf() -> list[Chunk]:
    """Split the regulations into one chunk per article (e.g. 30.5)."""
    from pypdf import PdfReader

    download_pdf()
    reader = PdfReader(str(REGS_PDF))
    lines = []
    for page in reader.pages:
        for line in (page.extract_text() or "").splitlines():
            if line.strip() and not _HEADER.match(line.strip()):
                lines.append(line.rstrip())

    chunks, section, article, buf = [], "", None, []

    def flush():
        if article and buf:
            text = _clean(" ".join(buf))
            if len(text) > 40:
                chunks.extend(_split_long(article, section, text))

    for line in lines:
        s = line.strip()
        sec = _SECTION.match(s)
        art = _ARTICLE.match(s)
        if sec:
            flush()
            section, article, buf = sec.group(2).title(), None, []
        elif art and section:
            flush()
            article, buf = art.group(1), [art.group(2)]
        elif article:
            buf.append(s)
    flush()
    return chunks


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in STOPWORDS and len(t) > 1]


class RulesIndex:
    """BM25 keyword index, with optional embeddings for hybrid search."""

    def __init__(self, chunks: list[Chunk], embeddings: np.ndarray | None = None):
        self.chunks = chunks
        self.docs = [_tokens(f"{c.section} {c.text}") for c in chunks]
        self.df = Counter(t for d in self.docs for t in set(d))
        self.avgdl = sum(len(d) for d in self.docs) / max(len(self.docs), 1)
        self.tf = [Counter(d) for d in self.docs]
        self.embeddings = embeddings

    def bm25(self, query: str, k1: float = 1.5, b: float = 0.75) -> np.ndarray:
        n = len(self.docs)
        scores = np.zeros(n)
        for term in _tokens(query):
            if term not in self.df:
                continue
            idf = math.log(1 + (n - self.df[term] + 0.5) / (self.df[term] + 0.5))
            for i, tf in enumerate(self.tf):
                f = tf.get(term, 0)
                if f:
                    scores[i] += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * len(self.docs[i]) / self.avgdl))
        return scores

    def search(self, query: str, k: int = 3, query_embedding: np.ndarray | None = None) -> list[dict]:
        scores = self.bm25(query)
        mode = "bm25"
        if self.embeddings is not None and query_embedding is not None:
            cos = self.embeddings @ query_embedding / (
                np.linalg.norm(self.embeddings, axis=1) * np.linalg.norm(query_embedding) + 1e-9)
            bm = scores / scores.max() if scores.max() > 0 else scores
            scores = 0.6 * cos + 0.4 * bm  # hybrid: meaning + exact words
            mode = "hybrid"
        top = np.argsort(scores)[::-1][:k]
        return [
            {"article": self.chunks[i].article, "section": self.chunks[i].section,
             "text": self.chunks[i].text[:900], "score": round(float(scores[i]), 3), "mode": mode}
            for i in top if scores[i] > 0
        ]


@lru_cache(maxsize=1)
def get_index() -> RulesIndex:
    if CHUNKS_JSON.exists():
        chunks = [Chunk(**c) for c in json.loads(CHUNKS_JSON.read_text(encoding="utf-8"))]
    else:
        chunks = chunk_pdf()
        CHUNKS_JSON.write_text(json.dumps([c.__dict__ for c in chunks]), encoding="utf-8")
    embeddings = np.load(EMBEDDINGS_NPY) if EMBEDDINGS_NPY.exists() else None
    if embeddings is not None and len(embeddings) != len(chunks):
        embeddings = None
    return RulesIndex(chunks, embeddings)


def build_embeddings() -> bool:
    """Embed every chunk with Azure OpenAI (only if an embeddings deployment is set)."""
    from raceiq.llm import embed, embeddings_available

    if not embeddings_available():
        return False
    index = get_index()
    vectors = []
    texts = [f"Article {c.article} ({c.section}): {c.text}" for c in index.chunks]
    for i in range(0, len(texts), 64):
        vectors.extend(embed(texts[i:i + 64]))
    np.save(EMBEDDINGS_NPY, np.array(vectors, dtype=np.float32))
    get_index.cache_clear()
    return True


def search_rules(query: str, k: int = 3) -> list[dict]:
    index = get_index()
    q_emb = None
    if index.embeddings is not None:
        try:
            from raceiq.llm import embed
            q_emb = np.array(embed([query])[0], dtype=np.float32)
        except Exception:
            q_emb = None  # fall back to keyword search
    return index.search(query, k=k, query_embedding=q_emb)
