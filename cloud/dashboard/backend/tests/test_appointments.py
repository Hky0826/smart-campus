"""Tests for the shared appointment service and dashboard appointments API."""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

PROJECT_ROOT = Path(__file__).resolve().parents[4]
BACKEND_DIR = PROJECT_ROOT / "cloud" / "dashboard" / "backend"
for p in (str(PROJECT_ROOT), str(BACKEND_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.core.database import Base
from app.models.models import Appointment, Building, Floorplan, Node, Notification, Role, User
from app.schemas import schemas
from app.services import appointment_service


@pytest.fixture
def db_session(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()

    # Stub out Haraka SMTP relay broker so unit tests run offline deterministically
    class _DummyBroker:
        published = []

        def publish(self, payload):
            self.published.append(payload)
            return True

    monkeypatch.setattr(appointment_service, "Broker", _DummyBroker)

    building = Building(building_name="Main Block")
    db.add(building)
    db.flush()

    fp = Floorplan(building_id=building.building_id, floor_level=2, image_path="/static/fp2.png")
    db.add(fp)
    db.flush()

    node = Node(
        floorplan_id=fp.floorplan_id,
        cord_x=10.0,
        cord_y=20.0,
        room_label="Room B204",
        node_type="ROOM",
    )
    db.add(node)
    db.flush()

    role_student = Role(role_name="STUDENT")
    role_lecturer = Role(role_name="LECTURER")
    db.add_all([role_student, role_lecturer])
    db.flush()

    u1 = User(given_name="Alice", family_name="Tan", email="alice@qiu.edu.my", is_active=True)
    u1.roles.append(role_student)
    u2 = User(given_name="Dr. Wei", family_name="Lim", email="wei.lim@qiu.edu.my", is_active=True)
    u2.roles.append(role_lecturer)
    u3 = User(given_name="Bob", family_name="Chong", email="bob@qiu.edu.my", is_active=True)
    u3.roles.append(role_lecturer)
    u_inactive = User(given_name="Inactive", family_name="User", email="inactive@qiu.edu.my", is_active=False)

    db.add_all([u1, u2, u3, u_inactive])
    db.commit()

    yield db, {"u1": u1, "u2": u2, "u3": u3, "u_inactive": u_inactive, "node": node}

    db.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_create_appointment_any_two_active_users_and_enriched_fields(db_session):
    db, data = db_session
    when = dt.datetime(2026, 11, 27, 6, 0, 0)

    # Lecturer-to-Lecturer booking is now allowed (any two active users)
    created = appointment_service.create_appointment(
        db,
        schemas.AppointmentCreate(
            guest_user_id=data["u2"].user_id,
            host_user_id=data["u3"].user_id,
            scheduled_at=when,
            duration_minutes=45,
            node_id=data["node"].node_id,
            status=schemas.AppointmentStatusEnum.CONFIRMED,
            purpose="Research sync",
        ),
    )

    assert created["guest_name"] == "Dr. Wei Lim"
    assert created["host_name"] == "Bob Chong"
    assert created["location_label"] == "Room B204"
    assert created["building_name"] == "Main Block"
    assert created["floor_level"] == 2
    assert created["status"] == "CONFIRMED"

    notifs = db.query(Notification).filter_by(appointment_id=created["appointment_id"]).all()
    assert len(notifs) == 2
    assert all(n.status == "QUEUED" for n in notifs)


def test_reject_self_booking_and_inactive_user(db_session):
    db, data = db_session
    when = dt.datetime(2026, 11, 27, 7, 0, 0)

    with pytest.raises(HTTPException) as exc:
        appointment_service.create_appointment(
            db,
            schemas.AppointmentCreate(
                guest_user_id=data["u1"].user_id,
                host_user_id=data["u1"].user_id,
                scheduled_at=when,
            ),
        )
    assert exc.value.status_code == 400
    assert "two different users" in exc.value.detail

    with pytest.raises(HTTPException) as exc2:
        appointment_service.create_appointment(
            db,
            schemas.AppointmentCreate(
                guest_user_id=data["u_inactive"].user_id,
                host_user_id=data["u2"].user_id,
                scheduled_at=when,
            ),
        )
    assert exc2.value.status_code == 400
    assert "inactive" in exc2.value.detail.lower()


def test_overlap_detection_blocks_double_booking(db_session):
    db, data = db_session
    base = dt.datetime(2026, 11, 27, 8, 0, 0)

    appointment_service.create_appointment(
        db,
        schemas.AppointmentCreate(
            guest_user_id=data["u1"].user_id,
            host_user_id=data["u2"].user_id,
            scheduled_at=base,
            duration_minutes=60,
            status=schemas.AppointmentStatusEnum.CONFIRMED,
        ),
    )

    # Overlapping host slot (starts 30 min into existing 60-min appointment)
    with pytest.raises(HTTPException) as exc:
        appointment_service.create_appointment(
            db,
            schemas.AppointmentCreate(
                guest_user_id=data["u3"].user_id,
                host_user_id=data["u2"].user_id,
                scheduled_at=base + dt.timedelta(minutes=30),
                duration_minutes=30,
            ),
        )
    assert exc.value.status_code == 400
    assert "overlapping" in exc.value.detail.lower()

    # Back-to-back slot right after end time succeeds
    ok = appointment_service.create_appointment(
        db,
        schemas.AppointmentCreate(
            guest_user_id=data["u3"].user_id,
            host_user_id=data["u2"].user_id,
            scheduled_at=base + dt.timedelta(minutes=60),
            duration_minutes=30,
        ),
    )
    assert ok["appointment_id"] > 0


def test_update_status_and_delete_appointment(db_session):
    db, data = db_session
    base = dt.datetime(2026, 11, 27, 9, 0, 0)

    created = appointment_service.create_appointment(
        db,
        schemas.AppointmentCreate(
            guest_user_id=data["u1"].user_id,
            host_user_id=data["u2"].user_id,
            scheduled_at=base,
            status=schemas.AppointmentStatusEnum.PENDING,
        ),
    )

    updated = appointment_service.update_appointment(
        db,
        created["appointment_id"],
        schemas.AppointmentUpdate(status=schemas.AppointmentStatusEnum.CONFIRMED),
    )
    assert updated["status"] == "CONFIRMED"

    notifs = db.query(Notification).filter_by(appointment_id=created["appointment_id"]).all()
    assert len(notifs) == 4  # 2 on create + 2 on confirm

    res = appointment_service.delete_appointment(db, created["appointment_id"])
    assert "deleted" in res["detail"].lower()
    assert db.query(Appointment).filter_by(appointment_id=created["appointment_id"]).first() is None
