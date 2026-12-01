CREATE SCHEMA IF NOT EXISTS mavra_delta;
CREATE TABLE IF NOT EXISTS mavra_delta.plans (fact oid PRIMARY KEY, namespace name NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS mavra_delta.checks (
    signature text PRIMARY KEY, fact oid NOT NULL REFERENCES mavra_delta.plans ON DELETE CASCADE, slot integer NOT NULL
);
CREATE TABLE IF NOT EXISTS mavra_delta.dependencies (
    fact oid NOT NULL REFERENCES mavra_delta.plans ON DELETE CASCADE, table_name text NOT NULL,
    append_only boolean NOT NULL, baseline bigint NOT NULL, stamp text NOT NULL, PRIMARY KEY (fact, table_name)
);

CREATE OR REPLACE FUNCTION mavra_delta.valid(plan oid) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT count(*) > 0 AND count(*) FILTER (WHERE v.tracked AND v.stamp = d.stamp AND
        d.baseline = CASE WHEN d.append_only THEN v.nonappend ELSE v.v END) = count(*)
    FROM mavra_delta.dependencies d LEFT JOIN public.mavra_version_state v USING (table_name)
    WHERE d.fact = plan
$$;

CREATE OR REPLACE FUNCTION mavra_delta.read_check(key text) RETURNS TABLE(a text, b text, c text)
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE ns name; slot integer;
BEGIN
    SELECT p.namespace, k.slot INTO ns, slot FROM mavra_delta.checks k
    JOIN mavra_delta.plans p USING (fact) WHERE k.signature = key AND mavra_delta.valid(k.fact);
    IF FOUND THEN
        RETURN QUERY EXECUTE format('select * from %I.check_%s', ns, slot);
    END IF;
EXCEPTION WHEN insufficient_privilege OR undefined_table OR invalid_schema_name THEN
    RETURN;  -- A retired or inaccessible summary falls back to the base-table check.
END $$;

-- The registry and private objects are removed together. RESTRICT preserves
-- external dependencies if an administrator attached any to the private schema.
CREATE OR REPLACE FUNCTION mavra_delta.retire(plan oid) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE ns name; rel regclass; slot integer; tables text;
BEGIN
    SELECT namespace INTO ns FROM mavra_delta.plans WHERE fact=plan;
    IF NOT FOUND THEN RETURN; END IF;
    SELECT c.oid::regclass INTO rel FROM pg_class c WHERE c.oid=plan;
    IF rel IS NOT NULL THEN
        EXECUTE format('drop trigger if exists mavra_append on %s', rel);
    END IF;
    FOR slot IN SELECT k.slot FROM mavra_delta.checks k WHERE k.fact=plan LOOP
        EXECUTE format('drop view %I.check_%s', ns, slot);
    END LOOP;
    EXECUTE format('drop function %I.capture()', ns);
    SELECT string_agg(format('%I.%I', ns, c.relname), ',') INTO tables FROM pg_class c
    WHERE c.relnamespace=ns::regnamespace AND c.relkind='r' AND
          (c.relname IN ('grain','row_image','totals','counts','dim_sizes') OR c.relname ~ '^(counts|values|bins|ranks|lookup)_[0-9]+$');
    EXECUTE 'drop table ' || tables;
    EXECUTE format('drop schema %I', ns);
    DELETE FROM mavra_delta.plans WHERE fact=plan;
END $$;
