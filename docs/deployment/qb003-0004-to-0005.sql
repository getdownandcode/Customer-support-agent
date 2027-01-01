-- Reviewed, additive PostgreSQL DDL derived from 0005_request_events.py.
-- Use the entire script as ONE execution/transaction. Preview first, then Production.
-- Never run on a different revision, schema or partial prior attempt.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
LOCK TABLE public.alembic_version IN ACCESS EXCLUSIVE MODE;
DO $guard$
BEGIN
    IF current_schema() IS DISTINCT FROM 'public' THEN
        RAISE EXCEPTION 'QB003 refused: active schema must be public';
    END IF;
    IF (SELECT count(*) FROM public.alembic_version) <> 1
       OR NOT EXISTS (SELECT 1 FROM public.alembic_version
                      WHERE version_num = '0004_refund_proposals') THEN
        RAISE EXCEPTION 'QB003 refused: expected exactly revision 0004_refund_proposals';
    END IF;
    IF to_regclass('public.refunds') IS NULL OR to_regclass('public.tickets') IS NULL THEN
        RAISE EXCEPTION 'QB003 refused: missing parent tables';
    END IF;
    IF to_regclass('public.request_events') IS NOT NULL
       OR to_regclass('public.request_events_id_seq') IS NOT NULL
       OR to_regclass('public.request_events_pkey') IS NOT NULL
       OR to_regclass('public.ix_request_events_refund_id') IS NOT NULL
       OR to_regclass('public.ix_request_events_ticket_id') IS NOT NULL THEN
        RAISE EXCEPTION 'QB003 refused: existing or partial request-events objects';
    END IF;
END
$guard$;
SET LOCAL search_path TO public, pg_catalog;

CREATE TABLE public.request_events (
    id SERIAL NOT NULL,
    refund_id INTEGER,
    ticket_id INTEGER,
    kind VARCHAR(16) NOT NULL,
    status VARCHAR(16) NOT NULL,
    customer_message TEXT NOT NULL,
    private_note TEXT,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT request_event_target_valid CHECK (
        (refund_id IS NOT NULL AND ticket_id IS NULL
         AND status IN ('pending', 'approved', 'rejected') AND kind IN ('created', 'reviewed'))
        OR (ticket_id IS NOT NULL AND refund_id IS NULL
            AND status IN ('open', 'closed') AND kind IN ('created', 'closed'))
    ),
    FOREIGN KEY (refund_id) REFERENCES public.refunds (id),
    FOREIGN KEY (ticket_id) REFERENCES public.tickets (id)
);
CREATE INDEX ix_request_events_refund_id ON public.request_events (refund_id);
CREATE INDEX ix_request_events_ticket_id ON public.request_events (ticket_id);

DO $version$
DECLARE changed_rows integer;
BEGIN
    UPDATE public.alembic_version SET version_num = '0005_request_events'
    WHERE version_num = '0004_refund_proposals';
    GET DIAGNOSTICS changed_rows = ROW_COUNT;
    IF changed_rows <> 1 THEN
        RAISE EXCEPTION 'QB003 refused: revision update did not affect exactly one row';
    END IF;
END
$version$;
COMMIT;
