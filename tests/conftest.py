"""A real, throwaway Postgres for the tests. Needs Docker; fails rather than skips without it."""

import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

IMAGE = "pgvector/pgvector:0.8.7-pg18"
SCHEMA = Path(__file__).parents[1] / "infra" / "sql" / "001_init.sql"


def docker(*args: str, stdin: str | None = None) -> str:
    done = subprocess.run(
        ["docker", *args], check=False, input=stdin, capture_output=True, text=True
    )
    if done.returncode:
        raise RuntimeError(f"docker {args[0]} failed: {done.stderr.strip()}")
    return done.stdout.strip()


@pytest.fixture(scope="session")
def pg() -> Iterator[str]:
    """Connection string without a user, for a database with the schema applied."""
    name = f"rag-test-{uuid.uuid4().hex[:8]}"
    # Passwordless is acceptable only because the port is bound to localhost and short-lived.
    docker("run", "-d", "--name", name, "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
           "-p", "127.0.0.1::5432", IMAGE)
    try:
        for _ in range(60):
            ready = subprocess.run(
                ["docker", "exec", name, "pg_isready", "-h", "127.0.0.1", "-U", "postgres"],
                capture_output=True,
                check=False,
            )
            if ready.returncode == 0:
                break
            time.sleep(1)
        else:
            raise RuntimeError("Postgres did not become ready in 60 seconds")
        docker("exec", "-i", name, "psql", "-h", "127.0.0.1", "-U", "postgres", "-q",
               stdin=SCHEMA.read_text())
        port = docker("port", name, "5432/tcp").rsplit(":", 1)[1]
        yield f"host=127.0.0.1 port={port} dbname=postgres"
    finally:
        docker("rm", "-f", "-v", name)
