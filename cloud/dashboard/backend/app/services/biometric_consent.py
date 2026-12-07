"""Industry-standard Biometric Data Consent policy and audit helpers.

Aligned with Malaysia Personal Data Protection Act (PDPA) 2010, GDPR Art. 9(2)(a)
explicit consent for biometric data, and ISO/IEC 24745 biometric information
protection principles.
"""
from __future__ import annotations

import datetime
import hashlib
import json
from typing import Any

from sqlalchemy.orm import Session

from app.models.models import BiometricConsentRecord, User

CONSENT_POLICY_VERSION = "2026-11-v1.0"
CONSENT_PURPOSE = "CAMPUS_ACCESS_CONTROL_AND_IDENTITY_VERIFICATION"

CONSENT_POLICY_TITLE = "Biometric Facial Recognition & Image Storage Consent"

CONSENT_POLICY_SECTIONS: list[dict[str, str]] = [
    {
        "id": "data_collected",
        "heading": "1. Biometric Data Collected",
        "body": (
            "We capture five multi-angle facial photographs (front, left, right, up, and down) "
            "using your device camera. From these aligned facial crops, our system extracts "
            "mathematical facial feature vectors (biometric templates) using on-premise neural "
            "recognition models (SFace and ArcFace)."
        ),
    },
    {
        "id": "purpose",
        "heading": "2. Purpose of Processing",
        "body": (
            "Your facial images and derived biometric templates are used solely for automated "
            "physical campus access control (smart gates, doors, and kiosks) and verifying your "
            "identity on authorized university access terminals. Your biometric data will never "
            "be sold, shared with external third parties, or used for advertising or profiling."
        ),
    },
    {
        "id": "storage_security",
        "heading": "3. Storage, Security & Retention",
        "body": (
            "Captured facial crops are stored in access-controlled private server storage (never "
            "publicly accessible URLs) and biometric templates are synchronized securely over "
            "authenticated channels to authorized campus edge terminals. Data is retained only "
            "while your university account remains active or until you withdraw consent."
        ),
    },
    {
        "id": "rights_withdrawal",
        "heading": "4. Voluntary Consent & Right to Withdraw / Erase",
        "body": (
            "Providing biometric data is voluntary. You may withdraw your consent and permanently "
            "delete all stored facial photographs and biometric templates at any time directly "
            "from this portal, or by contacting the University IT / Data Protection Office. "
            "Withdrawing consent immediately erases your stored biometric data and propagates "
            "deletion to campus terminals."
        ),
    },
]

REQUIRED_ACKNOWLEDGEMENTS: list[dict[str, str]] = [
    {
        "key": "capture_and_store_images",
        "label": (
            "I explicitly consent to the capture and private storage of my multi-angle facial "
            "photographs for Smart Campus biometric registration."
        ),
    },
    {
        "key": "extract_biometric_templates",
        "label": (
            "I explicitly consent to the extraction of mathematical facial embeddings (templates) "
            "and their secure synchronization to authorized campus access control terminals."
        ),
    },
    {
        "key": "understand_retention_and_withdrawal",
        "label": (
            "I have read and understood the Biometric Data Notice above, including how my data "
            "is protected and my right to withdraw consent and erase my Face ID data at any time."
        ),
    },
]


def _canonical_policy_payload() -> dict[str, Any]:
    return {
        "version": CONSENT_POLICY_VERSION,
        "purpose": CONSENT_PURPOSE,
        "title": CONSENT_POLICY_TITLE,
        "sections": CONSENT_POLICY_SECTIONS,
        "required_acknowledgements": REQUIRED_ACKNOWLEDGEMENTS,
    }


def get_policy_sha256() -> str:
    canonical = json.dumps(_canonical_policy_payload(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def get_consent_policy_document() -> dict[str, Any]:
    return {
        **_canonical_policy_payload(),
        "policy_sha256": get_policy_sha256(),
        "standards": [
            "Malaysia PDPA 2010 (Sensitive Personal Data)",
            "GDPR Art. 9(2)(a) Explicit Biometric Consent",
            "ISO/IEC 24745 Biometric Information Protection",
        ],
    }


def get_latest_consent(db: Session, user_id: int) -> BiometricConsentRecord | None:
    return (
        db.query(BiometricConsentRecord)
        .filter(BiometricConsentRecord.user_id == user_id)
        .order_by(BiometricConsentRecord.created_at.desc(), BiometricConsentRecord.consent_id.desc())
        .first()
    )


def has_active_consent(db: Session, user_id: int) -> bool:
    latest = get_latest_consent(db, user_id)
    return bool(
        latest
        and latest.status == "GRANTED"
        and latest.consent_version == CONSENT_POLICY_VERSION
    )


def serialize_consent_status(latest: BiometricConsentRecord | None) -> dict[str, Any]:
    if not latest:
        return {
            "has_consented": False,
            "requires_reconsent": False,
            "status": "NOT_SET",
            "consent_version": None,
            "current_policy_version": CONSENT_POLICY_VERSION,
            "policy_sha256": None,
            "consented_at": None,
            "withdrawn_at": None,
            "acknowledgements": {},
        }
    is_current = latest.status == "GRANTED" and latest.consent_version == CONSENT_POLICY_VERSION
    return {
        "has_consented": is_current,
        "requires_reconsent": latest.status == "GRANTED" and latest.consent_version != CONSENT_POLICY_VERSION,
        "status": latest.status,
        "consent_version": latest.consent_version,
        "current_policy_version": CONSENT_POLICY_VERSION,
        "policy_sha256": latest.policy_sha256,
        "consented_at": latest.created_at.isoformat() if latest.status == "GRANTED" and latest.created_at else None,
        "withdrawn_at": latest.created_at.isoformat() if latest.status == "WITHDRAWN" and latest.created_at else None,
        "acknowledgements": latest.acknowledgements or {},
    }


def record_consent_grant(
    db: Session,
    *,
    user: User,
    acknowledgements: dict[str, bool],
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> BiometricConsentRecord:
    required_keys = [item["key"] for item in REQUIRED_ACKNOWLEDGEMENTS]
    missing = [key for key in required_keys if acknowledgements.get(key) is not True]
    if missing:
        raise ValueError("All explicit biometric consent checkboxes must be accepted before proceeding.")

    record = BiometricConsentRecord(
        user_id=user.user_id,
        consent_version=CONSENT_POLICY_VERSION,
        policy_sha256=get_policy_sha256(),
        purpose=CONSENT_PURPOSE,
        status="GRANTED",
        acknowledgements={key: True for key in required_keys},
        ip_address=(ip_address or "")[:64] or None,
        user_agent=(user_agent or "")[:255] or None,
        created_at=datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
    )
    db.add(record)
    db.flush()
    return record


def record_consent_withdrawal(
    db: Session,
    *,
    user: User,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> BiometricConsentRecord:
    record = BiometricConsentRecord(
        user_id=user.user_id,
        consent_version=CONSENT_POLICY_VERSION,
        policy_sha256=get_policy_sha256(),
        purpose=CONSENT_PURPOSE,
        status="WITHDRAWN",
        acknowledgements={},
        ip_address=(ip_address or "")[:64] or None,
        user_agent=(user_agent or "")[:255] or None,
        created_at=datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
    )
    db.add(record)
    db.flush()
    return record
