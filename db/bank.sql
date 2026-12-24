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

-- Trusted intake can classify a case directly. Older cases may only have an agent run.
ALTER TABLE cases ADD COLUMN IF NOT EXISTS dispute_type text
 CHECK(dispute_type IN ('DUP','AMT','NRC','SUB','FRD','CRN'));
CREATE TABLE IF NOT EXISTS memory_policy (
 singleton boolean PRIMARY KEY CHECK(singleton), retention_months integer NOT NULL CHECK(retention_months>0)
);

CREATE OR REPLACE FUNCTION valid_memory_clauses(ids text[]) RETURNS boolean
LANGUAGE sql IMMUTABLE STRICT AS $$
 SELECT cardinality(ids) BETWEEN 0 AND 32 AND (cardinality(ids)=0 OR array_ndims(ids)=1)
 AND NOT EXISTS (SELECT FROM unnest(ids) AS id
                 WHERE id IS NULL OR id !~ '^(DHP|SOP-[A-Z]{3}|FPB)-[\d.]+$')
$$;

CREATE TABLE IF NOT EXISTS episodic_memory (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 customer_id text NOT NULL CHECK(customer_id ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$'),
 case_id text NOT NULL UNIQUE REFERENCES cases CHECK(case_id ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$'),
 dispute_type text CHECK(dispute_type IN ('DUP','AMT','NRC','SUB','FRD','CRN')),
 outcome text NOT NULL CHECK(outcome IN ('refund','chargeback','decline','not_yet_eligible')),
 amount numeric(14,2) NOT NULL CHECK(amount>=0 AND amount<>'NaN'::numeric),
 currency text NOT NULL CHECK(currency IN ('EGP','USD')),
 cited_clauses text[] NOT NULL CHECK(valid_memory_clauses(cited_clauses)),
 closed_on date NOT NULL, written_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 expires_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS memory_recent ON episodic_memory(customer_id,written_at DESC,id DESC);
ALTER TABLE episodic_memory ENABLE ROW LEVEL SECURITY;
ALTER TABLE episodic_memory FORCE ROW LEVEL SECURITY;
GRANT SELECT ON episodic_memory TO bank_reader;
REVOKE UPDATE,TRUNCATE ON episodic_memory FROM bank_owner;
DROP POLICY IF EXISTS memory_read ON episodic_memory;
CREATE POLICY memory_read ON episodic_memory FOR SELECT TO bank_reader USING (
 customer_id=(SELECT customer_id FROM cases WHERE case_id=scoped_case()) AND expires_at>now()
);
DROP POLICY IF EXISTS memory_admin ON episodic_memory;
CREATE POLICY memory_admin ON episodic_memory FOR SELECT TO bank_owner USING (true);
DROP POLICY IF EXISTS memory_write ON episodic_memory;
CREATE POLICY memory_write ON episodic_memory FOR INSERT TO bank_owner WITH CHECK (
 EXISTS (SELECT FROM cases c WHERE c.case_id=episodic_memory.case_id
         AND c.customer_id=episodic_memory.customer_id AND c.status='closed')
);
DROP POLICY IF EXISTS memory_expired ON episodic_memory;
CREATE POLICY memory_expired ON episodic_memory FOR DELETE TO bank_owner
 USING (expires_at<=now() AND current_setting('bank.purging',true)='on');

-- The actor never receives access to memory or to the retention setting.
CREATE OR REPLACE FUNCTION remember_closure() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,bank,pg_temp AS $$
DECLARE
 decision jsonb;
 kind text;
 denomination text;
 written timestamptz := clock_timestamp();
BEGIN
 -- Memory never blocks a close: without one approved, executed close_case there is nothing to remember.
 SELECT p.params INTO decision FROM proposed_actions p
 JOIN approvals a USING (case_id,proposal_id)
 WHERE p.case_id=NEW.case_id AND p.tool='close_case' AND p.executed AND NOT p.rejected
 AND a.used_at IS NOT NULL AND a.used_at<a.expires_at
 ORDER BY a.used_at DESC LIMIT 1;
 IF decision IS NULL THEN
   RETURN NEW;
 END IF;

 SELECT run #>> '{proposal,dispute_type}' INTO kind FROM agent_runs
 WHERE case_id=NEW.case_id ORDER BY run_id DESC LIMIT 1;
 SELECT data->>'currency' INTO denomination FROM transactions
 WHERE id=NEW.disputed_txn_ids[1] AND customer_id=NEW.customer_id;
 IF denomination IS NULL THEN
   SELECT data->>'currency' INTO denomination FROM accounts
   WHERE id=NEW.account_id AND customer_id=NEW.customer_id;
 END IF;

 INSERT INTO episodic_memory(customer_id,case_id,dispute_type,outcome,amount,currency,
                            cited_clauses,closed_on,written_at,expires_at)
 VALUES(NEW.customer_id,NEW.case_id,coalesce(NEW.dispute_type,kind),decision->>'outcome',NEW.paid,
        denomination,
        -- Only real policy IDs are kept; an odd ID the tool accepted is left out rather than failing the close.
        ARRAY(SELECT c FROM jsonb_array_elements_text(decision->'cited_clauses') c
              WHERE c ~ '^(DHP|SOP-[A-Z]{3}|FPB)-[\d.]+$' LIMIT 32),
        written::date,written,written+make_interval(months=>(SELECT retention_months FROM memory_policy)))
 ON CONFLICT(case_id) DO NOTHING;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION remember_closure() FROM PUBLIC;
CREATE OR REPLACE TRIGGER remember_closed_case AFTER UPDATE OF status ON cases
 FOR EACH ROW WHEN (NEW.status='closed' AND OLD.status<>'closed') EXECUTE FUNCTION remember_closure();

CREATE OR REPLACE FUNCTION purge_memory() RETURNS bigint LANGUAGE plpgsql
SET search_path=pg_catalog,bank,pg_temp AS $$
DECLARE removed bigint;
BEGIN
 PERFORM set_config('bank.purging','on',true);
 WITH expired AS (
   DELETE FROM episodic_memory WHERE expires_at<=now() RETURNING case_id
 )
 INSERT INTO case_events(case_id,who,human,what,why,prompt_version,model_version,params)
 SELECT case_id,'bank_owner',false,'purge_memory','expired','none','none','{}' FROM expired;
 GET DIAGNOSTICS removed = ROW_COUNT;
 PERFORM set_config('bank.purging','off',true);
 RETURN removed;
END $$;
REVOKE ALL ON FUNCTION purge_memory() FROM PUBLIC;
