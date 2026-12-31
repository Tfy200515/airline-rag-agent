"""Embedding client and text chunking for RAG."""

import logging

from langchain_openai import OpenAIEmbeddings

from app.core.config import settings

logger = logging.getLogger(__name__)

_CHUNK_SIZE = 500
_CHUNK_OVERLAP = 80

_embeddings: OpenAIEmbeddings | None = None


def _get_embeddings() -> OpenAIEmbeddings:
    """Lazily build a shared OpenAI-compatible embedding client."""
    global _embeddings
    if _embeddings is None:
        _embeddings = OpenAIEmbeddings(
            model=settings.EMBEDDING_MODEL,
            api_key=settings.OPENAI_API_KEY,
            base_url=settings.OPENAI_BASE_URL or None,
            # Compatible gateways tokenize server-side; send raw text.
            check_embedding_ctx_length=False,
        )
    return _embeddings


def chunk_text(
    text: str, chunk_size: int = _CHUNK_SIZE, overlap: int = _CHUNK_OVERLAP
) -> list[str]:
    """Split text into overlapping character chunks.

    Empty/whitespace-only chunks are dropped.
    """
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= chunk_size:
        return [text]

    chunks: list[str] = []
    step = chunk_size - overlap
    start = 0
    while start < len(text):
        end = min(start + chunk_size, len(text))
        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        if end == len(text):
            break
        start += step
    return chunks


async def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed a list of texts into vectors."""
    if not texts:
        return []
    return await _get_embeddings().aembed_documents(texts)


async def embed_query(query: str) -> list[float]:
    """Embed a single query string."""
    return await _get_embeddings().aembed_query(query)
