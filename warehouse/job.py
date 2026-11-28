"""Run the native Hop workflow for a previously staged input batch."""

import argparse
import json
import os
import re
import shutil
import subprocess
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from .config import PG_PORT, REPO, RUNTIME, TOOLCHAIN, connection_options


def run(batch_id: str, report_date: date) -> None:
    # Hop substitutes these into a single static SQL call.
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,49}", batch_id):
        raise ValueError("invalid batch ID")
    installation = TOOLCHAIN / "hop-install" / "hop"
    java_homes = list((TOOLCHAIN / "java21").glob("**/Contents/Home/bin/java"))
    if len(java_homes) != 1:
        raise RuntimeError("Java 21 is unavailable. Run scripts/bootstrap first.")
    state = RUNTIME / "hop-state"
    state.mkdir(exist_ok=True)
    audit = state / "audit"
    audit.mkdir(exist_ok=True)
    tmp = RUNTIME / "tmp"
    tmp.mkdir(exist_ok=True)

    with TemporaryDirectory(dir=state) as directory:
        execution = Path(directory)
        project = execution / "project"
        config = execution / "config"
        config.mkdir()
        shutil.copytree(REPO / "hop", project)
        (config / "hop-config.json").write_text(json.dumps({
            "projectsConfig": {
                "enabled": True,
                "projectMandatory": True,
                "defaultProject": "branch-ops",
                "projectConfigurations": [{
                    "projectName": "branch-ops",
                    "projectHome": str(project),
                    "configFilename": "project-config.json",
                }],
            }
        }))
        # Hop connection metadata needs concrete values before it opens JDBC.
        # The temporary project directory is accessible only to this user.
        definition = project / "metadata" / "rdbms" / "branch-warehouse.json"
        metadata = json.loads(definition.read_text())
        postgres = metadata["rdbms"]["POSTGRESQL"]
        postgres.update(port=str(PG_PORT), password=connection_options()["password"])
        definition.chmod(0o600)
        definition.write_text(json.dumps(metadata))

        # The launcher changes to the installation folder and splits JVM options on spaces.
        environment = os.environ | {
            "HOP_CONFIG_FOLDER": os.path.relpath(config, installation),
            "HOP_AUDIT_FOLDER": os.path.relpath(audit, installation),
            "HOP_JAVA_HOME": str(java_homes[0].parent.parent),
            "HOP_OPTIONS": f"-Xmx768m -Djava.io.tmpdir={os.path.relpath(tmp, installation)}",
            "XDG_CONFIG_HOME": str(state),
        }
        subprocess.run(
            [str(installation / "hop-run.sh"), "--project=branch-ops", "--runconfig=local",
             f"--file={project / 'refresh-warehouse.hwf'}",
             f"--parameters=BATCH_ID={batch_id},REPORT_DATE={report_date.isoformat()}"],
            cwd=installation, env=environment, check=True,
        )



if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("batch")
    parser.add_argument("--as-of", type=date.fromisoformat, default=date(2026, 1, 15))
    args = parser.parse_args()
    run(args.batch, args.as_of)
