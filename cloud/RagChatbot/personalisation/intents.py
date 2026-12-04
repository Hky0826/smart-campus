"""Deterministic personal-intent and local-date parsing."""

from __future__ import annotations

import re
from datetime import date, timedelta

from RagChatbot.config import rag_settings
from RagChatbot.personalisation.schemas import DateScope, PersonalIntent, PersonalRoute


_OTHER_PERSON_RE = re.compile(
    r"\b(?:student|lecturer|staff|visitor|user|person)\s*(?:id\s*)?[#:\-]?\s*[A-Za-z0-9_-]+\b|\b[A-Za-z][A-Za-z -]{1,40}'s\s+(?:timetable|schedule|classes|courses|appointments?)\b",
    re.IGNORECASE,
)

_HONORIFIC_RE = re.compile(
    r"^(?:dr\.?|prof\.?|professor|mr\.?|mrs\.?|ms\.?|miss|madam|sir|encik|puan|cik)\b",
    re.IGNORECASE,
)

_IMPLICIT_APPT_PERSON_LOC_RE = re.compile(
    r"\b(?:where\s+(?:is|can\s+i\s+find)|locate|find)\s+(?:the\s+)?(?:person|someone|host|guest|lecturer|staff|student)\s+(?:i\s+(?:have|got)\s+(?:an?\s+)?(?:appointment|meeting)\s+with|i'?m\s+meeting)\b"
    r"|\bwhere\s+is\s+my\s+(?:appointment\s+)?(?:host|guest|meeting\s+partner)\b",
    re.IGNORECASE,
)

_NAMED_PERSON_LOC_PATTERNS = (
    re.compile(
        r"^(?:can\s+you\s+tell\s+me\s+|do\s+you\s+know\s+|please\s+tell\s+me\s+)?where(?:'s|\s+is)\s+(?P<name>[a-z][a-z .'-]{1,60}?)(?:\s+(?:right\s+now|now|currently|at\s+the\s+moment|today|located|is|at))?[?!.]*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:where\s+can\s+i\s+find|can\s+you\s+(?:find|locate)|please\s+(?:find|locate)|locate|find)\s+(?P<name>[a-z][a-z .'-]{1,60}?)(?:\s+(?:right\s+now|now|currently|at\s+the\s+moment|today))?[?!.]*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:what\s+is|get|check|show\s+me)\s+(?P<name>[a-z][a-z .'-]{1,60}?)'s\s+(?:current\s+|last\s+known\s+)?location[?!.]*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:what\s+is\s+the\s+)?(?:current\s+|last\s+known\s+)?location\s+of\s+(?P<name>[a-z][a-z .'-]{1,60}?)[?!.]*$",
        re.IGNORECASE,
    ),
)

_FACILITY_OR_PLACE_WORDS = {
    "library", "toilet", "toilets", "washroom", "washrooms", "restroom", "restrooms",
    "bathroom", "bathrooms", "canteen", "cafeteria", "cafe", "food", "lift", "lifts",
    "elevator", "elevators", "stair", "stairs", "stairwell", "stairwells", "entrance",
    "exit", "reception", "cashier", "room", "rooms", "lab", "labs", "laboratory",
    "office", "offices", "block", "building", "floor", "level", "clinic", "pharmacy",
    "parking", "auditorium", "hall", "classroom", "classrooms", "lecture", "theatre",
    "theater", "gym", "hostel", "surau", "chapel", "atm", "bank", "bookstore", "shop",
    "kiosk", "gate", "lobby", "corridor", "lounge", "studio", "counter", "desk",
    "center", "centre", "department", "faculty", "school", "campus", "university",
    "qiu", "bus", "stop", "station", "nearest", "closest", "nearby", "class", "classes",
    "timetable", "schedule", "appointment", "appointments", "meeting", "meetings",
    "course", "courses", "exam", "here", "there", "it", "this", "that", "way",
}

_NON_PERSON_LEADERS = {"the", "a", "an", "my", "our", "your", "this", "that", "nearest", "closest", "nearby"}


def _clean_person_candidate(raw: str) -> str:
    cleaned = re.sub(r"[?!.,]+$", "", (raw or "").strip())
    cleaned = re.sub(
        r"\s+(?:right\s+now|now|currently|at\s+the\s+moment|today|located|please)$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    cleaned = re.sub(r"\s+is$", "", cleaned, flags=re.IGNORECASE).strip()
    return cleaned


def _matches_campus_node(candidate: str, db) -> bool:
    if db is None or not candidate:
        return False
    try:
        from RagChatbot.services.map_service import _destination_matches, get_map_snapshot
        snapshot = get_map_snapshot(db)
        return bool(_destination_matches(snapshot.nodes, candidate))
    except Exception:
        return False


def _looks_like_person_name(candidate: str, *, db=None) -> bool:
    if not candidate or len(candidate) < 2 or len(candidate) > 60:
        return False
    if any(ch.isdigit() for ch in candidate):
        return False
    tokens = [t.strip(".'-").lower() for t in candidate.split() if t.strip(".'-")]
    if not tokens or len(tokens) > 5:
        return False
    has_honorific = bool(_HONORIFIC_RE.match(candidate))
    if not has_honorific and tokens[0] in _NON_PERSON_LEADERS:
        return False
    if any(t in _FACILITY_OR_PLACE_WORDS for t in tokens):
        return False
    if _matches_campus_node(candidate, db):
        return False
    return True


def parse_person_location_query(query: str, *, db=None) -> PersonalRoute | None:
    """Detect whether a query asks for another campus user's location."""
    text = " ".join((query or "").strip().split())
    if not text:
        return None
    if _IMPLICIT_APPT_PERSON_LOC_RE.search(text):
        return PersonalRoute(
            intent=PersonalIntent.APPOINTMENT_PARTICIPANT_LOCATION,
            requires_authentication=True,
            target_person_name=None,
        )
    for pattern in _NAMED_PERSON_LOC_PATTERNS:
        m = pattern.match(text)
        if not m:
            continue
        candidate = _clean_person_candidate(m.group("name"))
        if _looks_like_person_name(candidate, db=db):
            return PersonalRoute(
                intent=PersonalIntent.APPOINTMENT_PARTICIPANT_LOCATION,
                requires_authentication=True,
                target_person_name=candidate,
            )
    return None


def _scope(text: str, today: date) -> tuple[DateScope, date | None, date | None]:
    if re.search(r"\b(today|tonight|this\s+day)\b", text):
        return DateScope.TODAY, today, None
    if re.search(r"\b(tomorrow|next\s+day)\b", text):
        return DateScope.TOMORROW, today + timedelta(days=1), None
    if re.search(r"\b(this\s+week|weekly|week)\b", text):
        return DateScope.THIS_WEEK, None, today - timedelta(days=today.weekday())
    if re.search(r"\b(next)\b", text):
        return DateScope.NEXT, None, None
    return DateScope.NONE, None, None


def parse_personal_intent(query: str, *, now=None, db=None) -> PersonalRoute:
    """Parse only self-service domain/date intent; never select an owner."""
    text = " ".join((query or "").lower().split())
    if not text:
        return PersonalRoute()
    local_now = now or rag_settings.campus_now()
    today = local_now.date()

    # Check appointment-gated person location queries first (e.g. "Where is Dr. Tan?"
    # or "Where is the person I have an appointment with?")
    person_loc = parse_person_location_query(query, db=db)
    if person_loc is not None:
        return person_loc

    if _OTHER_PERSON_RE.search(text) and re.search(r"\b(timetable|schedule|class(?:es)?|course(?:s)?|appointment(?:s)?)\b", text):
        return PersonalRoute(intent=PersonalIntent.PRIVACY_DENIED, requires_authentication=True)

    has_self_pronoun = bool(re.search(r"\b(my|me|i|mine|myself)\b", text))
    has_implicit_personal_query = bool(re.search(
        r"\b(have\s+any\s+class(?:es)?|any\s+class(?:es)?|got\s+class(?:es)?|next\s+class|upcoming\s+class|today'?s\s+class(?:es)?|today'?s\s+schedule|classes\s+today|schedule\s+today|enrolled\s+in|when\s+am\s+i\s+teaching|when\s+do\s+i\s+teach|who\s+am\s+i|who\s+i\s+am)\b",
        text,
    ))
    if not (has_self_pronoun or has_implicit_personal_query):
        return PersonalRoute()

    scope, requested_date, week_start = _scope(text, today)
    location = bool(re.search(r"\b(where|location|room|which\s+room)\b", text))
    if re.search(r"\b(profile|about\s+me|about\s+myself|my\s+details|my\s+info|my\s+information|my\s+identity|my\s+role|my\s+roles|who\s+am\s+i|who\s+i\s+am|what\s+is\s+my\s+name|what\s+is\s+my\s+id|what\s+is\s+my\s+role|tell\s+me\s+who\s+i\s+am|my\s+name)\b", text):
        intent = PersonalIntent.PROFILE
    elif re.search(r"\b(course|courses|cause|causes|enrol|enrolled|classes?\s+am\s+i\s+taking)\b", text) and not re.search(r"\b(class|timetable|schedule|lecture)\b", text):
        intent = PersonalIntent.COURSES
    elif re.search(r"\b(appointment|appointments|meeting|meetings)\b", text) and not re.search(
        r"\b(?:make|book|schedule|create|set\s+up|arrange|request|apply\s+for)\s+(?:an?\s+|a\s+new\s+)?(?:appointment|meeting)\b",
        text,
    ):
        intent = PersonalIntent.NEXT_APPOINTMENT if (scope == DateScope.NEXT or location) else PersonalIntent.APPOINTMENTS
    elif re.search(r"\b(next\s+class|next\s+lecture|upcoming\s+class|upcoming\s+lecture)\b", text):
        intent = PersonalIntent.LOCATION if location else PersonalIntent.NEXT_CLASS
        scope = DateScope.NEXT
    elif re.search(r"\b(timetable|schedule|class(?:es)?|lecture(?:s)?|teach(?:ing)?)\b", text):
        intent = PersonalIntent.LOCATION if location and scope == DateScope.NEXT else PersonalIntent.TIMETABLE
    else:
        return PersonalRoute()
    if location and intent in {PersonalIntent.APPOINTMENTS, PersonalIntent.NEXT_APPOINTMENT}:
        intent = PersonalIntent.NEXT_APPOINTMENT
    return PersonalRoute(intent=intent, date_scope=scope, requested_date=requested_date, week_start=week_start, requires_authentication=True)
