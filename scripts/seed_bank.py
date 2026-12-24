"""Initialize as bank_owner. Replaying the world never overwrites live records."""

import json
from pathlib import Path
from typing import Any

import yaml
from psycopg import Connection, sql
from psycopg.types.json import Jsonb
from pydantic import PositiveInt, TypeAdapter

from services.core_banking_mcp.bank import connect
from services.tools.auth import secret
from services.world.models import World
from services.world.policy import advisories


def seed(conn: Connection[Any]) -> None:
    conn.execute(sql.SQL(Path("db/bank.sql").read_text(encoding="utf8")))
    config = yaml.safe_load(Path("config/memory.yaml").read_text(encoding="utf8"))
    months = TypeAdapter(PositiveInt).validate_python(config["retention_months"], strict=True)
    conn.execute(
        """INSERT INTO memory_policy VALUES(true,%s)
        ON CONFLICT(singleton) DO UPDATE SET retention_months=excluded.retention_months""",
        (months,),
    )
    conn.execute(
        """INSERT INTO scope_key VALUES(true,%s)
        ON CONFLICT(singleton) DO UPDATE SET secret=excluded.secret""",
        (secret("BANK_HMAC_KEY"),),
    )
    world = World.model_validate(
        {
            p.stem: [json.loads(line) for line in p.read_text(encoding="utf8").splitlines()]
            for p in Path("data/world").glob("*.jsonl")
        }
    )
    accounts = {a.account_id: a.customer_id for a in world.accounts}
    owners = {t.txn_id: accounts[t.account_id] for t in world.transactions}
    tables = world.model_dump(mode="json")
    tables["advisories"] = [a.model_dump(mode="json") for a in advisories()]
    for table, rows in tables.items():
        shared = table in {"merchants", "advisories"}
        values: list[tuple[Any, ...]] = []
        for row in rows:
            key = {
                "past_disputes": "dispute_id",
                "fraud_scores": "txn_id",
                "merchant_records": "record_id",
                "transactions": "txn_id",
                "advisories": "id",
            }.get(table, table.removesuffix("s") + "_id")
            record_id = row[key]
            if shared:
                values.append((record_id, Jsonb(row)))
            else:
                customer = (
                    row.get("customer_id") or accounts.get(row.get("account_id")) or owners[row["txn_id"]]
                )
                values.append((record_id, customer, Jsonb(row)))
        columns = "id,data" if shared else "id,customer_id,data"
        query = sql.SQL("INSERT INTO {} ({}) VALUES ({}) ON CONFLICT DO NOTHING").format(
            sql.Identifier(table),
            sql.SQL(columns),
            sql.SQL(",").join(sql.Placeholder() for _ in columns.split(",")),
        )
        with conn.cursor() as cur:
            cur.executemany(query, values)


if __name__ == "__main__":
    from scripts.ingest_policy import ingest

    with connect("owner") as conn:
        seed(conn)
        ingest(conn)  # the approved policy snapshot that search_policy reads
