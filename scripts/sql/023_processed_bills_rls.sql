-- ============================================================================
-- Row level security on processed_bills
-- The app reads this table with the anon key. The monitors and triage write
-- with the service key, which bypasses RLS.
--
-- It starts only from a table with RLS off and no policies, or from the state
-- it leaves behind, so running it again is safe. Anything else stops it: turning
-- RLS on would bring other policies into force, and the public read policy
-- could show a role more rows than it saw before.
-- ============================================================================
-- Apply the policy and grant changes as one statement, even in autocommit.
DO $migration$
DECLARE
  seq regclass;
  dependent regclass;
  view_owner name;
  relations regclass[] := ARRAY['public.processed_bills'::regclass];
  -- Every table privilege but SELECT. Postgres 17 adds MAINTAIN.
  writes text := 'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER'
    || CASE WHEN current_setting('server_version_num')::int >= 170000 THEN ', MAINTAIN' ELSE '' END;
  still_open text;
  row_security text;
  policies text;
  own_policies CONSTANT text := concat_ws(E'\n',
    'Deny public delete on processed_bills: restrictive d to anon, authenticated using (false) check (none)',
    'Deny public insert on processed_bills: restrictive a to anon, authenticated using (none) check (false)',
    'Deny public update on processed_bills: restrictive w to anon, authenticated using (false) check (none)',
    'Public read processed_bills: permissive r to public using (true) check (none)',
    'Service write processed_bills: permissive * to service_role using (true) check (none)');
BEGIN
  SELECT CASE WHEN relforcerowsecurity THEN 'forced' WHEN relrowsecurity THEN 'on' ELSE 'off' END
    INTO row_security
  FROM pg_class WHERE oid = 'public.processed_bills'::regclass;

  IF row_security = 'off'
     AND NOT EXISTS (SELECT FROM pg_policy WHERE polrelid = 'public.processed_bills'::regclass) THEN
    ALTER TABLE public.processed_bills ENABLE ROW LEVEL SECURITY;

    CREATE POLICY "Public read processed_bills" ON public.processed_bills
      FOR SELECT USING (true);

    CREATE POLICY "Service write processed_bills" ON public.processed_bills
      FOR ALL TO service_role USING (true);

    -- These still deny writes to the API's reader roles if someone later adds
    -- both a permissive policy and a write grant.
    CREATE POLICY "Deny public insert on processed_bills" ON public.processed_bills
      AS RESTRICTIVE FOR INSERT TO anon, authenticated WITH CHECK (false);

    CREATE POLICY "Deny public update on processed_bills" ON public.processed_bills
      AS RESTRICTIVE FOR UPDATE TO anon, authenticated USING (false);

    CREATE POLICY "Deny public delete on processed_bills" ON public.processed_bills
      AS RESTRICTIVE FOR DELETE TO anon, authenticated USING (false);

    row_security := 'on';
  END IF;

  -- Whether this run created the policies or found them, they must be exactly
  -- these. Compare whole definitions, since a policy can share a name with one
  -- of these and do something else.
  SELECT coalesce(string_agg(format('%s: %s %s to %s using (%s) check (%s)',
      p.polname,
      CASE WHEN p.polpermissive THEN 'permissive' ELSE 'restrictive' END,
      p.polcmd,
      (SELECT string_agg(CASE WHEN r = 0 THEN 'public' ELSE quote_ident(pg_get_userbyid(r)) END, ', '
                         ORDER BY pg_get_userbyid(r)::text COLLATE "C")
       FROM unnest(p.polroles) AS r),
      coalesce(pg_get_expr(p.polqual, p.polrelid), 'none'),
      coalesce(pg_get_expr(p.polwithcheck, p.polrelid), 'none')),
    E'\n' ORDER BY p.polname COLLATE "C"), '')
    INTO policies
  FROM pg_policy AS p WHERE p.polrelid = 'public.processed_bills'::regclass;

  IF row_security <> 'on' OR policies <> own_policies THEN
    RAISE EXCEPTION 'processed_bills has row level security % and policies this migration did not expect: %',
        row_security, coalesce(nullif(policies, ''), 'none')
      USING HINT = 'It starts from row level security off and no policies, or from exactly the policies it creates. Work out who relies on what is there before changing it.';
  END IF;

  -- RLS doesn't cover TRUNCATE. Revoking a table privilege also revokes it on
  -- each column. Leave SELECT alone: a view's owner may read through PUBLIC.
  EXECUTE format('REVOKE %s ON public.processed_bills FROM PUBLIC, anon, authenticated', writes);
  GRANT SELECT ON public.processed_bills TO anon, authenticated;
  GRANT SELECT, INSERT, UPDATE, DELETE ON public.processed_bills TO service_role;

  -- A sequence the table doesn't own may number another table's rows. Leave
  -- SELECT alone here too: it can't move the sequence, and a view may read it.
  -- USAGE alone also shows the last value, so stop if that is all a role has.
  FOR seq IN
    SELECT d.objid::regclass
    FROM pg_depend AS d
    JOIN pg_class AS s ON s.oid = d.objid AND s.relkind = 'S'
    WHERE d.classid = 'pg_class'::regclass
      AND d.refclassid = 'pg_class'::regclass
      AND d.refobjid = 'public.processed_bills'::regclass
      AND d.deptype IN ('a', 'i')
  LOOP
    IF EXISTS (
      SELECT FROM (VALUES ('public'::name), ('anon'), ('authenticated')) AS readers(reader)
      WHERE has_sequence_privilege(reader, seq, 'USAGE')
        AND NOT has_sequence_privilege(reader, seq, 'SELECT')
    ) THEN
      RAISE EXCEPTION 'revoking USAGE on % would stop a role reading it', seq
        USING HINT = 'Grant SELECT on the sequence to every role that holds only USAGE, then run this migration again.';
    END IF;

    EXECUTE format('REVOKE USAGE, UPDATE ON SEQUENCE %s FROM PUBLIC, anon, authenticated', seq);
    EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE %s TO service_role', seq);
    relations := relations || seq;
  END LOOP;

  -- Ordinary views can write with their owner's privileges, so take the same
  -- privileges off direct and nested views. New or recreated views receive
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
    -- With SELECT but no grant options, REVOKE can warn and leave grants
    -- intact. Require the owner's privileges before changing a view. Stopping
    -- undoes the whole block.
    SELECT pg_get_userbyid(v.relowner) INTO view_owner
    FROM pg_class AS v
    WHERE v.oid = dependent AND NOT pg_has_role(current_user, v.relowner, 'USAGE');
    IF FOUND THEN
      RAISE EXCEPTION 'view % belongs to %, which % can''t act for', dependent, view_owner, current_user
        USING HINT = 'Change the view''s owner, or run this migration as a role that can act for it.';
    END IF;

    EXECUTE format('REVOKE %s ON %s FROM PUBLIC, anon, authenticated', writes, dependent);
    relations := relations || dependent;
  END LOOP;

  -- REVOKE leaves grants that another role made with a grant option. Stop if a
  -- reader role still holds any of these privileges, by any route.
  SELECT string_agg(format('%s on %s', reader, c.oid::regclass), ', ' ORDER BY reader, c.oid)
    INTO still_open
  FROM pg_class AS c, (VALUES ('anon'::name), ('authenticated')) AS readers(reader)
  WHERE c.oid = ANY (relations)
    AND CASE c.relkind
      WHEN 'S' THEN has_sequence_privilege(reader, c.oid, 'USAGE, UPDATE')
      ELSE has_table_privilege(reader, c.oid, writes)
        OR has_any_column_privilege(reader, c.oid, 'INSERT, UPDATE, REFERENCES')
    END;
  IF still_open IS NOT NULL THEN
    RAISE EXCEPTION 'write access remains: %', still_open
      USING HINT = 'Another role granted it, or the reader inherits it from a role it belongs to. Remove that grant or membership, then run this migration again.';
  END IF;
END
$migration$;
