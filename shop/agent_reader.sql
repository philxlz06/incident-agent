-- Read-only login for the incident agent: can SEE activity, can't read or change shop data.
CREATE ROLE agent_reader LOGIN PASSWORD 'agent_reader';
GRANT pg_monitor TO agent_reader;
ALTER ROLE agent_reader SET default_transaction_read_only = on;