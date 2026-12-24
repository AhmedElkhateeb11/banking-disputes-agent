# 0011. Keep approved dispute outcomes per customer

## Context

Analysts need recent decisions with their policy references. A customer can put
instructions in an attachment or a message, and the model may repeat them in its
rationale. Saving any of that prose would carry the attack into future cases.
The bank also needs to stop serving expired records even if housekeeping fails.

## Options and decision

An insert in the Python action handler would require granting the actor write
access or opening another owner transaction. A second connection could commit
independently of the closure. We chose an owner-owned PostgreSQL trigger with a
fixed search path. It runs in the closing transaction and gives the actor no
privileges on memory. Memory must never block a close, so the trigger skips the row
when it finds no approved close and leaves out any cited ID that is not a policy clause.

## Write policy

The action handler verifies the analyst's approval against the exact proposal.
On transition to closed, the trigger looks for an executed, unrejected close
proposal with a consumed approval for the same case and writes nothing without one.
Escalation, pending approval and an owner closing the case directly produce no row. The case ID is unique, and retries cannot extend expiry.

The trigger selects only identifiers, the paid amount, currency from the
customer's disputed transaction (or account), the outcome, clause IDs and dates.
It uses the case classification when present. Existing intake does not provide
one, so the fallback is the latest saved case proposal's structured dispute type.
If neither exists the type stays null. A missing classification does not justify
inferring a type from text. Database constraints restrict the identifiers, type,
currency, outcome and every clause ID; the trigger keeps only IDs that match the
policy's formats (DHP, SOP, FPB). Documents, messages, findings and rationales have no
destination column. The `close_case` input check is unchanged, so saved model answers still replay.

## Expiry and access

Seeding copies the positive month count from `config/memory.yaml` into an
owner-only policy row. Each closure adds that many calendar months to its write
timestamp. Reseeding changes future writes only. Forced row-level security
allows the reader to select only rows for the signed case's customer with
`expires_at > now()`. The tool checks the requested customer too. Analysts get
the newest 20 entries, with ID breaking timestamp ties. Agent access awaits
before/after evaluations.

There is no update policy. The owner-only purge enables deletion within its
transaction, limited by the expiry policy, and records one audit event for each
deleted case. Run `make purge-memory` with owner credentials for housekeeping.
The command prints the committed count, including zero. As with the rest of
the bank schema, the schema owner is trusted.

## Verification

Run `uv run pytest -q tests/test_episodic_memory.py` with the disposable test
database configured. The tests use real roles and compare a request from
C-10028 for C-10029 with an unfiltered SQL read under the same case scope.
They also exercise approval and rollback, duplicate closure, poisoned evidence,
invalid clauses, write privileges, result ordering, visibility at the expiry
boundary before cleanup, and the purge audit.
