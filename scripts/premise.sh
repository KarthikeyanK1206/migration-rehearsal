#!/bin/bash
set -euo pipefail
image=postgres:18.7-trixie@sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328
name="mr-g0-$$"
docker run --rm -d --network none --name "$name" -e POSTGRES_HOST_AUTH_METHOD=trust \
  -v "$PWD/deploy/premise.sh:/premise.sh:ro" "$image" >/dev/null
trap 'docker stop "$name" >/dev/null 2>&1 || true' EXIT
for _ in {1..100}; do
  docker exec "$name" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1 && break
  sleep 0.2
done
mkdir -p evals/results/premise_checks
{ printf 'Image %s\n' "$image"; docker exec "$name" bash /premise.sh; } \
  2>&1 | tee evals/results/premise_checks/g0.log

