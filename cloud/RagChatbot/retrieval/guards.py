"""Shared RBAC retrieval guard helpers for text and audio chat pipelines."""

from __future__ import annotations

from typing import List

from sqlalchemy.orm import Session

from RagChatbot.retrieval.retriever import retrieve_chunks
from RagChatbot.security.rbac import PROTECTED_ACCESS_LEVELS


def has_relevant_protected_chunks(query_embedding: List[float], db: Session) -> bool:
    """Return True when protected chunks match an anonymous visitor query."""
    protected_chunks = retrieve_chunks(
        query_embedding=query_embedding,
        allowed_access_levels=PROTECTED_ACCESS_LEVELS,
        db=db,
        top_k_retrieval=3,
        top_k_context=1,
    )
    return bool(protected_chunks)
