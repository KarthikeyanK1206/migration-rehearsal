CREATE TABLE public.orders (
    id bigint PRIMARY KEY,
    reference text,
    status text NOT NULL DEFAULT 'new'
);
INSERT INTO public.orders (id, reference)
SELECT id, ' ORDER-' || id::text || ' '
FROM generate_series(1, :fixture_rows::int) AS id;
COMMENT ON COLUMN public.orders.reference IS 'External reference recorded by the writer.';

