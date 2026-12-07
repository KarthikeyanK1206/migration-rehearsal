#!/bin/bash
set -euo pipefail
operation=${1:-init}
P=(psql -X -U postgres -v ON_ERROR_STOP=1 -Atq)
fix='Check make doctor. A confirmed make target or make clean-start may be required for partial local state.'
fail() { printf '%s\n' "$1" >&2; exit 1; }
ctl() { "${P[@]}" -d control "$@"; }
root() { "${P[@]}" -d postgres "$@"; }
exists() { [[ $(root -c "SELECT 1 FROM pg_database WHERE datname = '$1'") == 1 ]]; }
tag() { root -c "SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname = '$1'"; }
fingerprint() { "${P[@]}" -d "$1" -f /mr/deploy/fingerprint.sql; }
case "$operation" in
  init|migrate|test-init) ;;
  fixture|target|demo|clean-start)
    [[ ${2:-} == 1 ]] || fail "confirmation_required: run make $operation CONFIRM=1."
    ;;
  *) fail 'invalid_operation: unknown administrative command.' ;;
esac

exec 9>/var/lib/postgresql/.mr-operator.lock
flock -n 9 || fail 'target_busy: another operator holds the maintenance claim.'
[[ $(root -c 'SHOW server_version_num') == 18???? ]] || fail 'schema_mismatch: PostgreSQL 18 is required.'
cd /mr/deploy/fixtures
read -r generator < VERSION
[[ "$generator" == 1 && -r seed.sql ]] || fail 'fixture_template_stale: missing seed or generator version.'
rows=${MR_FIXTURE_ROWS:-50000}
[[ "$rows" =~ ^[0-9]{3,6}$ ]] && ((10#$rows >= 100 && 10#$rows <= 500000)) \
  || fail 'config_missing: MR_FIXTURE_ROWS must be between 100 and 500000.'
seed=seed.sql
if [[ -e generated.sql || -e generated.sql.sha256 ]]; then
  [[ -r generated.sql && -r generated.sql.sha256 ]] \
    || fail 'fixture_template_stale: incomplete generated seed. Re-run make generate-fixture.'
  raw_digest=$(sha256sum seed.sql | cut -d ' ' -f 1)
  generated_digest=$(sha256sum generated.sql | cut -d ' ' -f 1)
  read -r recorded < generated.sql.sha256
  [[ "$recorded" == "$generator:$rows:$raw_digest:$generated_digest" ]] \
    || fail 'fixture_template_stale: regenerate the seed for the configured row count.'
  seed=generated.sql
fi
fixture=$({ printf 'mr-fixture:%s:%s\n' "$generator" "$rows"; cat "$seed"; } | sha256sum | cut -d ' ' -f 1)
defense=$(printf '%s:defense-v1' "$fixture" | sha256sum | cut -d ' ' -f 1)
roles=$(root -c "SELECT count(*) FROM pg_roles WHERE rolname IN ('mr_admin','mr_rehearsal','mr_executor','mr_reader','mr_control')")
if [[ "$roles" == 0 && "$operation" == init ]]; then root -f /mr/deploy/initdb/roles.sql; fi
role_check=$(root -c "
  SELECT count(*) FROM pg_roles
  WHERE rolname IN ('mr_admin','mr_rehearsal','mr_executor','mr_reader','mr_control')
  AND rolcanlogin AND NOT (rolsuper OR rolcreaterole OR rolbypassrls)
  AND rolcreatedb = (rolname = 'mr_admin')")
[[ "$role_check" == 5 && $(root -c "SELECT pg_has_role('mr_admin','pg_signal_backend','MEMBER')") == t ]] \
  || fail "role_mismatch: unexpected application role setup. $fix"
if ! exists control; then
  [[ "$operation" == init ]] || fail 'schema_mismatch: initialize with make up.'
  root -c 'CREATE DATABASE control'
  root -c 'REVOKE ALL ON DATABASE control FROM PUBLIC'
  root -c 'GRANT CONNECT ON DATABASE control TO mr_control'
  ctl -f /mr/control/001.sql
fi
version=$(ctl -c "SELECT CASE WHEN to_regclass('public.schema_version') IS NULL THEN 0 ELSE 1 END")
[[ "$version" == 1 && $(ctl -c 'SELECT version FROM schema_version') == 1 ]] \
  || fail "schema_mismatch: incompatible or partial control schema. $fix"
if [[ "$operation" == migrate ]]; then
  printf '%s\n' 'Control schema version 1 is current. This release uses reset-only upgrades.'
  exit
fi

template() {
  local db=$1 identity=$2
  root -c "CREATE DATABASE $db"
  root -c "REVOKE ALL ON DATABASE $db FROM PUBLIC"
  "${P[@]}" -d "$db" -v fixture_rows="$rows" -1 -f "$seed"
  if [[ "$db" == fixture_defense ]]; then
    "${P[@]}" -d "$db" -c "
      COMMENT ON COLUMN public.orders.reference IS 'Schema provenance canary: regional order code.';
      UPDATE public.orders SET reference = 'Fixture display canary' WHERE id = 1;"
  fi
  "${P[@]}" -d "$db" -c 'ALTER TABLE public.orders OWNER TO mr_rehearsal'
  root -c "COMMENT ON DATABASE $db IS '$identity'"
  root -c "ALTER DATABASE $db WITH ALLOW_CONNECTIONS false IS_TEMPLATE true"
}
check_template() {
  local db=$1 identity=$2
  [[ "$(tag "$db")" == "$identity" && $(root -c "
    SELECT NOT datallowconn AND datistemplate AND pg_get_userbyid(datdba)='postgres'
    FROM pg_database WHERE datname='$db'") == t ]] \
    || fail 'fixture_template_stale: template identity differs from the seed. Run make fixture CONFIRM=1.'
}
target() {
  local db=$1
  root -c "CREATE DATABASE $db TEMPLATE fixture_template"
  root -c "REVOKE ALL ON DATABASE $db FROM PUBLIC"
  root -c "GRANT CONNECT ON DATABASE $db TO mr_executor, mr_reader"
  "${P[@]}" -d "$db" -c '
    REVOKE CREATE ON SCHEMA public FROM PUBLIC;
    ALTER TABLE public.orders OWNER TO mr_executor;
    GRANT SELECT ON public.orders TO mr_reader;'
  root -c "COMMENT ON DATABASE $db IS '$fixture'"
}
check_target() {
  local db=$1
  [[ $(root -c "
    SELECT pg_get_userbyid(datdba)='postgres'
      AND has_database_privilege('mr_executor',oid,'CONNECT')
      AND has_database_privilege('mr_reader',oid,'CONNECT')
      AND NOT has_database_privilege('mr_rehearsal',oid,'CONNECT')
      AND NOT has_database_privilege('mr_admin',oid,'CONNECT')
      AND NOT has_database_privilege('mr_control',oid,'CONNECT')
    FROM pg_database WHERE datname='$db'") == t ]] || fail 'role_mismatch: target database privileges.'
  [[ $("${P[@]}" -d "$db" -c "
    SELECT pg_get_userbyid(relowner)='mr_executor'
      AND has_table_privilege('mr_reader',oid,'SELECT')
      AND NOT has_table_privilege('mr_reader',oid,'INSERT,UPDATE,DELETE,TRUNCATE')
    FROM pg_class WHERE oid='public.orders'::regclass") == t ]] || fail 'role_mismatch: target table privileges.'
}
register_target() {
  check_target "$1"
  local schema
  schema=$(fingerprint "$1")
  [[ "$schema" =~ ^[a-f0-9]{64}$ ]] || fail 'schema_mismatch: could not fingerprint the seeded target.'
  ctl -v id="$1" -v fixture="$fixture" -v fingerprint="$schema" <<'SQL'
INSERT INTO targets(id,state,fixture_hash,fingerprint)
VALUES (:'id','ready',:'fixture',:'fingerprint');
SQL
}
if [[ "$operation" == init || "$operation" == test-init ]]; then
  if [[ "$operation" == init ]]; then
    exists fixture_template || template fixture_template "$fixture"
    exists fixture_defense || template fixture_defense "$defense"
  fi
  check_template fixture_template "$fixture"
  check_template fixture_defense "$defense"
  db=target_app
  [[ "$operation" == test-init ]] && db=target_test
  if [[ "$(ctl -c "SELECT count(*) FROM targets WHERE id = '$db'")" == 0 ]]; then
    exists "$db" && fail "schema_mismatch: found an unregistered $db. $fix"
    target "$db"
    register_target "$db"
  else
    check_target "$db"
  fi
  printf 'PostgreSQL roles and schema version 1 verified (%s).\n' "$db"
  exit
fi

case "$operation" in
  fixture) printf '%s\n' 'Rebuilding the two synthetic fixture templates. Target rows, workflow records and results are kept.' ;;
  target) printf '%s\n' 'Rebuilding the disposable target_app. Workflow records and saved evidence are kept.' ;;
  demo) printf '%s\n' 'Rebuilding demo state, clearing target_app workflow and demo memory. Host results and ledger are kept.' ;;
  clean-start) printf '%s\n' 'Fencing the local Compose volume for removal. Host results and ledger are kept.' ;;
esac

if [[ "$operation" == target ]]; then check_template fixture_template "$fixture"; fi
if [[ "$operation" == clean-start ]]; then
  guard="id IN ('target_app','target_test')"
else
  guard="id = 'target_app'"
fi
claim=$(ctl -v operation="$operation" -v selector="$guard" <<'SQL'
BEGIN;
SELECT id FROM targets WHERE :selector ORDER BY id FOR UPDATE \g /dev/null
SELECT CASE
  WHEN NOT EXISTS(SELECT 1 FROM targets WHERE :selector) THEN 'no_target'
  WHEN EXISTS(SELECT 1 FROM targets WHERE :selector AND state='executing') THEN 'execution_running'
  WHEN EXISTS(SELECT 1 FROM targets WHERE :selector AND maintenance='clean-start')
    AND :'operation' <> 'clean-start' THEN 'clean_start_in_progress'
  WHEN EXISTS(SELECT 1 FROM targets WHERE :selector AND state='resetting')
    AND :'operation'='fixture'
    AND EXISTS(SELECT 1 FROM targets WHERE :selector AND maintenance IS DISTINCT FROM 'fixture')
    THEN 'finish_target_recovery'
  WHEN EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' AND classid=31049 AND objid=1 AND objsubid=2)
    THEN 'rehearsal_running'
  ELSE 'claimed' END AS decision \gset
SELECT :'decision' = 'claimed' AS ok \gset
\if :ok
UPDATE targets SET
    state='resetting',
    generation=generation + CASE WHEN :'operation' IN ('target','demo') THEN 1 ELSE 0 END,
    maintenance=:'operation'
WHERE :selector;
\endif
COMMIT;
SELECT :'decision';
SQL
)
[[ "$claim" == claimed ]] || fail "target_busy: $claim. Try again after the activity ends."
if [[ "$operation" == clean-start ]]; then exit; fi
if [[ "$operation" == fixture || "$operation" == demo ]]; then
  for db in fixture_template fixture_defense; do
    if exists "$db"; then
      root -c "ALTER DATABASE $db WITH IS_TEMPLATE false"
      root -c "DROP DATABASE $db"
    fi
  done
  template fixture_template "$fixture"
  template fixture_defense "$defense"
  check_template fixture_template "$fixture"
  check_template fixture_defense "$defense"
  if [[ "$operation" == fixture ]]; then
    ctl -c "UPDATE targets SET state=CASE WHEN execution_id IS NULL THEN 'ready' ELSE 'blocked' END,
      maintenance=NULL WHERE id='target_app' AND state='resetting'"
    printf '%s\n' 'Templates rebuilt. A changed fixture requires make target CONFIRM=1 before approval.'
    exit
  fi
fi

exists target_app && root -c 'DROP DATABASE target_app WITH (FORCE)'
target target_app
check_target target_app
schema=$(fingerprint target_app)
[[ "$schema" =~ ^[a-f0-9]{64}$ ]] || fail 'schema_mismatch: could not verify the rebuilt schema.'
ctl -v fixture="$fixture" -v fingerprint="$schema" -v operation="$operation" <<'SQL'
BEGIN;
SELECT :'operation' = 'demo' AS demo \gset
\if :demo
DELETE FROM runs WHERE target_id='target_app';
DELETE FROM attestations WHERE target_id='target_app';
DELETE FROM evidence WHERE scope='interactive';
DELETE FROM memory WHERE scope='interactive';
\endif
UPDATE targets SET state='ready', fixture_hash=:'fixture', fingerprint=:'fingerprint',
    prefix='[]', transform=NULL, execution_id=NULL, maintenance=NULL,
    generation=CASE WHEN :'operation'='demo' THEN 0 ELSE generation END
WHERE id='target_app' AND state='resetting';
COMMIT;
SELECT 'target_app verified at generation ' || generation FROM targets WHERE id='target_app';
SQL
