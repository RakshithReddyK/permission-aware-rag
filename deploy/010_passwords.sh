# Runs once, after 001_init.sql, when the database volume is empty. The entrypoint sources
# this file, so no "set" options here. The passwords are random hex (kube_secrets.py).
psql -v ON_ERROR_STOP=1 -U postgres -d postgres <<SQL
ALTER ROLE app PASSWORD '$APP_PASSWORD';
ALTER ROLE ingest PASSWORD '$INGEST_PASSWORD';
SQL
