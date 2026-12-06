"""Local MiniLM embeddings via the installed Ollama model runner."""
import math
import os
from contextlib import contextmanager

import httpx

from .llm_extraction import LOCAL_ENDPOINT, response_json

MODEL = "all-minilm:l6-v2"
DIMENSIONS = 384
BATCH_SIZE = 8


class EmbeddingUnavailable(Exception):
    pass


class LocalEmbedder:
    def __init__(self, client, version):
        self.client = client
        self.version = version

    def encode(self, inputs):
        try:
            result = response_json(self.client, "POST", "/api/embed", json={
                "model": MODEL, "input": inputs, "truncate": True,
            })
            vectors = result["embeddings"]
            if len(vectors) != len(inputs):
                raise ValueError("Unexpected vector count.")
            for vector in vectors:
                if len(vector) != DIMENSIONS or not all(
                    type(value) in {float, int} and math.isfinite(value) for value in vector
                ) or not any(vector):
                    raise ValueError("Invalid embedding.")
            return vectors
        except (httpx.HTTPError, ValueError, TypeError, KeyError, OverflowError) as exc:
            raise EmbeddingUnavailable from exc


@contextmanager
def local_embedder():
    if os.getenv("DOCUMIND_EMBEDDINGS_ENABLED") != "1":
        yield None
        return
    with httpx.Client(base_url=LOCAL_ENDPOINT, trust_env=False, follow_redirects=False,
                      timeout=httpx.Timeout(20, connect=2)) as client:
        try:
            models = response_json(client, "GET", "/api/tags", timeout=3)["models"]
            model = next(row for row in models if row.get("name") == MODEL and not row.get("remote_host"))
            digest = model["digest"]
            if not isinstance(digest, str) or not digest or len(digest) > 100:
                raise ValueError("Invalid model digest.")
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, StopIteration) as exc:
            raise EmbeddingUnavailable from exc
        yield LocalEmbedder(client, f"{MODEL}@{digest}")
