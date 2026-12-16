# 0004. Banking tools and authority

Accepted for the synthetic bank.

## Decision

Use the official Python MCP server in stateless Streamable HTTP mode with JSON responses.
Each HTTP request carries a signed case and role. A shared Pydantic catalogue supplies discovery
and strict input checks. The server checks the role again on invocation. Only trusted client
code chooses a role, idempotency key or approval header. The model supplies tool arguments.
The client validates the JSON-RPC envelope, request ID and tool-specific result.

The Postgres initializer creates three login roles and installs pgcrypto. The one-shot owner
job creates the schema and inserts missing world records. It derives ownership through accounts
and transactions. The reader and actor use transaction-local case settings. A separate HMAC
domain binds the database setting to the case so changing a setting alone grants no access.
Forced row policies derive the current customer from the scoped case. Owner access is reserved
for setup and trusted analyst code. The agent process gets the reader login for its health check.

A write locks the case, checks for a saved response and locks disputed purchases in ID order.
The purchase allocation includes prior returns and reserves chargebacks against duplicate payouts.
The case stores final payments, outstanding credit and lifetime credit issued separately.
The approval threshold uses lifetime credit. A final payment absorbs credit and allocates only
the difference. Declining releases outstanding credit and is blocked after a final payment.
Each case tracks its provisional share per purchase so a release preserves other cases' funds.
A case cannot close as paid while credit is outstanding.

Escalation permits only analyst-approved final actions, including a freeze or closure.
Owner code calls `record_customer_reply(db, case_id)` to reopen a case awaiting information.
The audit records receipt without the customer's message.

A proposal fingerprint covers the tool
and canonical arguments. Only a human-facing process with owner privileges issues a random
approval. It stores a digest and an expiry. Consumption, execution, the retry result and the
append-only event commit together. A retry uses the same key. Submitting an approval starts
a new operation with a fresh key.

## Consequences

Trusted case intake must insert a case with the customer, account, purchase IDs, filing date
and disputed amount. The world contains no case intake records. Evaluation data stays separate.
The ledger models payments as transaction allocations and customer questions as recorded
template requests. There is no external settlement or messaging system.

Fraud echoes the scoped synthetic score. Evidence reads only a matching file and digest.
The services use one worker each so counted and timed faults have one in-memory owner.
Restarting clears faults. The isolated smoke runner uses both owner and runtime credentials
to simulate an analyst, exercise the real services and test SQL permissions.
