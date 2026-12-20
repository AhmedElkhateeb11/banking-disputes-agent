"""Save what one person did in the workbench. Usage: python -m scripts.human.log P3

People fill in the form from memory, but the bank's audit log cannot be edited. The scorer therefore takes
decisions and times from the log. Run this on the test PC after a session, while the workbench is running.
"""

import json
import re
import subprocess
import sys

from scripts.human.build import ROOT
from scripts.human.score import LOGS

# The newest copy of each case this person touched, from the moment the case was prepared.
QUERY = """
WITH mine AS (
    SELECT DISTINCT ON (left(case_id, 15)) case_id FROM bank.case_events
    WHERE human AND lower(who) = lower('{person}') ORDER BY left(case_id, 15), event_id DESC
)
SELECT coalesce(json_agg(json_build_object(
    'case', left(case_id, 15), 'at', happened_at, 'who', who, 'what', what, 'why', why, 'params', params
) ORDER BY event_id), '[]') FROM bank.case_events JOIN mine USING (case_id) WHERE human
"""


def main() -> None:
    person = sys.argv[1].upper() if len(sys.argv) == 2 else ""
    if not re.fullmatch(r"P\d", person):
        raise SystemExit("Usage: python -m scripts.human.log P3")
    command = ["docker", "compose", "exec", "-T", "postgres", "psql", "-U", "niletrust", "-d", "niletrust"]
    found = subprocess.run(  # noqa: S603
        [*command, "-At", "-c", QUERY.format(person=person)],
        cwd=ROOT,
        capture_output=True,
        check=True,
        encoding="utf-8",
    )
    events = json.loads(found.stdout)
    if not events:
        raise SystemExit(f"{person} did nothing in this workbench")
    LOGS.mkdir(parents=True, exist_ok=True)
    target = LOGS / f"{person}.json"
    target.write_text(json.dumps(events, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"{target}: {len(events)} steps in {len({e['case'] for e in events})} cases")


if __name__ == "__main__":
    main()
