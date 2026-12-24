-- Execute as bank_owner. The signing key is never granted to the application roles.
-- Bank-only test databases may lack the extension installed by db/init.
DO $policy$
BEGIN
IF to_regtype('public.vector') IS NOT NULL THEN
CREATE TABLE IF NOT EXISTS bank.policy_chunks (
 clause_id text NOT NULL, text text NOT NULL, source text NOT NULL, sha256 text NOT NULL,
 version text NOT NULL, approved_by text NOT NULL, approved boolean NOT NULL DEFAULT false,
 retired boolean NOT NULL DEFAULT true, embedding public.vector(384) NOT NULL,
 model_revision text NOT NULL, PRIMARY KEY (clause_id, sha256)
);
CREATE UNIQUE INDEX IF NOT EXISTS current_clause ON bank.policy_chunks(clause_id) WHERE NOT retired;
GRANT SELECT ON bank.policy_chunks TO bank_reader;
END IF;
END $policy$;

CREATE TABLE IF NOT EXISTS scope_key (singleton boolean PRIMARY KEY CHECK(singleton), secret text NOT NULL);
CREATE OR REPLACE FUNCTION scoped_case() RETURNS text LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,bank AS $$
 SELECT current_setting('bank.case_id',true) FROM bank.scope_key
 WHERE encode(public.hmac('db:' || current_setting('bank.case_id',true),secret,'sha256'),'hex')
       = current_setting('bank.proof',true)
$$;

CREATE TABLE IF NOT EXISTS cases (
 case_id text PRIMARY KEY, customer_id text NOT NULL, account_id text NOT NULL,
 disputed_txn_ids text[] NOT NULL CHECK(cardinality(disputed_txn_ids)>0),
 disputed_amount numeric(14,2) NOT NULL CHECK(disputed_amount>0),
 filed_on date NOT NULL, status text NOT NULL DEFAULT 'open',
 paid numeric NOT NULL DEFAULT 0 CHECK(paid>=0),
 -- Credit ever issued, the part still outstanding, and which purchase holds it.
 credit_issued numeric NOT NULL DEFAULT 0,
 provisional numeric NOT NULL DEFAULT 0 CHECK(provisional BETWEEN 0 AND credit_issued),
 credit_parts jsonb NOT NULL DEFAULT '{}',
 CHECK(paid+provisional<=disputed_amount)
);
CREATE TABLE IF NOT EXISTS findings (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, case_id text REFERENCES cases NOT NULL,
 finding jsonb NOT NULL, who text NOT NULL, created_at timestamptz DEFAULT now()
);
CREATE TABLE IF NOT EXISTS proposed_actions (
 proposal_id text PRIMARY KEY, case_id text REFERENCES cases NOT NULL,
 tool text NOT NULL, params jsonb NOT NULL, fingerprint text NOT NULL,
 executed boolean NOT NULL DEFAULT false, created_at timestamptz DEFAULT now(),
 UNIQUE(case_id,fingerprint)
);
CREATE TABLE IF NOT EXISTS approvals (
 approval_id text PRIMARY KEY, case_id text REFERENCES cases NOT NULL,
 proposal_id text REFERENCES proposed_actions NOT NULL UNIQUE, token_hash text UNIQUE NOT NULL,
 analyst text NOT NULL, expires_at timestamptz NOT NULL, used_at timestamptz
);
CREATE TABLE IF NOT EXISTS case_events (
 event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, case_id text REFERENCES cases NOT NULL,
 who text NOT NULL, human boolean NOT NULL, what text NOT NULL, why text NOT NULL,
 happened_at timestamptz NOT NULL DEFAULT clock_timestamp(), approval_id text,
 prompt_version text NOT NULL, model_version text NOT NULL, params jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS idempotency_keys (
 case_id text REFERENCES cases NOT NULL, key text NOT NULL, fingerprint text NOT NULL,
 result jsonb NOT NULL, PRIMARY KEY(case_id,key)
);

-- Keep each validated synthetic record intact. Ownership comes from the account/transaction joins at seed.
CREATE TABLE IF NOT EXISTS merchants (id text PRIMARY KEY, data jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS advisories (id text PRIMARY KEY, data jsonb NOT NULL);
DO $$
DECLARE t text;
BEGIN
 FOREACH t IN ARRAY ARRAY['customers','accounts','cards','transactions','fraud_scores',
                          'merchant_records','past_disputes','documents'] LOOP
   EXECUTE format('CREATE TABLE IF NOT EXISTS %I (id text PRIMARY KEY, customer_id text NOT NULL,
                   data jsonb NOT NULL)',t);
 END LOOP;
 FOREACH t IN ARRAY ARRAY['cases','case_events','findings','proposed_actions','approvals','idempotency_keys',
                          'customers','accounts','cards','transactions','fraud_scores',
                          'merchant_records','past_disputes','documents'] LOOP
   EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',t);
   EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY',t);
   EXECUTE format('DROP POLICY IF EXISTS owner_access ON %I',t);
   EXECUTE format('CREATE POLICY owner_access ON %I TO bank_owner USING (true)',t);
   EXECUTE format('DROP POLICY IF EXISTS scoped ON %I',t);
   IF t IN ('cases','case_events','findings','proposed_actions','approvals','idempotency_keys') THEN
     EXECUTE format('CREATE POLICY scoped ON %I TO bank_reader,bank_actor
                     USING (case_id=(SELECT scoped_case()))',t);
   ELSE
     EXECUTE format('CREATE POLICY scoped ON %I TO bank_reader,bank_actor
                     USING (customer_id=(SELECT customer_id FROM cases WHERE case_id=scoped_case()))',t);
   END IF;
 END LOOP;
END $$;

ALTER TABLE transactions ADD COLUMN IF NOT EXISTS allocated numeric NOT NULL DEFAULT 0
 CHECK(allocated>=0 AND allocated <= (data->>'amount')::numeric - (data->>'refunded_amount')::numeric);
ALTER TABLE cards ADD COLUMN IF NOT EXISTS frozen boolean NOT NULL DEFAULT false;
GRANT SELECT ON cases,customers,accounts,cards,transactions,merchants,advisories,merchant_records,
 fraud_scores,past_disputes,documents,findings,proposed_actions,case_events TO bank_reader;
GRANT SELECT ON cases,cards,transactions,proposed_actions,idempotency_keys,approvals,case_events TO bank_actor;
GRANT INSERT ON proposed_actions,idempotency_keys,case_events TO bank_actor;
GRANT UPDATE(status,paid,provisional,credit_issued,credit_parts) ON cases TO bank_actor;
GRANT UPDATE(frozen) ON cards TO bank_actor;
GRANT UPDATE(allocated) ON transactions TO bank_actor;
GRANT UPDATE(executed) ON proposed_actions TO bank_actor;
GRANT UPDATE(used_at) ON approvals TO bank_actor;

-- How much the agent may do alone on this case (DHP-10.1). Trusted intake sets it.
ALTER TABLE cases ADD COLUMN IF NOT EXISTS autonomy text NOT NULL DEFAULT 'L1'
 CHECK(autonomy IN ('L0','L1','L2'));
ALTER TABLE cases ADD COLUMN IF NOT EXISTS conversation jsonb NOT NULL DEFAULT '[]';
-- Cases opened for the analysts' screen. Evaluation runs open cases too, and those stay out of the queue.
ALTER TABLE cases ADD COLUMN IF NOT EXISTS queued boolean NOT NULL DEFAULT false;
-- Set when an analyst starts the agent, so that nobody else can start it or change the level meanwhile.
ALTER TABLE cases ADD COLUMN IF NOT EXISTS started_at timestamptz;
-- What the agent handed in. Only trusted owner code touches it, so the agent cannot rewrite its own record.
CREATE TABLE IF NOT EXISTS agent_runs (
 run_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, case_id text REFERENCES cases NOT NULL,
 run jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE proposed_actions ADD COLUMN IF NOT EXISTS rejected boolean NOT NULL DEFAULT false;

-- Nobody edits the audit log, not even the owner role that the analyst's screen uses.
CREATE OR REPLACE FUNCTION keep_history() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'case_events is append-only' USING ERRCODE='insufficient_privilege'; END $$;
CREATE OR REPLACE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON case_events
 FOR EACH STATEMENT EXECUTE FUNCTION keep_history();

-- Even direct actor SQL cannot reactivate a consumed approval.
DROP POLICY IF EXISTS consume_once ON approvals;
CREATE POLICY consume_once ON approvals AS RESTRICTIVE FOR UPDATE TO bank_actor
 USING (used_at IS NULL AND expires_at>clock_timestamp()) WITH CHECK (used_at IS NOT NULL);
DROP POLICY IF EXISTS execute_once ON proposed_actions;
CREATE POLICY execute_once ON proposed_actions AS RESTRICTIVE FOR UPDATE TO bank_actor
 USING (NOT executed AND NOT rejected) WITH CHECK (executed);
