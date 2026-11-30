"""
MemeGPT — Backup & Disaster Recovery CLI Manager
Specification: 06_Database/Backup_Recovery.md
"""

import argparse
import json
import os
import sys
from pathlib import Path

# Add backend directory to sys.path
backend_dir = Path(__file__).resolve().parent.parent / "backend"
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

from app.services.backup_service import (
    create_database_backup,
    restore_database_backup,
    create_qdrant_snapshot,
    verify_disaster_recovery_health,
)
from app.services.recovery_service import (
    get_recovery_scenarios_catalog,
    get_recovery_checklist,
    execute_recovery_dry_run,
)


def main():
    parser = argparse.ArgumentParser(description="MemeGPT Backup & Recovery Manager")
    parser.add_argument("--backup", action="store_true", help="Create a database backup")
    parser.add_argument("--restore", type=str, help="Restore database from specified backup file")
    parser.add_argument("--snapshot-qdrant", action="store_true", help="Create a Qdrant collection snapshot")
    parser.add_argument("--upload-r2", action="store_true", help="Upload created backup to Cloudflare R2 off-site bucket")
    parser.add_argument("--verify-dr", action="store_true", help="Verify Disaster Recovery readiness and RTO/RPO SLAs")
    parser.add_argument("--recover-scenario", type=int, choices=[1, 2, 3, 4], help="Execute recovery procedure dry-run for scenario 1-4")
    parser.add_argument("--checklist", action="store_true", help="Show recovery verification checklist")
    args = parser.parse_args()

    if args.backup or (not any([args.restore, args.snapshot_qdrant, args.verify_dr, args.recover_scenario, args.checklist])):
        print("Creating database backup...")
        res = create_database_backup()
        print(json.dumps(res, indent=2))
        if args.upload_r2 and res.get("path") and Path(res["path"]).exists():
            print(f"Uploading backup {res['path']} to offsite R2 bucket...")
            from app.config import settings, R2_BUCKET, R2_ENDPOINT
            try:
                import boto3
                access_key = (
                    os.getenv("R2_ACCESS_KEY")
                    or os.getenv("R2_ACCESS_KEY_ID")
                    or getattr(settings, "R2_ACCESS_KEY", "")
                    or getattr(settings, "R2_ACCESS_KEY_ID", "")
                )
                secret_key = (
                    os.getenv("R2_SECRET_KEY")
                    or os.getenv("R2_SECRET_ACCESS_KEY")
                    or getattr(settings, "R2_SECRET_KEY", "")
                    or getattr(settings, "R2_SECRET_ACCESS_KEY", "")
                )
                if not access_key or not secret_key:
                    print("ℹ️ Offsite upload skipped: R2 credentials not configured.")
                else:
                    s3 = boto3.client(
                        "s3",
                        endpoint_url=R2_ENDPOINT or getattr(settings, "R2_ENDPOINT", None),
                        aws_access_key_id=access_key,
                        aws_secret_access_key=secret_key,
                    )
                    bucket = R2_BUCKET or getattr(settings, "R2_BUCKET", "memegpt-backups")
                    s3.upload_file(res["path"], bucket, f"backups/{Path(res['path']).name}")
                    print(f"✅ Successfully uploaded offsite: r2://{bucket}/backups/{Path(res['path']).name}")
            except Exception as e:
                print(f"ℹ️ Offsite upload status: {e}")

    elif args.restore:
        print(f"Restoring database from {args.restore}...")
        res = restore_database_backup(args.restore)
        print(json.dumps(res, indent=2))

    elif args.snapshot_qdrant:
        print("Creating Qdrant snapshot...")
        res = create_qdrant_snapshot()
        print(json.dumps(res, indent=2))

    elif args.verify_dr:
        print("Verifying Disaster Recovery health...")
        res = verify_disaster_recovery_health()
        print(json.dumps(res, indent=2))

    elif args.recover_scenario:
        print(f"\n=== Executing Disaster Recovery Dry-Run: Scenario {args.recover_scenario} ===")
        res = execute_recovery_dry_run(args.recover_scenario)
        print(json.dumps(res, indent=2))

    elif args.checklist:
        checklist = get_recovery_checklist()
        print("\n=== Disaster Recovery Validation Checklist ===")
        for i, item in enumerate(checklist, 1):
            print(f" [ ] {i}. {item}")

    else:
        # Default behavior: run backup and verify
        res = create_database_backup()
        print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
