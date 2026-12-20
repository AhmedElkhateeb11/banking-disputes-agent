-- Run once as the cluster initializer. Existing volumes can replay this file.
\getenv owner_pw BANK_OWNER_PASSWORD
\getenv reader_pw BANK_READER_PASSWORD
\getenv actor_pw BANK_ACTOR_PASSWORD
\getenv agent_pw AGENT_STATE_PASSWORD
\getenv environment BANK_ENV
SELECT :'environment' = 'development' OR
    (:'owner_pw' NOT LIKE 'local-%' AND :'actor_pw' NOT LIKE 'local-%'
     AND :'agent_pw' NOT LIKE 'local-%' AND :'reader_pw' NOT LIKE 'local-%') AS configured
\gset
\if :configured
\else
  DO $$ BEGIN RAISE EXCEPTION 'Set unique bank credentials outside development'; END $$;
\endif
CREATE EXTENSION IF NOT EXISTS pgcrypto;
SELECT format('CREATE ROLE %I LOGIN', name)
FROM (VALUES ('bank_owner'),('bank_reader'),('bank_actor'),('bank_agent')) roles(name)
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname=name)
\gexec
ALTER ROLE bank_owner PASSWORD :'owner_pw';
ALTER ROLE bank_reader PASSWORD :'reader_pw';
ALTER ROLE bank_actor PASSWORD :'actor_pw';
CREATE SCHEMA IF NOT EXISTS bank AUTHORIZATION bank_owner;
GRANT USAGE ON SCHEMA bank TO bank_reader, bank_actor;
ALTER ROLE bank_owner SET search_path=bank,public;
ALTER ROLE bank_reader SET search_path=bank,public;
ALTER ROLE bank_actor SET search_path=bank,public;
ALTER ROLE bank_agent PASSWORD :'agent_pw';
CREATE SCHEMA IF NOT EXISTS agent_state AUTHORIZATION bank_agent;
ALTER ROLE bank_agent SET search_path=agent_state;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO bank_owner,bank_reader,bank_actor;
