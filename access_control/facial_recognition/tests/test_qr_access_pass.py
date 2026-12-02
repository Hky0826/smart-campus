"""Unit tests for signed offline-verifiable SCQR1 temporary QR Access Passes."""

from __future__ import annotations

from access_control.facial_recognition.src.qr_pass import (
    derive_qr_pass_signing_key,
    issue_qr_access_pass,
    verify_qr_access_pass,
)


def test_qr_access_pass_valid_tampered_expired_and_node_restricted() -> None:
    key = derive_qr_pass_signing_key("super-secret-master-key-for-unit-tests-2026")
    now = 1_800_000_000

    token, pass_id = issue_qr_access_pass(
        signing_key=key,
        user_id=77,
        display_name="Guest Speaker",
        valid_from_epoch=now - 60,
        valid_until_epoch=now + 3600,
        allowed_node_ids=[5, 12],
    )

    # 1. Valid pass at allowed node
    ok = verify_qr_access_pass(token, key, current_node_id=5, now_epoch=now)
    assert ok.valid is True
    assert ok.user_id == 77
    assert ok.display_name == "Guest Speaker"
    assert ok.pass_id == pass_id

    # 2. Denied at unauthorized node
    wrong_node = verify_qr_access_pass(token, key, current_node_id=99, now_epoch=now)
    assert wrong_node.valid is False
    assert wrong_node.reason == "node_not_authorized"

    # 3. Denied before valid_from
    too_early = verify_qr_access_pass(token, key, current_node_id=5, now_epoch=now - 120)
    assert too_early.valid is False
    assert too_early.reason == "pass_not_yet_valid"

    # 4. Denied after expiry
    expired = verify_qr_access_pass(token, key, current_node_id=5, now_epoch=now + 3601)
    assert expired.valid is False
    assert expired.reason == "pass_expired"

    # 5. Tampered signature rejected
    tampered = token[:-3] + "XXX"
    bad_sig = verify_qr_access_pass(tampered, key, current_node_id=5, now_epoch=now)
    assert bad_sig.valid is False
    assert bad_sig.reason == "invalid_signature"
