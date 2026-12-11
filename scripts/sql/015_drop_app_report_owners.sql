-- Drop app_report_owners (014) once every bill's temporary user-report
-- association is replaced by a team report (docs/APP_V3_BILL_CONTRACT.md,
-- section 4). Apply after scripts/replace_temporary_reports.py --apply has
-- deleted every owner row. Safe to run more than once.
--
-- The table held the PolicyEngine-Unauthenticated-User UUID that owned each
-- bill's temporary association, the owner's only credential. Each bill's
-- report is now a team report, which API v1 holds for the tracker's own
-- server client, so no owner is kept anywhere. While a row remains, an owner
-- is still needed to delete that bill's temporary association, so this
-- refuses to drop the table and changes nothing.

DO $$
BEGIN
    IF to_regclass('public.app_report_owners') IS NULL THEN
        RETURN;
    END IF;
    IF EXISTS (SELECT 1 FROM public.app_report_owners) THEN
        RAISE EXCEPTION 'app_report_owners still has rows: run scripts/replace_temporary_reports.py --apply first';
    END IF;
    DROP TABLE public.app_report_owners;
END
$$;
