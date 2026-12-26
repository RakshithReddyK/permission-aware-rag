"""Create the cluster's Secrets. Values go to kubectl on stdin and are never printed.

    python3 deploy/kube_secrets.py db                          # random database passwords
    uv run --env-file .env python deploy/kube_secrets.py keys  # your API keys
"""

import json
import os
import secrets
import subprocess
import sys

KUBECTL = ["kubectl", "--context", "kind-rag"]
REQUIRED = ["ANTHROPIC_API_KEY", "VOYAGE_API_KEY", "SEC_USER_AGENT"]
OPTIONAL = ["LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL"]


def create(name: str, values: dict[str, str]) -> None:
    manifest = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name},
                "stringData": values}
    subprocess.run(
        [*KUBECTL, "create", "-f", "-"], input=json.dumps(manifest), text=True, check=True
    )


def exists(name: str) -> bool:
    found = subprocess.run(
        [*KUBECTL, "get", "secret", name, "--ignore-not-found", "-o", "name"],
        capture_output=True, text=True, check=True,
    )
    return bool(found.stdout.strip())


def main() -> None:
    if sys.argv[1:] == ["db"]:
        # Only when missing: Postgres takes the passwords once, on an empty volume.
        for name in ("db-admin", "db-app", "db-ingest"):
            if not exists(name):
                create(name, {"password": secrets.token_hex(24)})
    elif sys.argv[1:] == ["keys"]:
        if missing := [n for n in REQUIRED if not os.environ.get(n, "").strip()]:
            raise SystemExit(f"not set: {', '.join(missing)} (run with --env-file .env)")
        values = {n: v for n in REQUIRED + OPTIONAL if (v := os.environ.get(n, "").strip())}
        subprocess.run([*KUBECTL, "delete", "secret", "api-keys", "--ignore-not-found"], check=True)
        create("api-keys", values)
    else:
        raise SystemExit("usage: kube_secrets.py db | keys")


if __name__ == "__main__":
    main()
