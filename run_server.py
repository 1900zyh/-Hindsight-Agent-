import os
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parent

for line in (root / ".env").read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, v = line.split("=", 1)
    os.environ[k.strip()] = v.strip()

os.environ["PYTHONUNBUFFERED"] = "1"
os.environ["TOKENIZERS_PARALLELISM"] = "false"
os.environ["PG0_HOME"] = str(root / "pg0-home")
os.environ["PG0_INSTALLATION_DIR"] = str(root / "pg0-home" / "installation")

log_dir = root / "logs"
log_dir.mkdir(parents=True, exist_ok=True)
run_dir = root / "run"
run_dir.mkdir(parents=True, exist_ok=True)

out_log = open(log_dir / "api-out.log", "ab", buffering=0)
err_log = open(log_dir / "api-err.log", "ab", buffering=0)

# Expose a per-process, graceful stop request for the desktop manager.
# Both entry points run hindsight_api.main.main with the same environment.
host = root / "manager" / "api_host.py"
scripts = root / ".venv" / "Scripts"
command = ([str(scripts / "python.exe"), "-B", str(host)] if host.is_file()
           else [str(scripts / "hindsight-api.exe")])
proc = subprocess.Popen(
    command,
    cwd=str(root),
    env=os.environ.copy(),
    creationflags=subprocess.CREATE_NO_WINDOW,
    stdin=subprocess.DEVNULL,
    stdout=out_log,
    stderr=err_log,
)
(run_dir / "api-child.pid").write_text(str(proc.pid), encoding="ascii")
try:
    from personal_prefs.service import start as start_preference_worker
    start_preference_worker()
except Exception as exc:
    err_log.write(("Preference worker unavailable: " + type(exc).__name__ + "\n").encode("ascii"))
sys.exit(proc.wait())
