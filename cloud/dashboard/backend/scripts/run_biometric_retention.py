"""Daily CLI runner for PDPA biometric retention and aged snapshot cleanup.

Invoked automatically by ``smart-campus-retention.timer`` on the Exabytes server,
or manually with ``--dry-run`` to preview pending purges.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parents[2]
for p in (str(BACKEND_DIR), str(REPO_ROOT), str(REPO_ROOT / "cloud")):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.core.database import SessionLocal  # noqa: E402
from app.services.biometric_retention import run_biometric_retention_purge  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Run PDPA biometric retention and snapshot purge.")
    parser.add_argument("--dry-run", action="store_true", help="Preview records to purge without modifying DB or files.")
    parser.add_argument(
        "--snapshot-days",
        type=int,
        default=int(os.getenv("BIOMETRIC_SNAPSHOT_RETENTION_DAYS", "90")),
        help="Delete unknown/spoof snapshots older than N days (default: 90).",
    )
    parser.add_argument(
        "--visitor-grace-days",
        type=int,
        default=int(os.getenv("VISITOR_BIOMETRIC_GRACE_DAYS", "7")),
        help="Purge expired visitor embeddings N days after expiry (default: 7).",
    )
    args = parser.parse_args()

    with SessionLocal() as db:
        summary = run_biometric_retention_purge(
            db,
            snapshot_retention_days=args.snapshot_days,
            visitor_grace_days=args.visitor_grace_days,
            dry_run=args.dry_run,
        )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
