"""Shared domain service for campus appointments.

Centralizes validation, time-overlap detection, enriched serialization, and
notification dispatch so both the admin dashboard REST API and future chatbot
appointment booking tools share identical business rules.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload

from app.models.models import Appointment, Floorplan, Node, Notification, User
from app.schemas import schemas
from app.services.notification_broker import Broker, build_notification


def _to_naive_utc(value: datetime) -> datetime:
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _appointment_query(db: Session):
    return db.query(Appointment).options(
        joinedload(Appointment.guest),
        joinedload(Appointment.host),
        joinedload(Appointment.location)
        .joinedload(Node.floorplan)
        .joinedload(Floorplan.building),
    )


def serialize_appointment(appt: Appointment) -> dict[str, Any]:
    guest = getattr(appt, "guest", None)
    host = getattr(appt, "host", None)
    node = getattr(appt, "location", None)
    floorplan = getattr(node, "floorplan", None) if node else None
    building = getattr(floorplan, "building", None) if floorplan else None

    return {
        "appointment_id": appt.appointment_id,
        "guest_user_id": appt.guest_user_id,
        "host_user_id": appt.host_user_id,
        "scheduled_at": appt.scheduled_at,
        "duration_minutes": appt.duration_minutes,
        "node_id": appt.node_id,
        "status": appt.status,
        "purpose": appt.purpose,
        "host_email": appt.host_email or (host.email if host else None),
        "created_at": appt.created_at,
        "guest_name": guest.full_name if guest else None,
        "guest_email": guest.email if guest else None,
        "host_name": host.full_name if host else None,
        "location_label": node.room_label if node else None,
        "building_name": building.building_name if building else None,
        "floor_level": floorplan.floor_level if floorplan else None,
    }


def _check_overlap(
    db: Session,
    *,
    guest_user_id: int,
    host_user_id: int,
    scheduled_at: datetime,
    duration_minutes: int,
    exclude_appointment_id: Optional[int] = None,
) -> None:
    new_start = scheduled_at
    new_end = scheduled_at + timedelta(minutes=duration_minutes)

    query = db.query(Appointment).filter(
        Appointment.status != "CANCELLED",
        or_(
            Appointment.host_user_id.in_([host_user_id, guest_user_id]),
            Appointment.guest_user_id.in_([host_user_id, guest_user_id]),
        ),
    )
    if exclude_appointment_id is not None:
        query = query.filter(Appointment.appointment_id != exclude_appointment_id)

    for existing in query.all():
        ex_start = existing.scheduled_at
        ex_end = ex_start + timedelta(minutes=int(existing.duration_minutes or 30))
        if ex_start < new_end and ex_end > new_start:
            if existing.host_user_id == host_user_id or existing.guest_user_id == host_user_id:
                raise HTTPException(
                    status_code=400,
                    detail="Host already has an overlapping appointment during this time slot",
                )
            raise HTTPException(
                status_code=400,
                detail="Guest already has an overlapping appointment during this time slot",
            )


def _dispatch_notifications(
    db: Session,
    *,
    recipient_ids: list[int],
    title: str,
    body: str,
    appointment_id: int,
) -> None:
    unique_ids = list(dict.fromkeys(uid for uid in recipient_ids if uid is not None))
    if not unique_ids:
        return
    users_by_id = {
        u.user_id: u
        for u in db.query(User).filter(User.user_id.in_(unique_ids)).all()
    }
    payloads = [
        build_notification(
            recipient_user_id=uid,
            recipient_email=(users_by_id[uid].email if uid in users_by_id else None),
            title=title,
            body=body,
            appointment_id=appointment_id,
        )
        for uid in unique_ids
    ]
    rows = [
        Notification(
            recipient_user_id=p.recipient_user_id,
            event_type=p.event_type,
            title=p.title,
            body=p.body,
            appointment_id=p.appointment_id,
            message_id=p.message_id,
            status="PENDING",
            attempt_count=0,
        )
        for p in payloads
    ]
    db.add_all(rows)
    db.commit()

    broker = Broker()
    for payload, row in zip(payloads, rows):
        if broker.publish(payload.as_dict()):
            row.status = "QUEUED"
        else:
            row.status = "RETRYING"
            row.delivery_error = "Broker unavailable"
            row.attempt_count = 1
    db.commit()


def list_appointments(
    db: Session,
    *,
    status_filter: Optional[str] = None,
    q: Optional[str] = None,
) -> list[dict[str, Any]]:
    query = _appointment_query(db)
    if status_filter and status_filter.upper() != "ALL":
        query = query.filter(Appointment.status == status_filter.upper())
    rows = query.order_by(Appointment.scheduled_at.desc()).all()
    serialized = [serialize_appointment(r) for r in rows]
    term = (q or "").strip().lower()
    if term:
        serialized = [
            item
            for item in serialized
            if any(
                term in str(item.get(k) or "").lower()
                for k in (
                    "appointment_id",
                    "guest_name",
                    "guest_email",
                    "host_name",
                    "host_email",
                    "location_label",
                    "building_name",
                    "purpose",
                    "status",
                )
            )
        ]
    return serialized


def create_appointment(db: Session, appt_in: schemas.AppointmentCreate) -> dict[str, Any]:
    if appt_in.guest_user_id == appt_in.host_user_id:
        raise HTTPException(
            status_code=400,
            detail="Guest and host must be two different users",
        )

    guest = db.query(User).filter_by(user_id=appt_in.guest_user_id).first()
    if not guest:
        raise HTTPException(status_code=400, detail="Guest user not found")
    if not guest.is_active:
        raise HTTPException(status_code=400, detail="Guest user account is inactive")

    host = db.query(User).filter_by(user_id=appt_in.host_user_id).first()
    if not host:
        raise HTTPException(status_code=400, detail="Host user not found")
    if not host.is_active:
        raise HTTPException(status_code=400, detail="Host user account is inactive")

    if appt_in.node_id is not None:
        node = db.query(Node).filter_by(node_id=appt_in.node_id).first()
        if not node:
            raise HTTPException(status_code=400, detail="Location node not found")

    scheduled_at = _to_naive_utc(appt_in.scheduled_at)
    duration_minutes = int(appt_in.duration_minutes or 30)

    # Guard exact unique constraint on (host_user_id, scheduled_at) even for cancelled rows
    exact_dup = (
        db.query(Appointment)
        .filter_by(host_user_id=appt_in.host_user_id, scheduled_at=scheduled_at)
        .first()
    )
    if exact_dup:
        raise HTTPException(
            status_code=400,
            detail="Host is already booked at this exact scheduled date and time",
        )

    status_value = appt_in.status.value if hasattr(appt_in.status, "value") else str(appt_in.status)
    if status_value != "CANCELLED":
        _check_overlap(
            db,
            guest_user_id=appt_in.guest_user_id,
            host_user_id=appt_in.host_user_id,
            scheduled_at=scheduled_at,
            duration_minutes=duration_minutes,
        )

    appt = Appointment(
        guest_user_id=appt_in.guest_user_id,
        host_user_id=appt_in.host_user_id,
        scheduled_at=scheduled_at,
        duration_minutes=duration_minutes,
        node_id=appt_in.node_id,
        status=status_value,
        purpose=appt_in.purpose,
        host_email=appt_in.host_email or host.email,
    )
    db.add(appt)
    db.flush()

    body = (
        f"You have a new appointment scheduled at {appt.scheduled_at} "
        f"regarding: {appt.purpose or 'General Inquiry'}."
    )
    _dispatch_notifications(
        db,
        recipient_ids=[guest.user_id, host.user_id],
        title="New Appointment Scheduled",
        body=body,
        appointment_id=appt.appointment_id,
    )

    loaded = _appointment_query(db).filter_by(appointment_id=appt.appointment_id).first()
    return serialize_appointment(loaded or appt)


def update_appointment(
    db: Session,
    appointment_id: int,
    appt_in: schemas.AppointmentUpdate,
) -> dict[str, Any]:
    appt = _appointment_query(db).filter_by(appointment_id=appointment_id).first()
    if not appt:
        raise HTTPException(status_code=404, detail="Appointment not found")

    prev_status = str(appt.status)
    prev_scheduled_at = appt.scheduled_at

    appt_data = appt_in.model_dump(exclude_unset=True)
    if "node_id" in appt_data and appt_data["node_id"] is not None:
        node = db.query(Node).filter_by(node_id=appt_data["node_id"]).first()
        if not node:
            raise HTTPException(status_code=400, detail="Location node not found")

    if "scheduled_at" in appt_data and appt_data["scheduled_at"] is not None:
        appt_data["scheduled_at"] = _to_naive_utc(appt_data["scheduled_at"])

    if "status" in appt_data and hasattr(appt_data["status"], "value"):
        appt_data["status"] = appt_data["status"].value

    new_scheduled_at = appt_data.get("scheduled_at", appt.scheduled_at)
    new_duration = int(appt_data.get("duration_minutes", appt.duration_minutes) or 30)
    new_status = str(appt_data.get("status", appt.status))

    if new_scheduled_at != prev_scheduled_at:
        exact_dup = (
            db.query(Appointment)
            .filter(
                Appointment.appointment_id != appointment_id,
                Appointment.host_user_id == appt.host_user_id,
                Appointment.scheduled_at == new_scheduled_at,
            )
            .first()
        )
        if exact_dup:
            raise HTTPException(
                status_code=400,
                detail="Host is already booked at this exact scheduled date and time",
            )

    if new_status != "CANCELLED" and (
        new_scheduled_at != prev_scheduled_at
        or new_duration != appt.duration_minutes
        or prev_status == "CANCELLED"
    ):
        _check_overlap(
            db,
            guest_user_id=appt.guest_user_id,
            host_user_id=appt.host_user_id,
            scheduled_at=new_scheduled_at,
            duration_minutes=new_duration,
            exclude_appointment_id=appointment_id,
        )

    for field, val in appt_data.items():
        setattr(appt, field, val)

    db.commit()

    # Notify both participants on meaningful status changes or reschedules
    if new_status != prev_status and new_status in {"CONFIRMED", "CANCELLED"}:
        title = (
            "Appointment Confirmed"
            if new_status == "CONFIRMED"
            else "Appointment Cancelled"
        )
        body = (
            f"Your appointment scheduled for {appt.scheduled_at} has been "
            f"{new_status.lower()}."
        )
        _dispatch_notifications(
            db,
            recipient_ids=[appt.guest_user_id, appt.host_user_id],
            title=title,
            body=body,
            appointment_id=appt.appointment_id,
        )
    elif new_scheduled_at != prev_scheduled_at and new_status != "CANCELLED":
        _dispatch_notifications(
            db,
            recipient_ids=[appt.guest_user_id, appt.host_user_id],
            title="Appointment Rescheduled",
            body=f"Your appointment has been rescheduled to {appt.scheduled_at}.",
            appointment_id=appt.appointment_id,
        )

    loaded = _appointment_query(db).filter_by(appointment_id=appointment_id).first()
    return serialize_appointment(loaded or appt)


def delete_appointment(db: Session, appointment_id: int) -> dict[str, str]:
    appt = db.query(Appointment).filter_by(appointment_id=appointment_id).first()
    if not appt:
        raise HTTPException(status_code=404, detail="Appointment not found")
    db.delete(appt)
    db.commit()
    return {"detail": "Appointment deleted successfully"}
