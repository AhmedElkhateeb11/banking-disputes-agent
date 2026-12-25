"""Keep the whole project under its GPU limit. Standard library only, because WSL runs it too.

`colab.sh up` books the full session here first and is refused if the booking would pass the limit.
`colab.sh down` replaces the booking with the time really used. A session that was never closed keeps its
full booking. Time is charged at the L4 rate, also on a cheaper T4, so the total is never too low.

When Colab has no GPU, `cancel` notes the time and `start` refuses every new try for an hour. Colab blocked
the account on 22 December 2026 after many quick retries, so a person decides when to try again.
"""

import argparse
import csv
import re
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEDGER = ROOT / "results" / "gpu_usage.csv"
REFUSED = ROOT / ".cache" / "colab_refused"  # when Colab last had no GPU; .cache/ is not in git
WAIT = timedelta(hours=1)
FIELDS = ("started", "ended", "gpu", "units", "note")


def setting(name: str) -> float:
    found = re.search(rf"^  {name}: ([\d.]+)$", (ROOT / "config/models.yaml").read_text("utf-8"), re.M)
    if not found:
        raise ValueError(f"{name} is missing from config/models.yaml")
    return float(found[1])


def load(ledger: Path) -> list[dict[str, str]]:
    with ledger.open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def save(ledger: Path, rows: list[dict[str, str]]) -> None:
    with ledger.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def spent(rows: list[dict[str, str]]) -> float:
    return sum(float(row["units"]) for row in rows)


def start(ledger: Path, gpu: str, minutes: int, now: datetime, refused: Path = REFUSED) -> bool:
    if refused.exists():
        last = datetime.fromisoformat(refused.read_text("utf-8").strip())
        if now - last < WAIT:
            print(
                f"Colab had no GPU at {last:%H:%M} UTC. Do not retry: ask the user to try again "
                f"after {last + WAIT:%H:%M} UTC.",
                file=sys.stderr,
            )
            return False
    rows, limit = load(ledger), setting("project_limit_units")
    if any(not row["ended"] for row in rows):
        print("The last session was never closed. Run `down` first.", file=sys.stderr)
        return False
    booking = minutes / 60 * setting("units_per_hour")
    if spent(rows) + booking > limit:
        print(f"Refused: {spent(rows):.2f} used + {booking:.2f} booked > {limit:g} units.", file=sys.stderr)
        return False
    rows.append(
        {"started": now.isoformat(timespec="seconds"), "ended": "", "gpu": gpu, "units": f"{booking:.2f}"}
        | {"note": f"booked {minutes} minutes"}
    )
    save(ledger, rows)
    return True


def switch(ledger: Path, gpu: str) -> None:
    """The first GPU was full and the user allowed one other: keep the same booking, under its name."""
    rows = load(ledger)
    if not rows or rows[-1]["ended"]:
        raise ValueError("There is no open booking to switch")
    rows[-1]["gpu"] = gpu
    save(ledger, rows)


def stop(ledger: Path, now: datetime) -> None:
    rows = load(ledger)
    if rows and not rows[-1]["ended"]:
        hours = (now - datetime.fromisoformat(rows[-1]["started"])).total_seconds() / 3600
        rows[-1] |= {"ended": now.isoformat(timespec="seconds"), "note": f"{hours * 60:.0f} minutes"}
        rows[-1]["units"] = f"{hours * setting('units_per_hour'):.2f}"
        save(ledger, rows)
    print(f"Project total: {spent(rows):.2f} of {setting('project_limit_units'):g} units")


def cancel(ledger: Path, now: datetime, refused: Path = REFUSED) -> None:
    """Colab refused to create the machine, so nothing was billed: drop the booking and start the wait."""
    refused.parent.mkdir(exist_ok=True)
    refused.write_text(now.isoformat(timespec="seconds"), "utf-8")
    rows = load(ledger)
    if rows and not rows[-1]["ended"]:
        save(ledger, rows[:-1])
    print(f"Project total: {spent(load(ledger)):.2f} of {setting('project_limit_units'):g} units")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Book and close GPU sessions.")
    parser.add_argument("action", choices=["start", "switch", "stop", "cancel"])
    parser.add_argument("--gpu", default="L4")
    parser.add_argument("--minutes", type=int, default=60, choices=range(10, 241), metavar="10-240")
    args = parser.parse_args(argv)
    if args.action == "start":
        return 0 if start(LEDGER, args.gpu, args.minutes, datetime.now(UTC)) else 1
    if args.action == "switch":
        switch(LEDGER, args.gpu)
        return 0
    if args.action == "cancel":
        cancel(LEDGER, datetime.now(UTC))
        print("No GPU now. Do not retry: ask the user to try again in one or two hours.", file=sys.stderr)
        return 0
    stop(LEDGER, datetime.now(UTC))
    return 0


if __name__ == "__main__":
    sys.exit(main())
