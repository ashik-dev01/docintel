"""Embedding providers for semantic search.

* `openai` - OpenAI `text-embedding-3-small` (true semantic search; needs an API key).
* `hash`   - local, dependency-free fallback: feature-hashed word + character-trigram
             vectors with a small accounts-payable synonym map ("vendor" ~ "supplier",
             "VAT" ~ "tax"). Works offline and in CI; tolerant to OCR typos because of
             the character n-grams. Same dimensionality, so providers are swappable.
"""

from __future__ import annotations

import hashlib
import math
import re
from functools import lru_cache

import httpx
import numpy as np

from ..config import get_settings

SYNONYMS = {
    "vendor": "supplier", "seller": "supplier", "merchant": "supplier",
    "buyer": "customer", "client": "customer", "purchaser": "customer",
    "vat": "tax", "gst": "tax", "levy": "tax",
    "bill": "invoice", "receipt": "invoice",
    "amount": "total", "sum": "total", "payable": "total",
    "fee": "charge", "cost": "price", "freight": "shipping", "delivery": "shipping",
    "hardware": "equipment", "computer": "equipment", "laptop": "equipment",
    "consulting": "services", "consultancy": "services", "service": "services",
}  # fmt: skip
TOKEN = re.compile(r"[a-z0-9]+")


class HashEmbedder:
    name = "hash"

    def __init__(self, dim: int):
        self.dim = dim

    def _bucket(self, feature: str) -> tuple[int, float]:
        h = hashlib.blake2b(feature.encode(), digest_size=8).digest()
        n = int.from_bytes(h, "little")
        return n % self.dim, 1.0 if (n >> 63) & 1 else -1.0

    def embed_one(self, text: str) -> list[float]:
        vec = np.zeros(self.dim, dtype=np.float32)
        counts: dict[str, int] = {}
        for tok in TOKEN.findall(text.lower()):
            tok = SYNONYMS.get(tok, tok)
            counts["w:" + tok] = counts.get("w:" + tok, 0) + 1
            padded = f"#{tok}#"
            for i in range(len(padded) - 2):
                g = "c:" + padded[i : i + 3]
                counts[g] = counts.get(g, 0) + 1
        for feat, tf in counts.items():
            idx, sign = self._bucket(feat)
            weight = (1.0 + math.log(tf)) * (2.0 if feat.startswith("w:") else 0.5)
            vec[idx] += sign * weight
        norm = float(np.linalg.norm(vec))
        return (vec / norm).tolist() if norm else vec.tolist()

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_one(t) for t in texts]


class OpenAIEmbedder:
    name = "openai"

    def __init__(self, dim: int, model: str, api_key: str | None):
        self.dim, self.model, self.api_key = dim, model, api_key

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        with httpx.Client(timeout=60) as client:
            for i in range(0, len(texts), 96):
                batch = [t[:8000] for t in texts[i : i + 96]]
                r = client.post(
                    "https://api.openai.com/v1/embeddings",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json={"model": self.model, "input": batch, "dimensions": self.dim},
                )
                r.raise_for_status()
                out.extend(d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"]))
        return out


@lru_cache
def get_embedder():
    s = get_settings()
    if s.embedding_provider == "openai" and s.embedding_api_key:
        return OpenAIEmbedder(s.embedding_dim, s.embedding_model, s.embedding_api_key)
    return HashEmbedder(s.embedding_dim)
