"""Remove expired episodic memory and audit each removal in the same transaction."""

from services.core_banking_mcp.bank import DB, connect


def purge(db: DB) -> int:
    row = db.execute("SELECT bank.purge_memory() AS removed").fetchone()
    if row is None:
        raise RuntimeError("Missing purge count")
    return int(row["removed"])


if __name__ == "__main__":
    with connect("owner") as conn:
        removed = purge(conn)
    print(f"Removed {removed} expired memory rows.")
