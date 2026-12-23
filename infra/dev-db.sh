#!/bin/sh
# Local development database that keeps its data between runs. Localhost only and
# passwordless: it holds public documents and synthetic users.
set -eu
cd "$(dirname "$0")"
if ! docker start rag-dev >/dev/null 2>&1; then
    docker run -d --name rag-dev -e POSTGRES_HOST_AUTH_METHOD=trust \
        -p 127.0.0.1:5434:5432 -v rag-dev-data:/var/lib/postgresql \
        pgvector/pgvector:0.8.7-pg18 >/dev/null
fi
for _ in $(seq 1 60); do
    docker exec rag-dev pg_isready -h 127.0.0.1 -U postgres -q && break
    sleep 1
done
if [ -z "$(docker exec rag-dev psql -h 127.0.0.1 -U postgres -tAc "SELECT to_regclass('public.chunks')")" ]; then
    docker exec -i rag-dev psql -h 127.0.0.1 -U postgres -q < sql/001_init.sql
fi
echo "Database ready on 127.0.0.1:5434"
