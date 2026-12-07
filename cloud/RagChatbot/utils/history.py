"""Shared conversation history normalization and prompt formatting for RagChatbot."""

from __future__ import annotations

from typing import Any, List, Optional


def normalize_chat_history(
    chat_history: Optional[List[Any]],
    *,
    max_turns: Optional[int] = None,
) -> list[dict[str, str]]:
    """Normalize heterogeneous turn dicts/objects into ``[{"user": ..., "assistant": ...}]``."""
    if not chat_history:
        return []
    turns = chat_history[-max_turns:] if max_turns is not None and max_turns > 0 else chat_history
    normalized: list[dict[str, str]] = []
    for turn in turns:
        u, a = None, None
        if isinstance(turn, dict):
            u = turn.get("user")
            a = turn.get("assistant")
            if not u and not a and "role" in turn:
                role = str(turn.get("role", "")).lower()
                content = str(turn.get("content", "")).strip()
                if role in ("user", "human"):
                    u = content
                elif role in ("assistant", "model", "bot"):
                    a = content
        else:
            u = getattr(turn, "user", None)
            a = getattr(turn, "assistant", None)
        u_str = str(u or "").strip()
        a_str = str(a or "").strip()
        if u_str or a_str:
            normalized.append({"user": u_str, "assistant": a_str})
    return normalized


def format_chat_history(
    chat_history: Optional[List[Any]],
    *,
    max_turns: int = 3,
    header: str = "--- RECENT CONVERSATION IN THIS SESSION ---",
) -> str:
    """Format recent conversation turns into a prompt-ready block."""
    normalized = normalize_chat_history(chat_history, max_turns=max_turns)
    if not normalized:
        return ""
    lines: list[str] = []
    for turn in normalized:
        if turn["user"]:
            lines.append(f"User: {turn['user']}")
        if turn["assistant"]:
            lines.append(f"Assistant: {turn['assistant']}")
    if not lines:
        return ""
    return f"{header}\n" + "\n".join(lines) + "\n\n"
