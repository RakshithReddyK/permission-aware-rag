#!/bin/sh
# Bring the app up on a local kind cluster. Safe to re-run. Needs the development database
# (infra/dev-db.sh, loaded) as the source of the first copy of the data (ADR 006).
set -eu
cd "$(dirname "$0")/.."
K="kubectl --context kind-rag"
NODE=kindest/node:v1.34.11@sha256:44e222ee2132dab25ff87301682f89eb82c7880ea3a1bf543bfe9708fd08d67d

kind get clusters 2>/dev/null | grep -qx rag || kind create cluster --name rag --image "$NODE"
docker build -q -t rag:phase1 .
kind load docker-image rag:phase1 --name rag
python3 deploy/kube_secrets.py db
$K apply -k deploy
$K rollout status statefulset/postgres --timeout=300s

sql() { $K exec -i postgres-0 -- psql -U postgres -v ON_ERROR_STOP=1 -tA "$@"; }
# Assigned first: inside [ ], a failed query would just skip the restore.
passages=$(sql -c 'SELECT count(*) FROM chunks')
if [ "$passages" = 0 ]; then
    dump=$(mktemp)
    trap 'rm -f "$dump"' EXIT
    docker start rag-dev >/dev/null
    until docker exec rag-dev pg_isready -h 127.0.0.1 -U postgres -q; do sleep 1; done
    # To a file first, so a failed dump cannot restore half the data.
    docker exec rag-dev pg_dump -U postgres --data-only postgres >"$dump"
    sql -q --single-transaction <"$dump" >/dev/null
    echo "data restored from the development database"
fi
echo "documents, passages: $(sql -F ', ' -c 'SELECT (SELECT count(*) FROM documents), count(*) FROM chunks')"

if [ -z "$($K get secret api-keys --ignore-not-found -o name)" ]; then
    echo "Next: uv run --env-file .env python deploy/kube_secrets.py keys, then run this again."
    exit 0
fi

$K delete job ingest --ignore-not-found
$K apply -f deploy/job.yaml
echo "loading job running..."
until state=$($K get job ingest -o jsonpath='{.status.conditions[?(@.status=="True")].type}') &&
    [ -n "$state" ]; do sleep 5; done
$K logs job/ingest
case $state in *Fail*) echo "the loading job failed" >&2; exit 1 ;; esac

$K rollout restart deployment/api  # picks up a new image or new keys
$K rollout status deployment/api --timeout=180s
echo "Ready. In another terminal: kubectl --context kind-rag port-forward service/api 8000"
