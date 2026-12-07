#!/bin/sh
set -eu
umask 077
if [ -e .env ]; then
  printf '%s\n' 'config_exists: .env already exists. Edit it locally to change settings.' >&2
  exit 1
fi
temporary=$(mktemp .env.setup.XXXXXX)
trap 'rm -f "$temporary"' EXIT HUP INT TERM
while IFS= read -r line || [ -n "$line" ]; do
  case "$line" in
    MR_APPROVER_TOKEN=|MR_CSRF_SECRET=|MR_*_PASSWORD=)
      secret=$(openssl rand -hex 32)
      printf '%s%s\n' "$line" "$secret"
      if [ "$line" = "MR_APPROVER_TOKEN=" ]; then approver=$secret; fi
      ;;
    *) printf '%s\n' "$line" ;;
  esac
done < .env.example > "$temporary"
ln "$temporary" .env
printf '%s\n' 'Created .env with local credentials. No model key is needed for make rehearse.'
if [ -t 1 ]; then printf 'Approver token %s\n' "$approver"; fi

