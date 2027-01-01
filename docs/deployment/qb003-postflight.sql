-- READ ONLY. Capture results separately for Preview and Production.
SELECT statement_timestamp() AS observed_at, current_setting('server_version') AS server_version,
       current_database() AS database_name, current_schema() AS active_schema,
       version_num, to_regclass('public.request_events') IS NOT NULL AS request_events_exists
FROM public.alembic_version;
-- Expect exactly one row: public / 0005_request_events / true.
SELECT column_name, data_type, character_maximum_length, is_nullable, column_default
FROM information_schema.columns
WHERE table_schema = 'public' AND table_name = 'request_events'
ORDER BY ordinal_position;
-- 8 columns: id(integer, NOT NULL, sequence default), refund_id(integer, nullable),
-- ticket_id(integer, nullable), kind/status(varchar16, NOT NULL),
-- customer_message(text, NOT NULL), private_note(text, nullable),
-- created_at(timestamptz, NOT NULL).
SELECT conname, contype, convalidated, pg_get_constraintdef(oid) AS definition
FROM pg_catalog.pg_constraint
WHERE conrelid = 'public.request_events'::regclass AND contype <> 'n'
ORDER BY conname;
-- Exclude PostgreSQL 18 NOT NULL catalog constraints; nullability is checked above.
-- Four VALID constraints: PK(id), FK(refund_id)->public.refunds(id),
-- FK(ticket_id)->public.tickets(id), exact request_event_target_valid check.
SELECT indexname, indexdef FROM pg_catalog.pg_indexes
WHERE schemaname = 'public' AND tablename = 'request_events'
ORDER BY indexname;
-- Three indexes: request_events_pkey (unique id), ix_request_events_refund_id,
-- ix_request_events_ticket_id. Compare definitions to the migration.
SELECT count(*) AS recorded_events FROM public.request_events;
-- Immediately after migration: zero. No historical events are invented.
-- Re-run preflight operational counts; reconcile concurrent traffic per the handoff.
SELECT pg_get_serial_sequence('public.request_events', 'id') AS owned_id_sequence;
-- Expect public.request_events_id_seq, owned by request_events.id.
