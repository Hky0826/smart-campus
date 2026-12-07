"""Shared, catalog-driven navigation resolution for every chatbot entrypoint."""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import httpx
from sqlalchemy.orm import joinedload

_PUNCTUATION_PATTERN = re.compile(r"^[\s\u3000?.!,;:\u3002\uff0c\uff01\uff1f\uff1a\uff1b\u3001\u201c\u201d\u2018\u2019]+|[\s\u3000?.!,;:\u3002\uff0c\uff01\uff1f\uff1a\uff1b\u3001\u201c\u201d\u2018\u2019]+$")

_GREETING_LEADIN = re.compile(
    r"^(?:(?:hi|hello|hey|excuse\s+me|sorry|um|uh|okay|ok)[,\s]+|(?:你好|您好|打扰一下|不好意思)[，,\s]*|(?:hai|helo|maaf)[,\s]+)",
    re.IGNORECASE,
)

_CONVERSATIONAL_PREFIX = re.compile(
    r"^(?:please\s+)?"
    r"(?:(?:can|could|would)\s+you\s+(?:please\s+)?(?:tell\s+me|show\s+me|give\s+me|help\s+me\s+(?:find|get\s+to|go\s+to|reach))?\s*"
    r"|do\s+you\s+know\s+|tell\s+me\s+|show\s+me\s+|give\s+me\s+"
    r"|i(?:'m|’m|\s+am)?\s+(?:looking\s+for|trying\s+to\s+(?:find|get\s+to|go\s+to|reach))\s*"
    r"|i\s+(?:want|need|would\s+like)\s+(?:to\s+(?:go\s+to|get\s+to|find|visit|reach)|directions?\s+(?:to|for))\s*)?"
    r"(?:where(?:'s|’s|\s+is|\s+are|\s+can\s+i\s+(?:find|get))?"
    r"|which\s+(?:floor|level|building)\s+is"
    r"|what\s+(?:floor|level|building)\s+is"
    r"|take\s+me\s+to|bring\s+me\s+to|get\s+me\s+to|navigate(?:\s+me)?\s+to"
    r"|directions?\s+(?:to|for)?|how\s+(?:do\s+i|can\s+i|to|should\s+i)\s+(?:get\s+to|go\s+to|reach|walk\s+to|find)"
    r"|(?:the\s+)?way\s+to|(?:the\s+)?route\s+to|guide\s+me\s+to|lead\s+me\s+to|direct\s+me\s+to"
    r"|point\s+me\s+(?:to|toward|towards)|location\s+of|find(?:\s+me)?|go\s+to|walk\s+to|head\s+to)\s*"
    r"|^(?:请问|请)?(?:你知道|你能告诉我|告诉我|帮我找|我想找|我要去|我想去)?(?:带我|带我去|领我到|导航到|带我到)\s*"
    r"|^(?:请问|请)?(?:你知道|你能告诉我|告诉我|帮我找|我想找|我要去|我想去)?(?:怎么|如何|怎样|要怎么|怎么走)?(?:去|到|前往|找|走)\s*"
    r"|^(?:请问|请)?(?:你知道|你能告诉我|告诉我)\s*"
    r"|^(?:请问|请)\s*"
    r"|^(?:tolong\s+)?(?:boleh\s+(?:anda\s+)?(?:beritahu|tunjukkan)\s+)?(?:saya\s+(?:nak|hendak|ingin)\s+(?:pergi\s+)?ke|macam\s+mana\s+nak\s+(?:pergi(?:\s+ke)?|ke)|bagaimana\s+(?:hendak|nak|cara)\s+(?:ke|pergi(?:\s+ke)?)|tunjukkan\s+(?:jalan|arah)\s+ke|bawa\s+saya\s+ke|di\s+mana|kat\s+mana|ke\s+mana|cari)\s*",
    re.IGNORECASE,
)

_FROM_TO_PATTERN = re.compile(
    r"(?:how\s+(?:do\s+i|can\s+i|to|should\s+i)\s+(?:get|go|walk)\s+|directions?\s+|way\s+|route\s+)?(?:from|dari|从)\s+(?P<origin>.+?)\s+(?:to|ke|到|前往)\s+(?P<destination>.+)",
    re.IGNORECASE,
)

_TO_FROM_PATTERN = re.compile(
    r"(?:how\s+(?:do\s+i|can\s+i|to|should\s+i)\s+(?:get\s+to|go\s+to|reach|walk\s+to)|directions?\s+to|way\s+to|route\s+to|navigate(?:\s+me)?\s+to|take\s+me\s+to|guide\s+me\s+to|go\s+to|walk\s+to|reach)\s+(?P<destination>.+?)\s+(?:from|dari)\s+(?P<origin>.+)",
    re.IGNORECASE,
)

_LEADING_FILLERS = re.compile(r"^(?:(?:is|are|located|at|the|a|an|please|di|ke|pada)\s+|(?:请问|请)\s*)", re.IGNORECASE)
_TRAILING_NAV_SUFFIX = re.compile(
    r"(?:在哪里(?:吗|呢|呀)?|在哪儿(?:吗|呢|呀)?|在哪(?:吗|呢|呀)?|怎么走(?:呢|呀)?|在何处|的位置|怎么去(?:呢|呀)?|怎样去|如何去|在几楼)\s*$",
    re.IGNORECASE,
)
_TRAILING_FILLERS = re.compile(
    r"(?:[\s,，]+(?:is\s+located|located|is|are|at|here|there|right\s+now|now|please|for\s+me|tolong|ya|on\s+campus|in\s+campus)"
    r"|(?:\s*|(?<=[\w\u4e00-\u9fff]))(?:在哪里(?:吗|呢|呀)?|在哪儿(?:吗|呢|呀)?|在哪(?:吗|呢|呀)?|怎么走(?:呢|呀)?|在何处|的位置|怎么去(?:呢|呀)?|怎样去|如何去|在几楼|吗|呢)"
    r")\s*$",
    re.IGNORECASE,
)

_DIRECTIONS_INTENT_PATTERN = re.compile(
    r"\b(?:"
    r"directions?\s+(?:to|for|from)"
    r"|how\s+(?:do\s+i|can\s+i|to|should\s+i)\s+(?:get|go|walk|head|reach|navigate)"
    r"|navigate(?:\s+me)?\s+to"
    r"|take\s+me\s+to|bring\s+me\s+to|get\s+me\s+to|guide\s+me\s+to|lead\s+me\s+to|direct\s+me\s+to"
    r"|show\s+me\s+(?:the\s+)?(?:way|route|directions?)"
    r"|give\s+me\s+(?:the\s+)?(?:way|route|directions?)"
    r"|(?:the\s+)?(?:way|route)\s+to"
    r"|go\s+to|walk\s+to|head\s+to"
    r"|from\s+.+?\s+to\s+"
    r")\b"
    r"|(?:怎么走|怎么去|如何去|怎样去|带我去|带我到|导航到|领我到|路线)"
    r"|\b(?:macam\s+mana\s+nak\s+(?:pergi|ke)|bagaimana\s+(?:hendak|nak|cara)\s+(?:ke|pergi)|tunjukkan\s+(?:jalan|arah)|bawa\s+saya\s+ke|arah\s+ke)\b",
    re.IGNORECASE,
)

_SELF_LOCATION_PATTERN = re.compile(
    r"^(?:(?:can\s+you\s+tell\s+me|could\s+you\s+tell\s+me|tell\s+me)\s+)?"
    r"(?:where\s+am\s+i(?:\s+(?:right\s+now|now|currently|standing|located))?"
    r"|what(?:'s|’s|\s+is)\s+my\s+(?:current\s+)?location"
    r"|which\s+(?:floor|level|building|room)\s+am\s+i\s+(?:in|on|at)(?:\s+(?:right\s+now|now))?"
    r"|我现在在哪里|我在哪里|我在哪儿|我在哪"
    r"|saya\s+di\s+mana|di\s+mana\s+saya(?:\s+sekarang)?)\s*[?!.。？]*$",
    re.IGNORECASE,
)

_NATURAL_NEED_ALIASES = (
    (re.compile(r"\b(?:i(?:'m|’m|\s+am)\s+hungry|feeling\s+hungry|need\s+food|want\s+to\s+eat|somewhere\s+to\s+eat|place\s+to\s+eat|get\s+something\s+to\s+eat|grab\s+(?:a\s+)?(?:bite|coffee|lunch|breakfast|dinner))\b", re.IGNORECASE), "food"),
    (re.compile(r"\b(?:i\s+need\s+(?:a\s+|the\s+)?(?:toilet|washroom|restroom|bathroom)|need\s+to\s+use\s+the\s+(?:toilet|washroom|restroom|bathroom)|gotta\s+go\s+to\s+the\s+(?:toilet|washroom|restroom|bathroom))\b", re.IGNORECASE), "washroom"),
)
_WASHROOM_WORDS = {"bathroom", "restroom", "toilet", "washroom", "washrooms", "tandas", "washroom", "toilet"}
_WASHROOM_TYPES = {"WASHROOM", "RESTROOM"}
_FOOD_WORDS = {"food", "eat", "eating", "meal", "meals", "canteen", "cafeteria", "cafe", "coffee", "makanan", "kantin"}
_FOOD_TYPES = {"FOOD", "CAFETERIA"}
_LIFT_WORDS = {"lift", "lifts", "elevator", "elevators", "lif"}
_LIFT_TYPES = {"ELEVATOR"}
_STAIR_WORDS = {"stair", "stairs", "stairwell", "stairwells", "tangga"}
_STAIR_TYPES = {"STAIRWELL"}
_GENDER_WORDS = {"men", "mens", "male", "women", "womens", "female", "unisex", "accessible", "s", "lelaki", "perempuan", "wanita"}
_COMPOUND_ALIASES = {
    "board room": "boardroom",
    "board rooms": "boardrooms",
    "class room": "classroom",
    "class rooms": "classrooms",
    "wash room": "washroom",
    "wash rooms": "washrooms",
    "caffeteria": "cafeteria",
    "cafateria": "cafeteria",
    "cafiteria": "cafeteria",
    "洗手间": "washroom",
    "厕所": "washroom",
    "卫生间": "washroom",
    "bilik air": "washroom",
    "食堂": "cafeteria",
    "餐厅": "cafeteria",
    "咖啡厅": "cafe",
    "电梯": "lift",
    "升降梯": "elevator",
    "楼梯": "stairwell",
    "图书馆": "library",
    "perpustakaan": "library",
    "实验室": "lab",
    "makmal": "lab",
    "课室": "classroom",
    "教室": "classroom",
    "bilik kuliah": "classroom",
    "dewan": "hall",
}

from RagChatbot.config import rag_settings

MAPPING_MICROSERVICE_URL = getattr(rag_settings, "MAPPING_MICROSERVICE_URL", "http://127.0.0.1:5000")
NAVIGATION_API_KEY = getattr(rag_settings, "NAVIGATION_API_KEY", "campus_navigation_api_key_2026")


class NavigationError(Exception):
    pass


class NoRouteError(NavigationError):
    pass


class StartLocationRequired(NavigationError):
    pass


class DestinationAmbiguous(NavigationError):
    def __init__(self, candidates):
        self.candidates = candidates
        super().__init__("Destination label matches more than one node")


def _parse_vector(val) -> tuple[float, ...] | None:
    if val is None:
        return None
    if isinstance(val, (list, tuple)):
        return tuple(float(x) for x in val)
    if isinstance(val, str):
        try:
            import json
            parsed = json.loads(val)
            if isinstance(parsed, list):
                return tuple(float(x) for x in parsed)
        except Exception:
            return None
    if hasattr(val, "tolist"):
        return tuple(float(x) for x in val.tolist())
    return None


@dataclass(frozen=True)
class GraphNodeSnapshot:
    node_id: int
    floorplan_id: int
    x: float
    y: float
    label: str = ""
    node_type: str = "OTHER"
    accessible: bool = True
    allowed_roles: frozenset[str] = frozenset()
    scale_ratio: float = 1.0
    building: str | None = None
    floor: int | None = None
    embedding: tuple[float, ...] | None = None


@dataclass(frozen=True)
class MapSnapshot:
    nodes: tuple[GraphNodeSnapshot, ...]
    _embedding_index_cache: Any = field(default=None, init=False, repr=False, compare=False)

    def get_embedding_index(self):
        """Build or return cached normalized embedding matrix and associated nodes."""
        if self._embedding_index_cache is not None:
            return self._embedding_index_cache
        embedded_nodes = [node for node in self.nodes if getattr(node, "embedding", None)]
        if not embedded_nodes:
            result = (None, ())
            object.__setattr__(self, "_embedding_index_cache", result)
            return result
        try:
            import numpy as np
            matrix = np.array([node.embedding for node in embedded_nodes], dtype=np.float32)
            norms = np.linalg.norm(matrix, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            matrix = matrix / norms
            result = (matrix, tuple(embedded_nodes))
            object.__setattr__(self, "_embedding_index_cache", result)
            return result
        except Exception:
            return None, ()


_MAP_SNAPSHOT_CACHE: MapSnapshot | None = None
_MAP_SNAPSHOT_TIMESTAMP: float = 0.0
_MAP_SNAPSHOT_TTL: float = 300.0  # 5 minutes
_MAP_SNAPSHOT_LOCK = threading.Lock()
_HTTP_CLIENT = httpx.Client(timeout=10.0)


def get_map_snapshot(db, force_refresh: bool = False) -> MapSnapshot:
    """Load lightweight node snapshot with RBAC permissions and precomputed embeddings from database (cached in RAM)."""
    global _MAP_SNAPSHOT_CACHE, _MAP_SNAPSHOT_TIMESTAMP
    now = time.monotonic()
    with _MAP_SNAPSHOT_LOCK:
        if not force_refresh and _MAP_SNAPSHOT_CACHE is not None and (now - _MAP_SNAPSHOT_TIMESTAMP < _MAP_SNAPSHOT_TTL):
            return _MAP_SNAPSHOT_CACHE

    if db is None:
        return MapSnapshot(())
    from app.models.models import Floorplan, Node, NodeRBAC

    query = db.query(Node).options(joinedload(Node.floorplan).joinedload(Floorplan.building))
    if hasattr(Node, "node_embedding"):
        query = query.options(joinedload(Node.node_embedding))

    db_nodes = query.order_by(Node.node_id).all()
    if not db_nodes:
        return MapSnapshot(())

    ids = [n.node_id for n in db_nodes]
    node_roles: dict[int, set[str]] = {}
    for row in db.query(NodeRBAC).options(joinedload(NodeRBAC.role)).filter(NodeRBAC.node_id.in_(ids)).all():
        node_roles.setdefault(row.node_id, set()).add(str(getattr(row.role, "role_name", "")).upper())

    nodes = tuple(
        GraphNodeSnapshot(
            node_id=n.node_id,
            floorplan_id=n.floorplan_id,
            x=n.coord_x,
            y=n.coord_y,
            label=n.room_label or "",
            node_type=str(n.node_type or "OTHER"),
            accessible=str(n.is_accessible).upper() != "DENY",
            allowed_roles=frozenset(node_roles.get(n.node_id, set())),
            scale_ratio=float(getattr(n.floorplan, "scale_ratio", None) or 1.0),
            building=getattr(getattr(n.floorplan, "building", None), "building_name", None),
            floor=getattr(n.floorplan, "floor_level", None),
            embedding=_parse_vector(getattr(getattr(n, "node_embedding", None), "embedding", None)),
        )
        for n in db_nodes
    )
    snapshot = MapSnapshot(nodes)
    with _MAP_SNAPSHOT_LOCK:
        _MAP_SNAPSHOT_CACHE = snapshot
        _MAP_SNAPSHOT_TIMESTAMP = time.monotonic()
    return snapshot


def _normalise_label(value: str) -> str:
    value = re.sub(r"[^\w]+", " ", str(value or "").casefold(), flags=re.UNICODE)
    value = re.sub(r"\s+", " ", value).strip()
    for source, target in _COMPOUND_ALIASES.items():
        value = value.replace(source, target)
    words = [word[:-1] if len(word) > 3 and word.endswith("s") else word for word in value.split()]
    return " ".join(words)


def _compact(value: str) -> str:
    return _normalise_label(value).replace(" ", "")


def _destination_text(query: str) -> str:
    value = re.sub(r"[\s\u3000]+", " ", str(query or "").strip())
    value = _PUNCTUATION_PATTERN.sub("", value).strip()
    for pattern, alias in _NATURAL_NEED_ALIASES:
        if pattern.search(value):
            return alias
    previous = None
    while value and value != previous:
        previous = value
        value = _GREETING_LEADIN.sub("", value, count=1).strip()
        value = _CONVERSATIONAL_PREFIX.sub("", value, count=1).strip()
        value = _LEADING_FILLERS.sub("", value, count=1).strip()
        value = _TRAILING_FILLERS.sub("", value).strip()
        value = _PUNCTUATION_PATTERN.sub("", value).strip()
    return _PUNCTUATION_PATTERN.sub("", value).strip()


def classify_navigation_mode(query: str) -> str:
    """Distinguish explicit turn-by-turn direction requests from simple location inquiries.

    Returns ``"directions"`` when the user explicitly asks how to get/go/walk/navigate
    to a place (or specifies a from->to route), and ``"locate"`` when asking where a
    place is located (so the assistant states the location first and offers directions).
    """
    cleaned = str(query or "").strip()
    if not cleaned:
        return "locate"
    if _FROM_TO_PATTERN.search(cleaned) or _TO_FROM_PATTERN.search(cleaned):
        return "directions"
    if _DIRECTIONS_INTENT_PATTERN.search(cleaned):
        return "directions"
    return "locate"


def _label_variants(label: str) -> tuple[str, ...]:
    """Return full label plus slash/pipe/parenthetical alias segments for compound labels.

    Example:
        'Innovation Hub / Delta Lab' -> ('Innovation Hub / Delta Lab', 'Innovation Hub', 'Delta Lab')
        'Computer Science Lab 4 (CS Lab 4)' -> ('Computer Science Lab 4 (CS Lab 4)', 'Computer Science Lab 4', 'CS Lab 4')
    """
    raw = str(label or "").strip()
    if not raw:
        return ()
    variants: list[str] = [raw]
    # Extract parenthetical aliases and text outside parentheses
    paren_items = re.findall(r"\(([^()]{2,})\)", raw)
    without_parens = re.sub(r"\s*\([^()]*\)\s*", " ", raw).strip()
    if without_parens and without_parens not in variants:
        variants.append(without_parens)
    for item in paren_items:
        item_clean = item.strip()
        if item_clean and item_clean not in variants:
            variants.append(item_clean)
    # Split on slash / pipe / spaced dash separators
    for base in list(variants):
        if any(sep in base for sep in ("/", "|", " - ", " – ", " — ")):
            for part in re.split(r"\s*(?:/|\||[-–—](?=\s))\s*", base):
                part_clean = part.strip(" -–—/")
                if len(part_clean) >= 2 and part_clean not in variants:
                    variants.append(part_clean)
    return tuple(variants)


def _node_type(node) -> str:
    return str(getattr(node, "node_type", "") or "").strip().upper()


def _node_allowed(node, roles) -> bool:
    if str(getattr(node, "accessible", True)).upper() in {"DENY", "FALSE", "0"}:
        return False
    allowed_roles = {str(role).upper() for role in (getattr(node, "allowed_roles", ()) or ())}
    role_set = {str(role).upper() for role in (roles or ())} or {"VISITOR"}
    return not allowed_roles or bool(allowed_roles & role_set) or "SUPER_ADMIN" in role_set


def _candidate_nodes(nodes, roles):
    effective_roles = tuple(roles) if roles else ("VISITOR",)
    return [
        node for node in nodes
        if _node_type(node) not in {"CORRIDOR", "ENTRANCE"} and _node_allowed(node, effective_roles)
    ]


def _gender_from_washroom_query(value: str) -> str | None:
    text = str(value or "").casefold()
    compact = _compact(value)
    if re.search(r"\b(?:men'?s?|mens?|male)\b", text) or compact.startswith(("menwashroom", "menswashroom")):
        return "men"
    if re.search(r"\b(?:women'?s?|womens?|female)\b", text) or compact.startswith(("womenwashroom", "womenswashroom")):
        return "women"
    if re.search(r"\b(?:unisex|accessible)\b", text) or compact.startswith("unisex"):
        return "unisex"
    return None


def _category_matches(nodes, query: str, query_words: set[str]):
    if query_words & _WASHROOM_WORDS:
        washrooms = [node for node in nodes if _node_type(node) in _WASHROOM_TYPES]
        gender = _gender_from_washroom_query(query)
        if gender:
            washrooms = [node for node in washrooms if _gender_from_washroom_query(getattr(node, "label", "")) == gender]
        return sorted(washrooms, key=lambda node: (str(getattr(node, "label", "")).casefold(), getattr(node, "node_id", 0)))
    if query_words & _FOOD_WORDS:
        return sorted([node for node in nodes if _node_type(node) in _FOOD_TYPES], key=lambda node: (str(getattr(node, "label", "")).casefold(), getattr(node, "node_id", 0)))
    if query_words & _LIFT_WORDS:
        return sorted([node for node in nodes if _node_type(node) in _LIFT_TYPES], key=lambda node: (str(getattr(node, "label", "")).casefold(), getattr(node, "node_id", 0)))
    if query_words & _STAIR_WORDS:
        return sorted([node for node in nodes if _node_type(node) in _STAIR_TYPES], key=lambda node: (str(getattr(node, "label", "")).casefold(), getattr(node, "node_id", 0)))
    return None


def _is_category_only_query(query_words: set[str]) -> bool:
    category_words = _WASHROOM_WORDS | _FOOD_WORDS | _LIFT_WORDS | _STAIR_WORDS
    return bool(query_words & category_words) and query_words <= (category_words | _GENDER_WORDS | {"nearby", "nearest", "closest"})


def _score_single_variant(query_normalised: str, query_compact: str, query_words: set[str], variant: str, *, is_full: bool) -> float:
    variant_normalised = _normalise_label(variant)
    if not variant_normalised:
        return 0.0
    variant_compact = variant_normalised.replace(" ", "")
    if query_normalised == variant_normalised or query_compact == variant_compact:
        return 1.0 if is_full else 0.98
    variant_words = set(variant_normalised.split())
    if query_words and query_words <= variant_words:
        coverage = len(query_words) / max(1, len(variant_words))
        return 0.92 + 0.05 * coverage
    if len(query_compact) >= 4 and len(variant_compact) >= 4 and (query_compact in variant_compact or variant_compact in query_compact):
        extra_characters = abs(len(variant_compact) - len(query_compact))
        return max(0.80, 0.94 - min(extra_characters, 14) * 0.01)
    # Fuzzy ratio (capped below 0.80 so typos/ASR misrecognitions trigger confirmation
    # rather than silently routing to an unintended room).
    char_ratio = SequenceMatcher(None, query_compact, variant_compact).ratio()
    word_ratio = 0.0
    q_list = query_normalised.split()
    v_list = variant_normalised.split()
    if len(q_list) >= 2 and len(q_list) == len(v_list):
        word_ratio = sum(SequenceMatcher(None, a, b).ratio() for a, b in zip(q_list, v_list)) / len(q_list)
    return min(0.79, max(char_ratio, word_ratio))


def _score_destination(query: str, label: str) -> float:
    query_normalised = _normalise_label(query)
    if not query_normalised or not str(label or "").strip():
        return 0.0
    query_compact = query_normalised.replace(" ", "")
    query_words = set(query_normalised.split())
    best = 0.0
    for idx, variant in enumerate(_label_variants(label)):
        score = _score_single_variant(query_normalised, query_compact, query_words, variant, is_full=(idx == 0))
        if score > best:
            best = score
    return best


def _in_sentence_destination_matches(nodes, raw_query: str, roles=()):
    """Scan a natural-language sentence for any accessible campus place label or alias segment."""
    candidates = _candidate_nodes(nodes, roles)
    if not candidates or not raw_query:
        return []
    norm_query = _normalise_label(raw_query)
    if not norm_query:
        return []
    matched: list[tuple[int, Any]] = []
    for node in candidates:
        best_len = 0
        for variant in _label_variants(getattr(node, "label", "")):
            v_norm = _normalise_label(variant)
            if len(v_norm) < 3:
                continue
            if re.search(rf"(?<!\w){re.escape(v_norm)}(?!\w)", norm_query):
                best_len = max(best_len, len(v_norm))
        if best_len > 0:
            matched.append((best_len, node))
    if not matched:
        return []
    max_len = max(length for length, _ in matched)
    return [node for length, node in matched if length == max_len]


def _destination_matches(nodes, label: str, roles=()):
    candidates = _candidate_nodes(nodes, roles)
    query = _normalise_label(label)
    query_words = set(query.split())

    if _is_category_only_query(query_words):
        category_matches = _category_matches(candidates, label, query_words)
        if category_matches is not None:
            return category_matches

    scored = [(node, _score_destination(label, getattr(node, "label", ""))) for node in candidates]
    exact = [node for node, score in scored if score >= 0.98]
    if exact:
        best_exact = max(score for _, score in scored if score >= 0.98)
        return [node for node, score in scored if score >= best_exact - 0.005]
    strong = [(node, score) for node, score in scored if score >= 0.80]
    if strong:
        non_entrances = [item for item in strong if _node_type(item[0]) != "ENTRANCE"]
        if non_entrances:
            strong = non_entrances
        best = max(score for _, score in strong)
        return [node for node, score in strong if score >= max(0.80, best - 0.08)]

    in_sentence = _in_sentence_destination_matches(nodes, label, roles)
    if in_sentence:
        return in_sentence

    category_matches = _category_matches(candidates, label, query_words)
    if category_matches is not None:
        return category_matches
    return []


def _similar_destination_matches(nodes, label: str, roles=()):
    compact = _compact(label)
    if len(compact) < 4:
        return []
    candidates = [
        (node, _score_destination(label, getattr(node, "label", "")))
        for node in _candidate_nodes(nodes, roles)
    ]
    strong = [(node, score) for node, score in candidates if score >= 0.72]
    if not strong:
        return []
    best = max(score for _, score in strong)
    return [node for node, score in strong if score >= max(0.72, best - 0.06)]


def _semantic_destination_matches(snapshot: MapSnapshot, query: str, roles=(), threshold: float = 0.65):
    """Perform cross-lingual dense vector matching against precomputed node embeddings in RAM."""
    if not query or not snapshot.nodes:
        return []

    matrix, embedded_nodes = snapshot.get_embedding_index()
    if matrix is None or len(embedded_nodes) == 0:
        return []

    try:
        from RagChatbot.embeddings.google_embedding_service import embed_text
        import numpy as np

        query_vec = embed_text(query)
        if not query_vec:
            return []

        q_arr = np.array(query_vec, dtype=np.float32)
        q_norm = np.linalg.norm(q_arr)
        if q_norm > 0:
            q_arr = q_arr / q_norm

        scores = matrix.dot(q_arr)

        candidates = []
        for score, node in zip(scores, embedded_nodes):
            if score >= threshold and _node_allowed(node, roles) and _node_type(node) not in {"CORRIDOR", "ENTRANCE"}:
                candidates.append((float(score), node))

        if not candidates:
            return []

        candidates.sort(key=lambda x: x[0], reverse=True)
        top_score = candidates[0][0]

        if top_score >= 0.78 or (len(candidates) > 1 and (top_score - candidates[1][0]) > 0.06) or len(candidates) == 1:
            return [candidates[0][1]]

        return [node for s, node in candidates if (top_score - s) <= 0.06]
    except Exception:
        return []


def is_navigation_query(query: str, *, db=None) -> bool:
    """Cheap deterministic route gate shared by text, audio, and Live."""
    cleaned = _PUNCTUATION_PATTERN.sub("", str(query or "")).strip()
    if not cleaned:
        return False
    if _SELF_LOCATION_PATTERN.match(cleaned):
        return True
    for pattern, _ in _NATURAL_NEED_ALIASES:
        if pattern.search(cleaned):
            return True
    stripped_greeting = _GREETING_LEADIN.sub("", cleaned, count=1).strip()
    if _CONVERSATIONAL_PREFIX.search(stripped_greeting) or _TRAILING_NAV_SUFFIX.search(cleaned):
        return True
    if _FROM_TO_PATTERN.search(cleaned) or _TO_FROM_PATTERN.search(cleaned):
        return True
    if re.search(r"\b(?:where(?:'s|’s|\s+is|\s+are|\s+can\s+i\s+(?:find|get))|can\s+you\s+tell\s+me\s+where|tell\s+me\s+where|take\s+me\s+to|navigate\s+to|directions?\s+to|how\s+(?:do\s+i|can\s+i|to)\s+(?:get\s+to|go\s+to|reach)|location\s+of|find\s+the|nearby|nearest)\b", cleaned, re.IGNORECASE):
        return True
    if db is None:
        return False
    try:
        snapshot = get_map_snapshot(db)
        dest = _destination_text(cleaned)
        return bool(_destination_matches(snapshot.nodes, dest) or _in_sentence_destination_matches(snapshot.nodes, cleaned))
    except Exception:
        return False


def _is_nearest_query(value: str) -> bool:
    return bool(re.search(r"\b(?:nearest|closest|nearby)\b", value, re.IGNORECASE))


def _format_node_location_phrase(node) -> str:
    """Return a clean prepositional location phrase like 'on Level 2 in ASB'."""
    parts = []
    floor_val = getattr(node, "floor", None)
    if floor_val is not None:
        parts.append(f"on Level {floor_val}")
    bldg_val = getattr(node, "building", None)
    if bldg_val:
        parts.append(f"in {bldg_val}")
    return " ".join(parts)


def _resolve_origin_node_id(snapshot: MapSnapshot, origin_text: str | None, roles, context, db) -> int:
    start_node_id = None
    if origin_text:
        origin_matches = _destination_matches(snapshot.nodes, origin_text, roles)
        if not origin_matches:
            origin_matches = _semantic_destination_matches(snapshot, origin_text, roles)
        if origin_matches:
            start_node_id = origin_matches[0].node_id
        else:
            # Allow origin to be a building name (e.g. "from ASB") by selecting an entrance or lowest-floor node in that building.
            norm_origin = _normalise_label(origin_text)
            bldg_nodes = [
                n for n in snapshot.nodes
                if getattr(n, "building", None) and _normalise_label(n.building) == norm_origin and _node_allowed(n, roles)
            ]
            if bldg_nodes:
                entrances = [n for n in bldg_nodes if _node_type(n) == "ENTRANCE"]
                pool = entrances or bldg_nodes
                pool.sort(key=lambda n: (getattr(n, "floor", 99) if getattr(n, "floor", None) is not None else 99, n.node_id))
                start_node_id = pool[0].node_id

    if start_node_id is None:
        if getattr(context, "device_node_id", None) is not None:
            start_node_id = context.device_node_id
        elif getattr(context, "user_id", None) is not None and db is not None:
            try:
                from app.models.models import User
                user = db.query(User).filter(User.user_id == context.user_id, User.is_active.is_(True)).first()
                if user and getattr(user, "last_known_location", None):
                    start_node_id = user.last_known_location
            except Exception:
                pass

    # Default fallback: if no start location known, start from Node 1 (Reception / Main Entrance)
    if start_node_id is None:
        start_node_id = 1
    return start_node_id


def _candidate_data(node) -> dict:
    return {
        "node_id": node.node_id,
        "label": node.label,
        "floorplan_id": node.floorplan_id,
        "node_type": node.node_type,
        "floor": getattr(node, "floor", None),
        "building": getattr(node, "building", None),
    }


def _ensure_mapping_microservice() -> bool:
    """Check if the mapping microservice health endpoint responds."""
    url = MAPPING_MICROSERVICE_URL.rstrip('/')
    try:
        with httpx.Client(timeout=1.0) as client:
            resp = client.get(f"{url}/health")
            return resp.status_code < 500
    except Exception:
        return False


from contextvars import ContextVar

_ACTIVE_NAV_DB: ContextVar = ContextVar("_ACTIVE_NAV_DB", default=None)


def _call_route_microservice(*, destination_node_id: int, start_node_id: int | None, roles: list[str] | tuple[str, ...]) -> dict:
    """Calculate route + kiosk QR session natively in-process (zero HTTP hop)."""
    if start_node_id is None:
        raise StartLocationRequired("Start location required")

    primary_role = roles[0] if roles else "VISITOR"
    db = _ACTIVE_NAV_DB.get()
    close_db = False
    if db is None:
        from app.core.database import SessionLocal
        db = SessionLocal()
        close_db = True

    try:
        import os
        import secrets
        import time
        from app.services.mapping.navigation_engine import NavigationEngineError, run_navigation
        from app.services.mapping.visualisation_model import build_visualisation_model
        from app.services.mapping.route_visualizer import generate_route_visualisations
        from app.services.mapping.kiosk_session import create_kiosk_session, get_mobile_base_url

        nav = run_navigation(
            db,
            current_location=start_node_id,
            destination_node=destination_node_id,
            rbac_role=primary_role,
        )
        map_context = build_visualisation_model(db, route_result=nav, rbac_role=primary_role)
        nav["map_context"] = map_context

        base_url = get_mobile_base_url(None)
        port = os.getenv("PORT", "8000")
        visualisations = []
        try:
            temp_token = f"nav_{int(time.time() * 1000)}_{secrets.token_hex(6)}"
            for v in generate_route_visualisations(db, nav, temp_token):
                visualisations.append({
                    "floorplan_id": v["floorplanId"],
                    "floor_level": v["floorLevel"],
                    "building_name": v["buildingName"],
                    "filename": v["filename"],
                    "image_url": f"{base_url}/uploads/visualisations/{v['filename']}",
                    "local_image_url": f"http://127.0.0.1:{port}/uploads/visualisations/{v['filename']}",
                    "file_url": f"file:///{v['filePath'].replace(os.sep, '/')}",
                })
            nav["visualisations"] = visualisations
        except Exception:
            nav["visualisations"] = []

        try:
            nav["qr_session"] = create_kiosk_session(
                db,
                nav_result=nav,
                map_context=map_context,
                start_id=start_node_id,
                end_id=destination_node_id,
                role_id=primary_role,
            )
        except Exception:
            pass

        return nav
    except NavigationEngineError as exc:
        if exc.status_code == 422:
            raise StartLocationRequired(exc.message) from exc
        if exc.no_route or exc.status_code == 404:
            raise NoRouteError(exc.message) from exc
        raise NavigationError(exc.message) from exc
    except (StartLocationRequired, NoRouteError, NavigationError):
        raise
    except Exception as exc:
        raise NavigationError(f"Route calculation failed: {exc}") from exc
    finally:
        if close_db and db is not None:
            db.close()


def calculate_navigation(query: str, *, db, context, navigation_mode: str | None = None):
    """Resolve a campus location and optionally calculate a trusted, RBAC-filtered route.

    When ``navigation_mode`` is ``"locate"`` (or inferred from location-inquiry phrasings
    such as *"Where is Delta Lab?"*), returns the building/floor location and asks whether
    the user wants turn-by-turn directions instead of immediately dumping full route steps.
    When ``navigation_mode`` is ``"directions"`` (e.g. *"How do I get to Delta Lab?"* or
    after confirming a directions offer), computes full turn-by-turn directions, map
    visualisations, and companion mobile QR session.
    """
    snapshot = get_map_snapshot(db)
    roles = getattr(context, "roles", ()) or ("VISITOR",)

    # 0. Self-location inquiry ("Where am I right now?")
    if _SELF_LOCATION_PATTERN.match(str(query or "").strip()):
        current_id = _resolve_origin_node_id(snapshot, None, roles, context, db)
        current_node = next((n for n in snapshot.nodes if n.node_id == current_id), None)
        if current_node:
            loc_phrase = _format_node_location_phrase(current_node)
            loc_suffix = f", located {loc_phrase}" if loc_phrase else ""
            return {
                "intent": "NAVIGATIONAL_LOCATION",
                "navigation_mode": "self_location",
                "navigation_target": _candidate_data(current_node),
                "answer": f"You are currently at {current_node.label}{loc_suffix}.",
            }
        return {
            "intent": "NAVIGATIONAL_LOCATION",
            "navigation_mode": "self_location",
            "navigation_target": {},
            "answer": "You are currently at the campus kiosk near the main entrance.",
        }

    effective_mode = navigation_mode if navigation_mode in {"locate", "directions"} else classify_navigation_mode(query)

    from_to_match = _FROM_TO_PATTERN.search(query)
    to_from_match = _TO_FROM_PATTERN.search(query) if not from_to_match else None
    origin_text = None
    if from_to_match:
        origin_text = _destination_text(from_to_match.group("origin"))
        label = _destination_text(from_to_match.group("destination"))
    elif to_from_match:
        origin_text = _destination_text(to_from_match.group("origin"))
        label = _destination_text(to_from_match.group("destination"))
    else:
        label = _destination_text(query)

    matches = _destination_matches(snapshot.nodes, label, roles)
    if not matches and label != query:
        matches = _in_sentence_destination_matches(snapshot.nodes, query, roles)
    if not matches:
        matches = _semantic_destination_matches(snapshot, query, roles)

    start_node_id = _resolve_origin_node_id(snapshot, origin_text, roles, context, db)

    category_words = set(_normalise_label(label).split())
    is_facility = bool(category_words & (_LIFT_WORDS | _STAIR_WORDS))
    is_nearest = _is_nearest_query(query) or _is_nearest_query(label)

    route = None
    if start_node_id is not None and len(matches) > 1 and (is_nearest or is_facility):
        start_node = next((n for n in snapshot.nodes if n.node_id == start_node_id), None)
        if start_node:
            same_floor_matches = [n for n in matches if n.floorplan_id == start_node.floorplan_id]
            if same_floor_matches:
                matches = same_floor_matches

    if len(matches) > 1 and (is_nearest or (is_facility and start_node_id is not None)):
        route_candidates = []
        start_required = False
        for node in matches:
            try:
                _db_tok = _ACTIVE_NAV_DB.set(db)
                try:
                    candidate_route = _call_route_microservice(
                        destination_node_id=node.node_id,
                        start_node_id=start_node_id,
                        roles=list(roles),
                    )
                finally:
                    _ACTIVE_NAV_DB.reset(_db_tok)
                route_candidates.append((candidate_route, node))
            except StartLocationRequired:
                start_required = True
            except (NoRouteError, NavigationError):
                continue
        if route_candidates:
            route, selected = min(route_candidates, key=lambda item: item[0].get("route_summary", {}).get("total_distance_m", float("inf")))
            matches = [selected]
        elif start_required:
            category = "lift" if category_words & _LIFT_WORDS else "stairwell" if category_words & _STAIR_WORDS else "facility"
            return {
                "intent": "NAVIGATIONAL",
                "navigation_mode": effective_mode,
                "navigation_target": {"candidates": [_candidate_data(node) for node in matches]},
                "answer": f"I found several {category} locations, but I need your current campus location to determine which is nearest.",
            }

    if len(matches) != 1:
        if not matches:
            suggestions = _similar_destination_matches(snapshot.nodes, label, roles)
            if suggestions:
                suggestion_data = [_candidate_data(node) for node in suggestions]
                if len(suggestion_data) == 1:
                    candidate_label = suggestion_data[0]["label"]
                    answer = f"Did you mean {candidate_label}? Is that the place you want to go?"
                    options = [candidate_label, "Cancel"]
                else:
                    labels = ", ".join(item["label"] for item in suggestion_data)
                    answer = f"Which place did you mean: {labels}?"
                    options = [item["label"] for item in suggestion_data]
                return {
                    "intent": "NAVIGATIONAL",
                    "navigation_mode": effective_mode,
                    "confirmation_required": True,
                    "navigation_target": {"confirmation_required": True, "candidates": suggestion_data},
                    "answer": answer,
                    "options": options,
                }
        if len(matches) > 1:
            query_words = set(_normalise_label(label).split())
            seen_desc = set()
            formatted_labels = []
            for node in matches:
                floor_str = f"Level {node.floor}" if getattr(node, "floor", None) is not None else ""
                bldg_str = f"in {node.building}" if getattr(node, "building", None) else ""
                loc_extra = f" ({floor_str} {bldg_str})".strip() if (floor_str or bldg_str) else ""
                desc = f"{node.label}{loc_extra}"
                if desc not in seen_desc:
                    seen_desc.add(desc)
                    formatted_labels.append(desc)
            labels = ", ".join(formatted_labels[:6])
            options = [node.label for node in matches[:6]]
            answer = (
                f"I found these food destinations: {labels}. Which one do you mean?"
                if query_words & _FOOD_WORDS
                else f"I found these washrooms: {labels}. Which one do you mean?"
                if query_words & _WASHROOM_WORDS
                else f"I found these destinations: {labels}. Which one do you mean?"
            )
            return {
                "intent": "NAVIGATIONAL",
                "navigation_mode": effective_mode,
                "navigation_target": {"candidates": [_candidate_data(node) for node in matches]},
                "answer": answer,
                "options": options,
            }
        return {
            "intent": "NAVIGATIONAL",
            "navigation_mode": effective_mode,
            "not_found": True,
            "navigation_target": {"candidates": []},
            "answer": f"I couldn't find a mapped campus destination matching '{label}'. Please check the name or ask for a nearby facility such as a lift, stairwell, washroom, or cafeteria.",
        }

    matched = matches[0]
    loc_phrase = _format_node_location_phrase(matched)

    # Location inquiry mode: state where the place is located and offer directions
    # rather than immediately dumping turn-by-turn steps and opening the map UI.
    if effective_mode == "locate":
        dist_note = ""
        summary_meta = None
        if route is not None:
            summary_meta = route.get("route_summary") or {}
            dist_m = summary_meta.get("total_distance_m")
            if dist_m is not None:
                dist_note = f" (about {dist_m} m away)"
        if loc_phrase:
            if is_nearest:
                location_sentence = f"The nearest {matched.label} is located {loc_phrase}{dist_note}."
            else:
                location_sentence = f"{matched.label} is located {loc_phrase}{dist_note}."
        else:
            location_sentence = f"{matched.label} is on the campus map{dist_note}."
        answer = f"{location_sentence} Would you like directions to {matched.label}?"
        res = {
            "intent": "NAVIGATIONAL_LOCATION",
            "navigation_mode": "locate",
            "navigation_target": _candidate_data(matched),
            "navigation_offer": _candidate_data(matched),
            "options": ["Yes, show directions", "No, thanks"],
            "answer": answer,
        }
        if summary_meta:
            res["route_summary"] = summary_meta
        return res

    # Directions mode: compute full route, turn-by-turn steps, map visualisations & QR session.
    try:
        if route is None:
            _db_tok = _ACTIVE_NAV_DB.set(db)
            try:
                route = _call_route_microservice(
                    destination_node_id=matched.node_id,
                    start_node_id=start_node_id,
                    roles=list(roles),
                )
            finally:
                _ACTIVE_NAV_DB.reset(_db_tok)
    except StartLocationRequired:
        loc_text = f", located {loc_phrase}" if loc_phrase else ""
        return {
            "intent": "NAVIGATIONAL",
            "navigation_mode": "directions",
            "navigation_target": _candidate_data(matched),
            "answer": f"I found {matched.label}{loc_text}. Please tell me where you are currently standing or check the campus map to see step-by-step directions.",
        }
    except (NoRouteError, NavigationError):
        loc_text = f" located {loc_phrase}" if loc_phrase else " on the campus map"
        return {
            "intent": "NAVIGATIONAL",
            "navigation_mode": "directions",
            "navigation_target": _candidate_data(matched),
            "answer": f"{matched.label} is{loc_text}. You can view the destination on the campus map.",
        }

    summary = route.get("route_summary", {})
    formatted_steps = []
    for step in route.get("instructions", []):
        text = str(step.get("instruction") or "").strip()
        if text:
            if not text.endswith((".", "!", "?", ";")):
                text += "."
            formatted_steps.append(text)
    speakable = " ".join(formatted_steps)
    return {
        "intent": "NAVIGATIONAL",
        "navigation_mode": "directions",
        "navigation_target": _candidate_data(matched),
        "navigation": route,
        "route_summary": summary,
        "instructions": route.get("instructions", []),
        "visualisation": route.get("visualisation", {}),
        "qr_session": route.get("qr_session"),
        "map_context": route.get("map_context"),
        "visualisations": route.get("visualisations", []),
        "answer": speakable,
    }
