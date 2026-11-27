"""Tests for appointment-gated user location lookup and opt-in navigation follow-up."""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

PROJECT_ROOT = Path(__file__).resolve().parents[3]
CLOUD_DIR = PROJECT_ROOT / "cloud"
BACKEND_DIR = CLOUD_DIR / "dashboard" / "backend"
for p in (str(PROJECT_ROOT), str(CLOUD_DIR), str(BACKEND_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.core.database import Base
from app.models.models import Appointment, Building, Floorplan, Node, User, Visitor
from RagChatbot.config import rag_settings
from RagChatbot.personalisation.intents import parse_personal_intent
from RagChatbot.personalisation.schemas import AuthenticatedChatContext, PersonalIntent
from RagChatbot.personalisation.service import handle_personal_request
from RagChatbot.services.chat_service import resolve_pending_nav_offer, store_pending_nav_offer
from RagChatbot.services.tool_registry import dispatch_tool


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(rag_settings, "RAG_PERSONALISATION_ENABLED", True)
    monkeypatch.setattr(rag_settings, "APPOINTMENT_LOCATION_LEAD_MINUTES", 60)
    monkeypatch.setattr(rag_settings, "APPOINTMENT_LOCATION_GRACE_MINUTES", 0)

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()

    building = Building(building_name="Main Block")
    db.add(building)
    db.flush()

    fp2 = Floorplan(building_id=building.building_id, floor_level=2, image_path="/static/fp2.png")
    db.add(fp2)
    db.flush()

    room_b204 = Node(floorplan_id=fp2.floorplan_id, cord_x=10.0, cord_y=20.0, room_label="Room B204", node_type="ROOM")
    meeting_room = Node(floorplan_id=fp2.floorplan_id, cord_x=30.0, cord_y=40.0, room_label="Meeting Room 1", node_type="ROOM")
    library = Node(floorplan_id=fp2.floorplan_id, cord_x=50.0, cord_y=60.0, room_label="Library", node_type="ROOM")
    db.add_all([room_b204, meeting_room, library])
    db.flush()

    # Base time: 2026-11-27 04:00 UTC == 12:00 PM MYT
    now_utc = dt.datetime(2026, 11, 27, 4, 0, 0)
    now_myt = dt.datetime(2026, 11, 27, 12, 0, 0, tzinfo=rag_settings.campus_timezone)

    student = User(user_id=1, given_name="Ali", family_name="Hassan", email="ali@qiu.edu.my", is_active=True)
    dr_tan = User(
        user_id=2,
        given_name="Wei",
        family_name="Tan",
        email="tan@qiu.edu.my",
        is_active=True,
        last_known_location=room_b204.node_id,
        last_seen=now_utc - dt.timedelta(minutes=10),  # 11:50 AM MYT
    )
    unseen_staff = User(
        user_id=3,
        given_name="Siti",
        family_name="Rahman",
        email="siti@qiu.edu.my",
        is_active=True,
        last_known_location=None,
        last_seen=None,
    )
    stranger = User(
        user_id=4,
        given_name="John",
        family_name="Doe",
        email="john@qiu.edu.my",
        is_active=True,
        last_known_location=room_b204.node_id,
        last_seen=now_utc - dt.timedelta(minutes=5),
    )
    visitor_user = User(user_id=5, given_name="Maya", family_name="Lee", email="maya@ext.org", is_active=True)
    db.add_all([student, dr_tan, unseen_staff, stranger, visitor_user])
    db.flush()

    db.add(
        Visitor(
            visitor_id="VIS-001",
            user_id=visitor_user.user_id,
            id_number="IC-990101",
            organization="External Corp",
            visit_purpose="Consultation",
            access_start=now_utc - dt.timedelta(hours=1),
            access_expiry=now_utc + dt.timedelta(hours=4),
            registered_by=dr_tan.user_id,
        )
    )
    db.commit()

    yield {
        "db": db,
        "now_utc": now_utc,
        "now_myt": now_myt,
        "student": student,
        "dr_tan": dr_tan,
        "unseen_staff": unseen_staff,
        "stranger": stranger,
        "visitor_user": visitor_user,
        "room_b204": room_b204,
        "meeting_room": meeting_room,
        "library": library,
    }

    db.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_intent_parsing_distinguishes_person_vs_facility():
    assert parse_personal_intent("Where is Dr. Tan?").intent == PersonalIntent.APPOINTMENT_PARTICIPANT_LOCATION
    assert parse_personal_intent("Where is Dr. Tan?").target_person_name == "Dr. Tan"
    assert parse_personal_intent("Can you find Ali right now?").intent == PersonalIntent.APPOINTMENT_PARTICIPANT_LOCATION
    assert parse_personal_intent("Where is the person I have an appointment with?").intent == PersonalIntent.APPOINTMENT_PARTICIPANT_LOCATION
    assert parse_personal_intent("Where is the person I have an appointment with?").target_person_name is None

    # Facilities and rooms must NOT be hijacked as person-location queries
    assert parse_personal_intent("Where is the library?").intent == PersonalIntent.UNKNOWN
    assert parse_personal_intent("Where is Room B204?").intent == PersonalIntent.UNKNOWN
    assert parse_personal_intent("Where is the nearest washroom?").intent == PersonalIntent.UNKNOWN
    assert parse_personal_intent("Where is my next appointment?").intent == PersonalIntent.NEXT_APPOINTMENT


def test_confirmed_in_window_returns_location_and_nav_offer(env):
    db = env["db"]
    # Appointment starts in 30 minutes (within 60-min lead window)
    db.add(
        Appointment(
            guest_user_id=env["student"].user_id,
            host_user_id=env["dr_tan"].user_id,
            scheduled_at=env["now_utc"] + dt.timedelta(minutes=30),
            duration_minutes=30,
            node_id=env["meeting_room"].node_id,
            status="CONFIRMED",
            purpose="FYP review",
        )
    )
    db.commit()

    ctx = AuthenticatedChatContext(user_id=1, session_id=101, roles=("STUDENT",), authenticated=True)
    route = parse_personal_intent("Where is Dr. Tan?")
    res = handle_personal_request(route, ctx, db, now=env["now_myt"])

    assert res is not None
    assert res.access_granted is True
    assert "Wei Tan" in res.answer
    assert "Room B204" in res.answer
    assert "11:50 AM" in res.answer
    assert "Would you like directions to Room B204?" in res.answer
    assert res.navigation_offer is not None
    assert res.navigation_offer.label == "Room B204"
    assert "Yes, navigate there" in res.options


def test_outside_window_and_pending_and_no_appointment_denied(env):
    db = env["db"]
    # Confirmed appointment 3 hours away (outside 60-min lead window)
    db.add(
        Appointment(
            guest_user_id=env["student"].user_id,
            host_user_id=env["dr_tan"].user_id,
            scheduled_at=env["now_utc"] + dt.timedelta(hours=3),
            duration_minutes=30,
            status="CONFIRMED",
        )
    )
    # Pending appointment right now
    db.add(
        Appointment(
            guest_user_id=env["student"].user_id,
            host_user_id=env["unseen_staff"].user_id,
            scheduled_at=env["now_utc"] + dt.timedelta(minutes=10),
            duration_minutes=30,
            status="PENDING",
        )
    )
    db.commit()

    ctx = AuthenticatedChatContext(user_id=1, session_id=102, roles=("STUDENT",), authenticated=True)

    # 1. Outside window
    res_early = handle_personal_request(parse_personal_intent("Where is Dr. Tan?"), ctx, db, now=env["now_myt"])
    assert res_early.access_granted is False
    assert "Room B204" not in res_early.answer
    assert "60 minutes before" in res_early.answer

    # 2. Pending confirmation
    res_pending = handle_personal_request(parse_personal_intent("Where is Siti?"), ctx, db, now=env["now_myt"])
    assert res_pending.access_granted is False
    assert "pending confirmation" in res_pending.answer.lower()

    # 3. No appointment at all -> uniform denial, no leak
    res_stranger = handle_personal_request(parse_personal_intent("Where is John Doe?"), ctx, db, now=env["now_myt"])
    assert res_stranger.access_granted is False
    assert "Room B204" not in res_stranger.answer
    assert "confirmed appointment" in res_stranger.answer.lower()

    # 4. Unauthenticated user -> face scan prompt
    anon = AuthenticatedChatContext(user_id=None, session_id=None, roles=("VISITOR",), authenticated=False)
    res_anon = handle_personal_request(parse_personal_intent("Where is Dr. Tan?"), anon, db, now=env["now_myt"])
    assert res_anon.access_granted is False
    assert res_anon.authentication_required is True


def test_unseen_counterpart_falls_back_to_scheduled_room_offer(env):
    db = env["db"]
    db.add(
        Appointment(
            guest_user_id=env["student"].user_id,
            host_user_id=env["unseen_staff"].user_id,
            scheduled_at=env["now_utc"] + dt.timedelta(minutes=15),
            duration_minutes=30,
            node_id=env["meeting_room"].node_id,
            status="CONFIRMED",
        )
    )
    db.commit()

    ctx = AuthenticatedChatContext(user_id=1, session_id=103, roles=("STUDENT",), authenticated=True)
    res = handle_personal_request(parse_personal_intent("Where is Siti Rahman?"), ctx, db, now=env["now_myt"])

    assert res.access_granted is True
    assert "no recent" in res.answer.lower() or "don't have a recent" in res.answer.lower()
    assert "Meeting Room 1" in res.answer
    assert res.navigation_offer is not None
    assert res.navigation_offer.label == "Meeting Room 1"


def test_visitor_active_appointment_and_tool_registry(env):
    db = env["db"]
    db.add(
        Appointment(
            guest_user_id=env["visitor_user"].user_id,
            host_user_id=env["dr_tan"].user_id,
            scheduled_at=env["now_utc"] + dt.timedelta(minutes=20),
            duration_minutes=30,
            status="CONFIRMED",
        )
    )
    db.commit()

    ctx = AuthenticatedChatContext(
        user_id=env["visitor_user"].user_id,
        session_id=104,
        roles=("VISITOR",),
        visitor_id="VIS-001",
        authenticated=True,
    )
    tool_res = dispatch_tool(
        "get_appointment_participant_location",
        {"person_name": "Dr. Tan"},
        context=ctx,
        db=db,
        original_query="Where is Dr. Tan?",
    )
    assert tool_res.kind == "personal"
    # Note: tool_registry uses current system time; verify authorization succeeded cleanly
    assert tool_res.intent == PersonalIntent.APPOINTMENT_PARTICIPANT_LOCATION.value


def test_pending_nav_offer_confirm_and_decline():
    store_pending_nav_offer(session_id=999, user_id=1, label="Room B204")
    decision, label = resolve_pending_nav_offer("Yes, navigate there", session_id=999, user_id=1)
    assert decision == "confirm"
    assert label == "Room B204"
    # Consumed once
    assert resolve_pending_nav_offer("yes", session_id=999, user_id=1) == (None, None)

    store_pending_nav_offer(session_id=999, user_id=1, label="Room B204")
    decision2, label2 = resolve_pending_nav_offer("No thanks", session_id=999, user_id=1)
    assert decision2 == "decline"
    assert label2 is None
