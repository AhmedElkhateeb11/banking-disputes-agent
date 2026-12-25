"""TEST_DATABASE_URL must point to a disposable Postgres 16 database with bootstrap privileges."""

import os
import secrets
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row

# Unit tests use the guard's rules only, as CI has no classifier file. tests/test_guards.py turns it on.
os.environ.setdefault("GUARD_CLASSIFIER", "off")
os.environ.setdefault("BANK_ENV", "development")  # the only place where that is allowed

from scripts.seed_bank import seed
from services.core_banking_mcp import bank, reads
from services.core_banking_mcp.bank import DB
from services.ui import desk


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> Iterator[DB]:
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL unset - requires disposable PostgreSQL with role creation")
    monkeypatch.setenv("BANK_HMAC_KEY", secrets.token_hex())
    with psycopg.connect(url, row_factory=dict_row) as db, db.transaction(force_rollback=True):
        db.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")
        for role in ("bank_owner", "bank_reader", "bank_actor"):
            if not db.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone():
                db.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(role)))
        db.execute("CREATE SCHEMA IF NOT EXISTS bank AUTHORIZATION bank_owner")
        db.execute("GRANT USAGE ON SCHEMA bank TO bank_reader,bank_actor")
        db.execute("SET LOCAL search_path=bank,public")
        db.execute("SET LOCAL ROLE bank_owner")
        seed(db)
        db.execute("""INSERT INTO cases(case_id,customer_id,account_id,disputed_txn_ids,
            disputed_amount,filed_on) VALUES('unit','C-10028','A-55028',ARRAY['T-880500'],100,'2026-12-10'),
            ('other','C-10029','A-55029',ARRAY['T-880514'],100,'2026-12-10')""")

        @contextmanager
        def connection(role: str) -> Iterator[DB]:
            with db.transaction():
                db.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier("bank_" + role)))
                yield db
                db.execute("SET LOCAL ROLE bank_owner")

        monkeypatch.setattr(bank, "connect", connection)
        monkeypatch.setattr(reads, "connect", connection)
        monkeypatch.setattr(desk, "connect", connection)
        yield db
