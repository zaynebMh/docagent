"""Base documentaire + index vectoriel (similarité cosinus).

Embeddings : modèle distant (EMBED_MODEL) si configuré, sinon embeddings locaux par hachage de n-grammes
(TF-IDF haché, 1024 dimensions) : déterministes, hors ligne, suffisants pour une petite base.
"""
import hashlib
import math
import re
import threading
import unicodedata
from collections import Counter
from pathlib import Path

import numpy as np

from . import llm
from .config import KB_DIR
from .parsing import parse_file, sections

DIM = 1024
STOP = set("""le la les un une des de du d l et ou en à a au aux pour par sur dans avec sans ce cet cette ces
qui que quoi dont où est sont été être il elle ils elles on nous vous leur leurs son sa ses se ne pas plus
y s n c qu j m t""".split())


def norm(s: str) -> str:
    s = unicodedata.normalize("NFD", s.lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def tokens(s: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", norm(s)) if t not in STOP and len(t) > 1]


def _h(feat: str) -> int:
    return int(hashlib.md5(feat.encode()).hexdigest()[:8], 16) % DIM


class Index:
    def __init__(self):
        self.lock = threading.Lock()
        self.chunks: list[dict] = []
        self.vectors = np.zeros((0, DIM), dtype=np.float32)
        self.kind = "local"
        self.idf: dict[int, float] = {}

    # -- embeddings locaux --
    def _feats(self, text: str) -> Counter:
        toks = tokens(text)
        feats = Counter(_h("w:" + t[:7]) for t in toks)  # radical approximatif (7 lettres)
        feats.update(_h("b:" + a[:6] + "_" + b[:6]) for a, b in zip(toks, toks[1:]))
        return feats

    def _local_vec(self, text: str) -> np.ndarray:
        v = np.zeros(DIM, dtype=np.float32)
        for k, c in self._feats(text).items():
            v[k] += (1 + math.log(c)) * self.idf.get(k, 1.0)
        n = np.linalg.norm(v)
        return v / n if n else v

    def build(self) -> None:
        chunks = []
        for path in sorted(KB_DIR.glob("*")):
            if path.suffix.lower() not in (".md", ".txt", ".pdf", ".docx"):
                continue
            try:
                blocks = parse_file(path)
            except Exception:
                continue
            title = next((b["text"] for b in blocks if b["type"] == "heading"), path.stem)
            for sec in sections(blocks):
                body = " ".join(b["text"] for b in sec["blocks"]).strip()
                if not body:
                    continue
                heading = sec["heading"]["text"] if sec["heading"] else ""
                chunks.append({"id": f"{path.stem}#{len(chunks)}", "source": path.name, "title": title,
                               "section": heading, "text": body})
        with self.lock:
            self.chunks = chunks
            df = Counter()
            for c in chunks:
                df.update(set(self._feats(c["section"] + " " + c["text"]).keys()))
            n = max(len(chunks), 1)
            self.idf = {k: math.log((n + 1) / (v + 1)) + 1 for k, v in df.items()}
            remote = llm.embed([c["section"] + " " + c["text"] for c in chunks]) if chunks else None
            if remote:
                self.kind = "distant"
                self.vectors = np.array(remote, dtype=np.float32)
                self.vectors /= np.linalg.norm(self.vectors, axis=1, keepdims=True) + 1e-9
            else:
                self.kind = "local"
                self.vectors = np.array([self._local_vec(c["section"] + " " + c["text"]) for c in chunks],
                                        dtype=np.float32).reshape(-1, DIM)

    def search(self, query: str, k: int = 3) -> list[dict]:
        with self.lock:
            if not self.chunks:
                return []
            q = None
            if self.kind == "distant":
                r = llm.embed([query])
                if r:
                    q = np.array(r[0], dtype=np.float32)
                    q /= np.linalg.norm(q) + 1e-9
            if q is None:
                if self.kind == "distant":
                    return []
                q = self._local_vec(query)
            scores = self.vectors @ q
            order = np.argsort(-scores)[:k]
            return [dict(self.chunks[i], score=round(float(scores[i]), 3)) for i in order]

    def sources(self) -> list[dict]:
        out = {}
        for c in self.chunks:
            out.setdefault(c["source"], {"source": c["source"], "title": c["title"], "chunks": 0})
            out[c["source"]]["chunks"] += 1
        return list(out.values())


INDEX = Index()


def add_kb_file(name: str, data: bytes) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(name).name)
    path = KB_DIR / safe
    path.write_bytes(data)
    INDEX.build()
    return path
