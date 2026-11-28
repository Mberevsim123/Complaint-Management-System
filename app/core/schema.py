"""Development schema management.

Production uses Alembic (``flask db upgrade``). For local SQLite databases we
create missing tables and *add missing columns* by diffing the SQLAlchemy
metadata against the live schema — so pulling new code never breaks an
existing demo database.
"""
from __future__ import annotations

import logging

from sqlalchemy import inspect, text
from sqlalchemy.sql.schema import ColumnDefault

log = logging.getLogger(__name__)


def _literal_default(column) -> str | None:
    default = column.default
    if not isinstance(default, ColumnDefault) or default.is_callable or default.is_clause_element:
        return None
    value = default.arg
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    return None


def sync_schema(db) -> list[str]:
    """Create tables and add any columns/indexes the models define but the DB lacks."""
    engine = db.engine
    db.create_all()
    if engine.dialect.name != "sqlite":
        return []
    inspector = inspect(engine)
    added: list[str] = []
    with engine.begin() as conn:
        for table in db.metadata.sorted_tables:
            present = {c["name"] for c in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in present:
                    continue
                ddl = f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {column.type.compile(dialect=engine.dialect)}'
                default = _literal_default(column)
                if default is not None:
                    ddl += f" DEFAULT {default}"
                    if not column.nullable:
                        ddl += " NOT NULL"
                conn.execute(text(ddl))
                added.append(f"{table.name}.{column.name}")
            for index in table.indexes:
                index.create(bind=conn, checkfirst=True)
    if added:
        log.info("schema.sync added columns: %s", ", ".join(added))
    return added
