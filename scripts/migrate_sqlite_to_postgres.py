"""
Safe, non-destructive migration script from local SQLite (instance/smartstock.db)
to PostgreSQL (DATABASE_URL).

- Reads the source SQLite database without modifying or deleting it.
- Creates all target tables using the current SQLAlchemy multi-user models.
- Preserves primary keys, user_id ownership, timestamps, and foreign-key integrity.
- Resets PostgreSQL SERIAL/IDENTITY sequences after migration.

Usage:
    python scripts/migrate_sqlite_to_postgres.py --source instance/smartstock.db --target "$DATABASE_URL"
"""

import argparse
import os
import sys
from pathlib import Path

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.models import (  # noqa: E402
    Category,
    Customer,
    Product,
    Purchase,
    PurchaseItem,
    Sale,
    SaleItem,
    SaleReturn,
    SaleReturnItem,
    StockMovement,
    StoreSetting,
    User,
    db,
)
from config import normalize_database_url  # noqa: E402

MIGRATION_ORDER = [
    User,
    StoreSetting,
    Category,
    Product,
    Customer,
    Sale,
    SaleItem,
    SaleReturn,
    SaleReturnItem,
    Purchase,
    PurchaseItem,
    StockMovement,
]


def migrate_database(source_sqlite_path: Path, target_url: str) -> dict[str, int]:
    """Copy all records from source SQLite file into target database preserving IDs and user isolation."""
    if not source_sqlite_path.exists():
        raise FileNotFoundError(f"Source SQLite database not found: {source_sqlite_path}")

    normalized_target = normalize_database_url(target_url)
    if normalized_target.startswith("sqlite:///"):
        raise ValueError("Target DATABASE_URL must point to PostgreSQL (or another target database), not SQLite.")

    source_uri = f"sqlite:///{source_sqlite_path.resolve().as_posix()}"
    src_engine = create_engine(source_uri, connect_args={"check_same_thread": False})
    dst_engine = create_engine(normalized_target, pool_pre_ping=True)

    # Create target schema cleanly without dropping existing data
    db.metadata.create_all(bind=dst_engine)

    src_inspector = inspect(src_engine)
    src_tables = set(src_inspector.get_table_names())
    copied_counts: dict[str, int] = {}

    with Session(src_engine) as src_session, Session(dst_engine) as dst_session:
        # Abort safely if target already has users to prevent accidental duplicates/corruption
        existing_users = dst_session.query(User).count()
        if existing_users > 0:
            raise RuntimeError(
                f"Target database already contains {existing_users} user(s). "
                "Aborting migration to protect existing production data."
            )

        for model in MIGRATION_ORDER:
            table_name = model.__tablename__
            if table_name not in src_tables:
                copied_counts[table_name] = 0
                continue

            rows = src_session.query(model).order_by(model.id.asc()).all()
            cols = [col.name for col in model.__table__.columns]
            for row in rows:
                payload = {col: getattr(row, col) for col in cols}
                dst_session.add(model(**payload))
            dst_session.flush()
            copied_counts[table_name] = len(rows)

        # Reset PostgreSQL sequences so subsequent inserts get the next ID
        if dst_engine.dialect.name == "postgresql":
            for model in MIGRATION_ORDER:
                table_name = model.__tablename__
                dst_session.execute(
                    text(
                        f"SELECT setval(pg_get_serial_sequence('{table_name}', 'id'), "
                        f"COALESCE((SELECT MAX(id) FROM {table_name}), 1), "
                        f"(SELECT COUNT(*) > 0 FROM {table_name}))"
                    )
                )

        dst_session.commit()

    src_engine.dispose()
    dst_engine.dispose()
    return copied_counts


def main():
    parser = argparse.ArgumentParser(description="Migrate SmartStock SQLite database to PostgreSQL.")
    parser.add_argument(
        "--source",
        default=str(PROJECT_ROOT / "instance" / "smartstock.db"),
        help="Path to source SQLite database (default: instance/smartstock.db)",
    )
    parser.add_argument(
        "--target",
        default=os.environ.get("DATABASE_URL", ""),
        help="Target PostgreSQL DATABASE_URL (default: DATABASE_URL env var)",
    )
    args = parser.parse_args()

    if not args.target:
        print("Error: Target PostgreSQL DATABASE_URL is required via --target or DATABASE_URL env var.", file=sys.stderr)
        sys.exit(1)

    counts = migrate_database(Path(args.source), args.target)
    print("Migration completed successfully (source SQLite file untouched):")
    for table_name, count in counts.items():
        print(f"  - {table_name}: {count} row(s)")


if __name__ == "__main__":
    main()
