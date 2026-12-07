#!/bin/bash
set -euo pipefail
manager=(psql -X -U postgres -d postgres -v ON_ERROR_STOP=1 -Atq)
server_version=$("${manager[@]}" -c 'SHOW server_version')
[[ "${server_version%%.*}" == 18 ]] || { echo "G0 expected PostgreSQL 18, got $server_version" >&2; exit 1; }
"${manager[@]}" -c 'CREATE DATABASE mr_premise'
probe=(psql -X -U postgres -d mr_premise -v ON_ERROR_STOP=1 -Atq)
"${probe[@]}" <<'SQL'
CREATE TABLE orders(id bigint PRIMARY KEY, reference text, normalized_reference text);
INSERT INTO orders SELECT i, ' ORDER-' || i || ' ', NULL FROM generate_series(1, 50000) i;
ALTER TABLE orders ADD CONSTRAINT reference_nn CHECK (normalized_reference IS NOT NULL) NOT VALID;
DO $$
BEGIN
    BEGIN
        INSERT INTO orders(id, reference) VALUES (50001, 'test');
        RAISE EXCEPTION 'G0(a): expected SQLSTATE 23514';
    EXCEPTION WHEN check_violation THEN
        RAISE NOTICE 'G0(a) SQLSTATE %', SQLSTATE;
    END;
    BEGIN
        ALTER TABLE orders ALTER COLUMN normalized_reference SET NOT NULL;
        RAISE EXCEPTION 'G0(b): expected SQLSTATE 23502';
    EXCEPTION WHEN not_null_violation THEN
        RAISE NOTICE 'G0(b) SQLSTATE %', SQLSTATE;
    END;
END $$;
SQL
"${probe[@]}" -c "BEGIN; LOCK TABLE orders IN ACCESS EXCLUSIVE MODE; SELECT pg_sleep(10);" >/dev/null 2>&1 &
holder=$!
for _ in {1..50}; do
  locks=$("${probe[@]}" -c "SELECT count(*) FROM pg_locks WHERE relation = 'orders'::regclass AND mode='AccessExclusiveLock' AND granted")
  [[ "$locks" == 1 ]] && break
  sleep 0.1
done
[[ "$locks" == 1 ]] || { echo "G0(c) could not establish held lock" >&2; exit 1; }
"${probe[@]}" <<'SQL'
SET lock_timeout = '200ms';
DO $$
BEGIN
    BEGIN
        ALTER TABLE orders ADD COLUMN premise_lock_test int;
        RAISE EXCEPTION 'G0(c): expected SQLSTATE 55P03';
    EXCEPTION WHEN lock_not_available THEN
        RAISE NOTICE 'G0(c) SQLSTATE %', SQLSTATE;
    END;
END $$;
SQL
kill "$holder" 2>/dev/null || true
wait "$holder" 2>/dev/null || true
"${manager[@]}" -c "SELECT pg_terminate_backend(pid,5000) FROM pg_stat_activity WHERE datname = 'mr_premise'" >/dev/null
start=$(date +%s%N)
"${manager[@]}" -c 'CREATE DATABASE mr_premise_copy TEMPLATE mr_premise'
ms=$(( ($(date +%s%N) - start) / 1000000 ))
rows=$(psql -X -U postgres -d mr_premise_copy -v ON_ERROR_STOP=1 -Atq -c 'SELECT count(*) FROM orders')
[[ "$rows" == 50000 ]] || { echo "G0(d) unexpected row count $rows" >&2; exit 1; }
echo "G0(d) template copy succeeded in ${ms} ms with $rows rows"
echo "G0 passed on PostgreSQL $server_version at $(date -u +%FT%TZ)"

