-- PREVIEW ONLY: run only in quickbite-postgres-preview / store_ZWea1SdZMS5OSnqd.
-- SQL storage smoke, not an HTTP/business-rule or authentication test.
-- All inserted rows and status changes roll back. PostgreSQL sequence gaps may remain.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DO $smoke$
DECLARE
    customer_key integer; order_key integer; refund_key integer; ticket_key integer;
    violated_constraint text;
BEGIN
    IF current_schema() IS DISTINCT FROM 'public'
       OR (SELECT count(*) FROM public.alembic_version) <> 1
       OR NOT EXISTS (SELECT 1 FROM public.alembic_version
                      WHERE version_num = '0005_request_events') THEN
        RAISE EXCEPTION 'QB003 Preview smoke refused: expected public schema at 0005';
    END IF;
    INSERT INTO public.customers (name) VALUES ('QB003 disposable Preview smoke')
        RETURNING id INTO customer_key;
    INSERT INTO public.orders
        (customer_id, restaurant, status, delivery_fee, total, placed_at, eta, delivered_at)
        VALUES (customer_key, 'QB003 disposable Preview smoke', 'delivered', 0, 450,
                now() - interval '2 hours', now() - interval '1 hour', now() - interval '1 hour')
        RETURNING id INTO order_key;
    INSERT INTO public.refunds (order_id, amount, reason, status, created_at)
        VALUES (order_key, 450, 'wrong', 'pending', now()) RETURNING id INTO refund_key;
    INSERT INTO public.request_events (refund_id, kind, status, customer_message, created_at)
        VALUES (refund_key, 'created', 'pending', 'Disposable Preview creation', now());
    UPDATE public.refunds SET status = 'approved' WHERE id = refund_key;
    INSERT INTO public.request_events (refund_id, kind, status, customer_message, created_at)
        VALUES (refund_key, 'reviewed', 'approved', 'Disposable Preview review', now());
    BEGIN
        UPDATE public.refunds SET status = 'rejected' WHERE id = refund_key;
        INSERT INTO public.request_events (refund_id, kind, status, customer_message, created_at)
            VALUES (refund_key, 'reviewed', 'rejected', 'Must roll back', now());
        RAISE EXCEPTION 'Intentional savepoint rollback';
    EXCEPTION WHEN raise_exception THEN
        NULL;
    END;
    IF (SELECT status FROM public.refunds WHERE id = refund_key) <> 'approved'
       OR (SELECT count(*) FROM public.request_events WHERE refund_id = refund_key) <> 2 THEN
        RAISE EXCEPTION 'Refund state/event rollback failed';
    END IF;
    INSERT INTO public.tickets (customer_id, order_id, summary, status, created_at)
        VALUES (customer_key, order_key, 'Disposable Preview ticket', 'open', now())
        RETURNING id INTO ticket_key;
    INSERT INTO public.request_events (ticket_id, kind, status, customer_message, created_at)
        VALUES (ticket_key, 'created', 'open', 'Disposable Preview ticket creation', now());
    UPDATE public.tickets SET status = 'closed' WHERE id = ticket_key;
    INSERT INTO public.request_events (ticket_id, kind, status, customer_message, created_at)
        VALUES (ticket_key, 'closed', 'closed', 'Disposable Preview resolution', now());
    IF (SELECT status FROM public.tickets WHERE id = ticket_key) <> 'closed'
       OR (SELECT count(*) FROM public.request_events WHERE ticket_id = ticket_key) <> 2 THEN
        RAISE EXCEPTION 'Ticket events missing';
    END IF;
    BEGIN
        INSERT INTO public.request_events
            (refund_id, ticket_id, kind, status, customer_message, created_at)
            VALUES (refund_key, ticket_key, 'created', 'pending', 'Invalid dual target', now());
        RAISE EXCEPTION 'Dual target was incorrectly accepted';
    EXCEPTION WHEN check_violation THEN
        GET STACKED DIAGNOSTICS violated_constraint = CONSTRAINT_NAME;
        IF violated_constraint IS DISTINCT FROM 'request_event_target_valid' THEN
            RAISE;
        END IF;
    END;
END
$smoke$;
SELECT 'PASS: disposable Preview storage creation/review/closure/check/rollback' AS smoke_result;
ROLLBACK;
-- Re-run preflight operational counts and postflight recorded_events; unchanged.
