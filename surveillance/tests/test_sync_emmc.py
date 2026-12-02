"""Tests ensuring surveillance downstream sync avoids idle SQLite/eMMC writes."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from surveillance.sync import DownstreamSyncWorker


def _mock_response(payload: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = payload
    return resp


def test_idle_surveillance_sync_skips_sqlite_write() -> None:
    repo = MagicMock()
    repo.get_last_sync_timestamp.return_value = "2026-12-02T00:00:00Z"

    worker = DownstreamSyncWorker(
        repository=repo,
        cloud_url="https://campus.internal",
        device_id="surv-01",
        device_secret="secret-key",
    )

    with patch("surveillance.sync._signed_request") as mock_req:
        mock_req.return_value = _mock_response(
            {
                "users": [],
                "deleted_user_ids": [],
                "timestamp": "2026-12-02T00:00:30Z",
            }
        )
        worker.perform_sync()

        # No changes -> SQLite must NOT be written
        repo.apply_delta.assert_not_called()
        repo.delete_users_locally.assert_not_called()
        repo.update_last_sync_timestamp.assert_not_called()

        # Second idle poll advances in-memory cursor without hitting SQLite again
        mock_req.return_value = _mock_response(
            {
                "users": [],
                "deleted_user_ids": [],
                "timestamp": "2026-12-02T00:01:00Z",
            }
        )
        worker.perform_sync()

        assert mock_req.call_args.kwargs["params"]["last_synced_at"] == "2026-12-02T00:00:30Z"
        repo.update_last_sync_timestamp.assert_not_called()
        assert repo.get_last_sync_timestamp.call_count == 1


def test_surveillance_sync_persists_baseline_and_real_deltas() -> None:
    repo = MagicMock()
    repo.get_last_sync_timestamp.return_value = None

    worker = DownstreamSyncWorker(
        repository=repo,
        cloud_url="https://campus.internal",
        device_id="surv-01",
        device_secret="secret-key",
    )

    with patch("surveillance.sync._signed_request") as mock_req:
        # 1. First-ever baseline sync persists the initial cursor
        mock_req.return_value = _mock_response(
            {
                "users": [],
                "deleted_user_ids": [],
                "timestamp": "2026-12-02T00:00:00Z",
            }
        )
        worker.perform_sync()
        repo.update_last_sync_timestamp.assert_called_once_with("2026-12-02T00:00:00Z")

        # 2. Next idle poll does not write
        repo.update_last_sync_timestamp.reset_mock()
        mock_req.return_value = _mock_response(
            {
                "users": [],
                "deleted_user_ids": [],
                "timestamp": "2026-12-02T00:00:30Z",
            }
        )
        worker.perform_sync()
        repo.update_last_sync_timestamp.assert_not_called()

        # 3. Poll with actual user delta writes both delta and timestamp
        mock_req.return_value = _mock_response(
            {
                "users": [{"user_id": 42, "is_active": 1}],
                "deleted_user_ids": [],
                "timestamp": "2026-12-02T00:01:00Z",
            }
        )
        worker.perform_sync()
        repo.apply_delta.assert_called_once_with([{"user_id": 42, "is_active": 1}])
        repo.update_last_sync_timestamp.assert_called_once_with("2026-12-02T00:01:00Z")
