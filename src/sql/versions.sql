CREATE TABLE IF NOT EXISTS public.mavra_versions (
    table_name text NOT NULL, shard integer NOT NULL, v bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (table_name, shard)
);
ALTER TABLE public.mavra_versions ADD COLUMN IF NOT EXISTS nonappend bigint NOT NULL DEFAULT 0;

ALTER TABLE public.mavra_versions ADD COLUMN IF NOT EXISTS last_row_tx xid8;

CREATE OR REPLACE FUNCTION public.mavra_bump() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    logical_name text := coalesce(TG_ARGV[0], TG_TABLE_NAME);
    bucket integer := pg_backend_pid() % coalesce(TG_ARGV[1]::integer, 16);
    row_tx xid8;
BEGIN
    IF TG_LEVEL = 'ROW' THEN
        -- Apply workers and partition routing expose rows. All rows in this transaction
        -- become visible together. Avoid writing a new counter tuple for each one.
        row_tx := pg_current_xact_id();
        IF EXISTS (SELECT FROM public.mavra_versions
                   WHERE table_name=logical_name AND shard=bucket AND last_row_tx=row_tx) THEN
            RETURN NULL;
        END IF;
    END IF;
    INSERT INTO public.mavra_versions AS m (table_name, shard, v, nonappend, last_row_tx)
    VALUES (logical_name, bucket, 1,
            CASE WHEN TG_OP = 'INSERT' AND TG_LEVEL = 'STATEMENT' THEN 0 ELSE 1 END, row_tx)
    ON CONFLICT (table_name, shard) DO UPDATE
        SET v = m.v + 1, nonappend = m.nonappend + excluded.nonappend,
            last_row_tx = coalesce(excluded.last_row_tx, m.last_row_tx);
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION public.mavra_bump() FROM PUBLIC;

-- A leaf TRUNCATE replaces its storage, and ATTACH / DETACH changes the set of
-- visible relations even without DML. Include both in the snapshot identity.
CREATE OR REPLACE VIEW public.mavra_version_state AS
WITH RECURSIVE counters AS (
    SELECT table_name, sum(v)::bigint AS v, sum(nonappend)::bigint AS nonappend
    FROM public.mavra_versions GROUP BY table_name
), tree(root, rel) AS (
    SELECT c.oid, c.oid FROM counters v JOIN pg_catalog.pg_class c
        ON c.relname = v.table_name AND c.relnamespace = 'public'::regnamespace
    UNION ALL
    SELECT root, inhrelid FROM tree JOIN pg_catalog.pg_inherits ON inhparent = rel
), shape AS (
    SELECT root, string_agg(concat_ws('/', c.oid, c.relfilenode, c.relrowsecurity, c.relforcerowsecurity, c.relispartition, tags.stamp, attrs.stamp), ',' ORDER BY rel) AS stamp,
           bool_and(CASE WHEN r.relkind = 'p' OR r.relispartition THEN tags.always_row
                         ELSE c.oid = root AND tags.origin_stmt AND tags.replica_row END
                    AND (c.oid <> root OR tags.truncate_stmt)) AS tracked
    FROM tree JOIN pg_catalog.pg_class c ON c.oid = rel JOIN pg_catalog.pg_class r ON r.oid = root
    CROSS JOIN LATERAL (
        SELECT string_agg(tgname || '/' || tgenabled::text || '/' || t.xmin::text, ',' ORDER BY tgname) AS stamp,
               count(*) FILTER (WHERE tgname = 'mavra_r_' || root AND tgenabled = 'A') = 1 AS always_row,
               count(*) FILTER (WHERE tgname = 'mavra_r_' || root AND tgenabled = 'R') = 1 AS replica_row,
               count(*) FILTER (WHERE tgname = 'mavra_bump' AND tgenabled = 'O') = 1 AS origin_stmt,
               count(*) FILTER (WHERE tgname = 'mavra_truncate' AND tgenabled = 'A') = 1 AS truncate_stmt
        FROM pg_catalog.pg_trigger t WHERE tgrelid = rel AND
            (tgname IN ('mavra_bump', 'mavra_truncate', 'mavra_append') OR tgname = 'mavra_r_' || root)
    ) tags
    CROSS JOIN LATERAL (
        SELECT string_agg(concat_ws('/', attnum, attname, atttypid, atttypmod, attcollation, attisdropped), ',' ORDER BY attnum) AS stamp
        FROM pg_catalog.pg_attribute WHERE attrelid = rel AND attnum > 0
    ) attrs
    GROUP BY root
)
SELECT v.table_name, v.v, v.nonappend, s.stamp, s.tracked
FROM shape s JOIN pg_catalog.pg_class c ON c.oid = s.root JOIN counters v ON v.table_name = c.relname;
