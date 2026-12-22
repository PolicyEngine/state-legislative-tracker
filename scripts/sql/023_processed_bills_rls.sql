-- ============================================================================
-- Row level security on processed_bills
-- The app reads this table with the anon key. The monitors and triage write
-- with the service key, which bypasses RLS. Safe to run more than once.
-- ============================================================================
-- Apply the policy and grant changes as one statement, even in autocommit.
DO $migration$
DECLARE
  seq regclass;
  dependent regclass;
  view_owner name;
  read_grants text[];
  read_grant text;
  relations regclass[] := ARRAY['public.processed_bills'::regclass];
  still_open text;
BEGIN
  ALTER TABLE public.processed_bills ENABLE ROW LEVEL SECURITY;

  DROP POLICY IF EXISTS "Public read processed_bills" ON public.processed_bills;
  CREATE POLICY "Public read processed_bills" ON public.processed_bills
    FOR SELECT USING (true);

  DROP POLICY IF EXISTS "Service write processed_bills" ON public.processed_bills;
  CREATE POLICY "Service write processed_bills" ON public.processed_bills
    FOR ALL TO service_role USING (true);

  -- Keep other policies in place. These restrictions still deny writes to
  -- the API's reader roles if a permissive policy and a write grant coexist.
  DROP POLICY IF EXISTS "Deny public insert on processed_bills" ON public.processed_bills;
  CREATE POLICY "Deny public insert on processed_bills" ON public.processed_bills
    AS RESTRICTIVE FOR INSERT TO anon, authenticated WITH CHECK (false);

  DROP POLICY IF EXISTS "Deny public update on processed_bills" ON public.processed_bills;
  CREATE POLICY "Deny public update on processed_bills" ON public.processed_bills
    AS RESTRICTIVE FOR UPDATE TO anon, authenticated USING (false);

  DROP POLICY IF EXISTS "Deny public delete on processed_bills" ON public.processed_bills;
  CREATE POLICY "Deny public delete on processed_bills" ON public.processed_bills
    AS RESTRICTIVE FOR DELETE TO anon, authenticated USING (false);

  -- RLS doesn't cover TRUNCATE. REVOKE ALL also covers corresponding column
  -- grants and privileges newer Postgres versions add (17's MAINTAIN).
  REVOKE ALL ON public.processed_bills FROM PUBLIC, anon, authenticated;
  GRANT SELECT ON public.processed_bills TO anon, authenticated;
  GRANT SELECT, INSERT, UPDATE, DELETE ON public.processed_bills TO service_role;

  -- A sequence the table doesn't own may number another table's rows.
  FOR seq IN
    SELECT d.objid::regclass
    FROM pg_depend AS d
    JOIN pg_class AS s ON s.oid = d.objid AND s.relkind = 'S'
    WHERE d.classid = 'pg_class'::regclass
      AND d.refclassid = 'pg_class'::regclass
      AND d.refobjid = 'public.processed_bills'::regclass
      AND d.deptype IN ('a', 'i')
  LOOP
    EXECUTE format('REVOKE ALL ON SEQUENCE %s FROM PUBLIC, anon, authenticated', seq);
    EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE %s TO service_role', seq);
    relations := relations || seq;
  END LOOP;

  -- Ordinary views can write with their owner's privileges. Remove the API
  -- reader roles' write grants on direct and nested views, and retain their
  -- and service_role's existing read access. New or recreated views receive
  -- their creator's default privileges, so run this migration again then.
  FOR dependent IN
    WITH RECURSIVE dependents AS (
      SELECT r.ev_class AS oid
      FROM pg_depend AS d
      JOIN pg_rewrite AS r ON r.oid = d.objid
      JOIN pg_class AS v ON v.oid = r.ev_class AND v.relkind = 'v'
      WHERE d.classid = 'pg_rewrite'::regclass
        AND d.refclassid = 'pg_class'::regclass
        AND d.refobjid = 'public.processed_bills'::regclass
      UNION
      SELECT r.ev_class
      FROM dependents AS p
      JOIN pg_depend AS d ON d.refobjid = p.oid
      JOIN pg_rewrite AS r ON r.oid = d.objid
      JOIN pg_class AS v ON v.oid = r.ev_class AND v.relkind = 'v'
      WHERE d.classid = 'pg_rewrite'::regclass
        AND d.refclassid = 'pg_class'::regclass
    )
    SELECT oid::regclass FROM dependents
  LOOP
    -- REVOKE changes nothing on a view whose owner this role can't act for, and
    -- it may only warn. Stop, which undoes the whole block.
    SELECT pg_get_userbyid(v.relowner) INTO view_owner
    FROM pg_class AS v
    WHERE v.oid = dependent AND NOT pg_has_role(current_user, v.relowner, 'USAGE');
    IF FOUND THEN
      RAISE EXCEPTION 'view % belongs to %, which % can''t act for', dependent, view_owner, current_user
        USING HINT = 'Change the view''s owner, or run this migration as a role that can act for it.';
    END IF;

    -- Capture SELECT before revoking it, including access via PUBLIC and
    -- access limited to specific columns.
    SELECT array_agg(format('GRANT SELECT%s ON %s TO %I', columns, dependent, reader))
      INTO read_grants
    FROM (
      SELECT reader, CASE
        WHEN has_table_privilege(reader, dependent::oid, 'SELECT') THEN ''
        ELSE (
          SELECT ' (' || string_agg(quote_ident(a.attname), ', ' ORDER BY a.attnum) || ')'
          FROM pg_attribute AS a
          WHERE a.attrelid = dependent AND a.attnum > 0 AND NOT a.attisdropped
            AND has_column_privilege(reader, dependent::oid, a.attnum, 'SELECT')
        )
      END AS columns
      FROM (VALUES ('anon'::name), ('authenticated'), ('service_role')) AS readers(reader)
    ) AS reads
    WHERE columns IS NOT NULL;

    EXECUTE format('REVOKE ALL ON %s FROM PUBLIC, anon, authenticated', dependent);
    FOREACH read_grant IN ARRAY coalesce(read_grants, ARRAY[]::text[]) LOOP
      EXECUTE read_grant;
    END LOOP;
    relations := relations || dependent;
  END LOOP;

  -- REVOKE takes away the owner's grants, not those another role made with a
  -- grant option. Stop if a reader role can still write anything above.
  SELECT string_agg(format('%s on %s', reader, c.oid::regclass), ', ' ORDER BY reader, c.oid)
    INTO still_open
  FROM pg_class AS c, (VALUES ('anon'::name), ('authenticated')) AS readers(reader)
  WHERE c.oid = ANY (relations)
    AND CASE c.relkind
      WHEN 'S' THEN has_sequence_privilege(reader, c.oid, 'USAGE, UPDATE')
      ELSE has_table_privilege(reader, c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')
        OR has_any_column_privilege(reader, c.oid, 'INSERT, UPDATE')
    END;
  IF still_open IS NOT NULL THEN
    RAISE EXCEPTION 'write access remains: %', still_open
      USING HINT = 'Another role granted it. Revoke it as that role, then run this migration again.';
  END IF;
END
$migration$;
