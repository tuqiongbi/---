"""Build the runtime image when its inputs change, using an ASCII context for BuildKit."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "inspection-app:local"
LABEL = "inspection.build.inputs"


def build():
    inputs = [Path(p) for p in ("Dockerfile", ".dockerignore", "requirements.txt", "data/clauses.json",
                                "data/hazards.md", "scripts/import_legacy.py", "deploy/sync_memberships.py")]
    inputs += [p.relative_to(ROOT) for p in (ROOT / "app").rglob("*")
               if p.is_file() and not p.name.startswith(".") and "__pycache__" not in p.parts and p.suffix != ".pyc"]
    base = os.environ.get("BASE_IMAGE", "python:3.13-slim")
    digest = hashlib.sha256(base.encode())
    with tempfile.TemporaryDirectory(prefix="inspection-build-", dir="/tmp") as tmp:
        for relative in sorted(inputs):
            target = Path(tmp) / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, target)
            digest.update(str(relative).encode() + b"\0" + hashlib.sha256(target.read_bytes()).digest())
        fingerprint = digest.hexdigest()
        existing = subprocess.run(["docker", "image", "inspect", "--format",
                                   '{{index .Config.Labels "' + LABEL + '"}}', IMAGE], capture_output=True, text=True)
        if existing.returncode == 0 and existing.stdout.strip() == fingerprint:
            print("复用本机应用镜像。", flush=True)
            return
        subprocess.run(["docker", "buildx", "build", "--load", "--tag", IMAGE,
                        "--build-arg", "BASE_IMAGE=" + base, "--label", LABEL + "=" + fingerprint, "."],
                       cwd=tmp, env=dict(os.environ, PWD=tmp), check=True)


if __name__ == "__main__":
    build()
