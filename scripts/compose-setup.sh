#!/bin/sh
# Run by the "setup" service of docker-compose.yml: put the labtrack-db schema and the small seed into the
# database, then stop. Safe to run again: the migrations skip what was applied, and the seed refuses to
# run twice on the same data (which is what we want here: the data stays as it is).
set -eu

pip install --quiet --no-cache-dir "psycopg[binary]"

python -m labtrack migrate

if python -m labtrack seed --scale small; then
    echo "setup: the database has the schema and the small seed"
elif python -m labtrack counts | grep -q "participant"; then
    echo "setup: the database already had data; left as it is"
else
    echo "setup: the seed failed" >&2
    exit 1
fi
