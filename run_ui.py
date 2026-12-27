import os
import shutil
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
log_dir = root / "logs"
run_dir = root / "run"
log_dir.mkdir(parents=True, exist_ok=True)
run_dir.mkdir(parents=True, exist_ok=True)

npx = shutil.which("npx") or "npx.cmd"
env = os.environ.copy()
env["HINDSIGHT_CP_DATAPLANE_API_URL"] = "http://127.0.0.1:8888"

out_log = open(log_dir / "ui-out.log", "ab", buffering=0)
err_log = open(log_dir / "ui-err.log", "ab", buffering=0)

proc = subprocess.Popen(
    [
        "cmd.exe", "/c", npx, "--offline", "--yes",
        "@vectorize-io/hindsight-control-plane@1.4.1",
        "--hostname", "127.0.0.1",
        "--port", "9999",
        "--api-url", "http://127.0.0.1:8888",
    ],
    cwd=str(root / "web-ui"),
    env=env,
    creationflags=subprocess.CREATE_NO_WINDOW,
    stdin=subprocess.DEVNULL,
    stdout=out_log,
    stderr=err_log,
)
(run_dir / "ui-child.pid").write_text(str(proc.pid), encoding="ascii")
sys.exit(proc.wait())
