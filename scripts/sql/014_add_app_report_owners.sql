-- The owner of each bill's saved App v3 report (docs/APP_V3_BILL_CONTRACT.md,
-- section 4). Written by scripts/score_via_api.py --write. Safe to run more
-- than once.
--
-- The saved report is created signed out, under a PolicyEngine-Unauthenticated-
-- User UUID. API v1 takes that UUID as the owner's only credential: anyone who
-- has it can rename the saved report, point it at other numbers, delete it, or
-- sign in and keep it. So each bill's owner is random, made once, and kept only
-- here. This table is closed to the app's anon and authenticated roles; only
-- the service key reads or writes it. Never copy an owner into a public table,
-- the repository, a PR or a log.
--
-- When the API's ownerless saved reports arrive, each owner is used once more,
-- to delete the bill's temporary saved report, and this table can be dropped.

CREATE TABLE IF NOT EXISTS public.app_report_owners (
    reform_id   TEXT PRIMARY KEY,                     -- research.id; no foreign key, so an owner outlives its research row until its report is deleted
    owner_uuid  UUID NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE public.app_report_owners ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Service only app_report_owners" ON public.app_report_owners;
CREATE POLICY "Service only app_report_owners" ON public.app_report_owners
    FOR ALL TO service_role USING (true) WITH CHECK (true);

-- No policy for anon or authenticated, so they see no rows; revoking the
-- grants as well closes the table even if a permissive policy is added later.
REVOKE ALL ON public.app_report_owners FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.app_report_owners TO service_role;

COMMENT ON TABLE public.app_report_owners IS
    'Private: the PolicyEngine-Unauthenticated-User UUID that owns each bill''s saved App v3 report. Service role only; never copy elsewhere.';
