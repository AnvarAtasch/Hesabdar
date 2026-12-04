-- A fingerprint of the whole ledger database: identical output on two databases means the
-- same rows (every column), the same sequence positions, the same table and column
-- definitions (types, NOT NULL, defaults) and the same protections, switched on.
-- Used by restore_check.sh --exact and when moving servers (run on both, then diff).
-- Privileges (GRANTs) are deliberately not included: restore_check restores without them.
\set ON_ERROR_STOP on
SET TimeZone = 'UTC';
SET DateStyle = 'ISO, YMD';
SET IntervalStyle = 'postgres';
\pset footer off

-- Every sequence's exact state (value and is_called), read from the sequence itself:
-- pg_sequences shows no value for one that was set (setval ..., false) but not used yet.
WITH seq AS (
  SELECT s.sequencename AS name,
         (xpath('/row/v/text()', query_to_xml(format(
            'SELECT last_value::text || '' '' || is_called::text AS v FROM %I.%I',
            s.schemaname, s.sequencename), false, true, '')))[1]::text AS state
  FROM pg_sequences s WHERE s.schemaname = 'public'
)
SELECT 'revision', string_agg(version_num, ',' ORDER BY version_num) FROM alembic_version
-- counts (readable) and a digest of every row and column (exact)
UNION ALL SELECT 'shops', count(*) || ' rows, md5 ' || coalesce(md5(string_agg(t::text, E'\n' ORDER BY t.id)), '-') FROM shops t
UNION ALL SELECT 'users', count(*) || ' rows, md5 ' || coalesce(md5(string_agg(t::text, E'\n' ORDER BY t.id)), '-') FROM users t
UNION ALL SELECT 'customers', count(*) || ' rows, md5 ' || coalesce(md5(string_agg(t::text, E'\n' ORDER BY t.id)), '-') FROM customers t
UNION ALL SELECT 'entries', count(*) || ' rows, md5 ' || coalesce(md5(string_agg(t::text, E'\n' ORDER BY t.id)), '-') FROM entries t
-- effective balance per customer (live debts - live payments): a second, independent view
UNION ALL SELECT 'balances_md5', coalesce(md5(string_agg(customer_id || ':' || bal, ',' ORDER BY customer_id)), '-')
  FROM (
    SELECT e.customer_id,
           sum(CASE e.kind WHEN 'debt' THEN e.amount_qepik ELSE -e.amount_qepik END) AS bal
    FROM entries e
    WHERE e.kind IN ('debt', 'payment')
      AND NOT EXISTS (SELECT 1 FROM entries r WHERE r.reverses_id = e.id)
    GROUP BY e.customer_id
  ) b
-- exact sequence positions (value/is_called), so new rows get the same ids after a move
UNION ALL SELECT 'sequences', coalesce(string_agg(name || '=' || replace(state, ' ', '/'),
                                                   ',' ORDER BY name), '-')
  FROM seq
UNION ALL SELECT 'entries_next_id_ok',
  (SELECT CASE WHEN coalesce(max(e.id), 0) < coalesce(
                    (SELECT split_part(state, ' ', 1)::bigint
                            + CASE WHEN split_part(state, ' ', 2) = 'true' THEN 1 ELSE 0 END
                     FROM seq WHERE name = 'entries_id_seq'), 1)
               THEN 'yes' ELSE 'NO' END FROM entries e)
-- tables and columns: what future writes will get (types, NOT NULL, defaults, identity)
UNION ALL SELECT 'tables_md5', md5(coalesce(string_agg(
    c.relname || ' kind=' || c.relkind::text || ' persistence=' || c.relpersistence::text ||
    ' rls=' || c.relrowsecurity || '/' || c.relforcerowsecurity, E'\n' ORDER BY c.relname), ''))
  FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v', 'm')
UNION ALL SELECT 'columns_md5', md5(coalesce(string_agg(
    c.relname || '.' || a.attname || ' ' || format_type(a.atttypid, a.atttypmod) ||
    CASE WHEN a.attnotnull THEN ' not null' ELSE '' END ||
    ' default=' || coalesce(pg_get_expr(d.adbin, d.adrelid), '-') ||
    ' identity=' || a.attidentity::text || ' generated=' || a.attgenerated::text,
    E'\n' ORDER BY c.relname, a.attnum), ''))
  FROM pg_attribute a
  JOIN pg_class c ON c.oid = a.attrelid
  LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
  WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')
    AND a.attnum > 0 AND NOT a.attisdropped
UNION ALL SELECT 'sequence_params_md5', md5(coalesce(string_agg(
    sequencename || ' ' || data_type::text || ' ' || start_value || ' ' || min_value || ' ' ||
    max_value || ' ' || increment_by || ' ' || cycle || ' ' || cache_size, E'\n' ORDER BY sequencename), ''))
  FROM pg_sequences WHERE schemaname = 'public'
-- protections: exact definitions AND whether each one is switched on
UNION ALL SELECT 'ledger_triggers', coalesce(string_agg(
    tgname || '=' || CASE WHEN tgenabled IN ('O', 'A') THEN 'on' ELSE 'OFF(' || tgenabled::text || ')' END,
    ',' ORDER BY tgname), '-')
  FROM pg_trigger WHERE tgrelid = 'entries'::regclass AND NOT tgisinternal
UNION ALL SELECT 'triggers_md5', md5(coalesce(string_agg(
    pg_get_triggerdef(tg.oid) || ' enabled=' || tg.tgenabled::text, E'\n' ORDER BY c.relname, tg.tgname), ''))
  FROM pg_trigger tg JOIN pg_class c ON c.oid = tg.tgrelid
  WHERE NOT tg.tgisinternal AND c.relnamespace = 'public'::regnamespace
UNION ALL SELECT 'functions_md5', md5(coalesce(string_agg(pg_get_functiondef(p.oid), E'\n' ORDER BY p.proname), ''))
  FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace
-- CHECK texts are normalised (casts, brackets, spaces removed): PostgreSQL re-prints an
-- IN-list on a varchar column differently after dump and restore, with the same meaning.
UNION ALL SELECT 'constraints_md5', md5(coalesce(string_agg(
    c.conrelid::regclass::text || ' ' || c.conname || ' ' ||
    CASE WHEN c.contype = 'c'
         THEN regexp_replace(pg_get_constraintdef(c.oid), '::(text|character varying)(\[\])?|[() ]', '', 'g')
         ELSE pg_get_constraintdef(c.oid) END, E'\n'
    ORDER BY c.conrelid::regclass::text, c.conname), ''))
  FROM pg_constraint c WHERE c.connamespace = 'public'::regnamespace
UNION ALL SELECT 'indexes_md5', md5(coalesce(string_agg(indexdef, E'\n' ORDER BY indexname), ''))
  FROM pg_indexes WHERE schemaname = 'public';
