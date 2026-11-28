import json
import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RUNTIME = Path(os.environ.get("BRANCH_RUNTIME", REPO.parent / "runtime")).resolve()
TOOLCHAIN = Path(os.environ.get("BRANCH_TOOLCHAIN", RUNTIME)).resolve()
PG_PORT = int(os.environ.get("BRANCH_PG_PORT", "55487"))
SOURCE_PORT = int(os.environ.get("BRANCH_SOURCE_PORT", "38087"))
BI_PORT = int(os.environ.get("BRANCH_BI_PORT", "33087"))
HOST = "127.0.0.1"


def connection_options(role: str = "branch_owner") -> dict:
    passwords = json.loads((RUNTIME / "credentials.json").read_text())
    return {
        "host": HOST,
        "port": PG_PORT,
        "dbname": "branch_ops",
        "user": role,
        "password": passwords[role],
        "connect_timeout": 5,
    }
