"""Run the existing Windows startup script without opening a terminal."""
import logging
import msvcrt
import os
import subprocess
import time
from http.client import HTTPConnection, HTTPException
from pathlib import Path

ROOT = Path(__file__).resolve().parent
POWERSHELL = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"


def dashboard_ready():
    conn = HTTPConnection("127.0.0.1", 9999, timeout=3)
    try:
        conn.request("GET", "/dashboard")
        response = conn.getresponse()
        return response.status == 200 and b"Hindsight" in response.read(262144)
    except (OSError, HTTPException):
        return False
    finally:
        conn.close()


def start():
    (ROOT / "run").mkdir(exist_ok=True)
    # Keep the lock until the dashboard is ready, including during a cold start.
    with (ROOT / "run/start-silent.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except PermissionError:
            logging.info("Another startup is in progress.")
            return 0
        logging.info("Starting Hindsight.")
        result = subprocess.run(
            [str(POWERSHELL), "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
             "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "start-hindsight.ps1")],
            cwd=ROOT, creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=310,
        )
        if result.returncode:
            logging.error("Startup script exited with %s. Check logs/api-err.log.", result.returncode)
            return 1
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if dashboard_ready():
                logging.info("API and dashboard ready. http://127.0.0.1:9999/dashboard")
                return 0
            time.sleep(1)
        logging.error("Dashboard not ready. Check logs/ui-err.log.")
        return 1


if __name__ == "__main__":
    (ROOT / "logs").mkdir(exist_ok=True)
    logging.basicConfig(filename=ROOT / "logs/start-silent.log", encoding="utf-8",
                        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        raise SystemExit(start())
    except Exception:
        logging.exception("Silent startup failed.")
        raise SystemExit(1)
