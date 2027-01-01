-- READ ONLY. Run in the confirmed resource's Vercel Database > Query editor.
SELECT current_database() AS database_name, current_schema() AS active_schema,
       version_num,
       to_regclass('public.request_events') IS NOT NULL AS request_events_exists,
       to_regclass('public.request_events_id_seq') IS NOT NULL AS event_sequence_exists,
       to_regclass('public.ix_request_events_refund_id') IS NOT NULL AS refund_index_exists,
       to_regclass('public.ix_request_events_ticket_id') IS NOT NULL AS ticket_index_exists
FROM public.alembic_version;
-- Expect exactly one row: public / 0004_refund_proposals / all false.
-- Capture these counts before and after; existing operational counts must match.
SELECT 'customers' AS table_name, count(*) AS row_count FROM public.customers
UNION ALL SELECT 'orders', count(*) FROM public.orders
UNION ALL SELECT 'order_items', count(*) FROM public.order_items
UNION ALL SELECT 'refunds', count(*) FROM public.refunds
UNION ALL SELECT 'tickets', count(*) FROM public.tickets
UNION ALL SELECT 'messages', count(*) FROM public.messages
UNION ALL SELECT 'identities', count(*) FROM public.identities
UNION ALL SELECT 'auth_sessions', count(*) FROM public.auth_sessions
UNION ALL SELECT 'auth_login_states', count(*) FROM public.auth_login_states
UNION ALL SELECT 'refund_proposals', count(*) FROM public.refund_proposals
UNION ALL SELECT 'doc_chunks', count(*) FROM public.doc_chunks
ORDER BY table_name;
