SELECT encode(sha256(convert_to(jsonb_build_object(
    'columns', COALESCE((
        SELECT jsonb_agg(jsonb_build_array(a.attname, format_type(a.atttypid, a.atttypmod),
            a.attnotnull, pg_get_expr(d.adbin, d.adrelid)) ORDER BY a.attnum)
        FROM pg_attribute a LEFT JOIN pg_attrdef d ON (a.attrelid, a.attnum) = (d.adrelid, d.adnum)
        WHERE a.attrelid = 'public.orders'::regclass AND a.attnum > 0 AND NOT a.attisdropped
    ), '[]'::jsonb),
    'constraints', COALESCE((
        SELECT jsonb_agg(jsonb_build_array(c.conname, pg_get_constraintdef(c.oid), c.convalidated)
            ORDER BY c.conname)
        FROM pg_constraint c WHERE c.conrelid = 'public.orders'::regclass
    ), '[]'::jsonb)
)::text, 'UTF8')), 'hex') AS fingerprint
