"""S = 7115. Launch multi-worker FastAPI + run the 2,000-cart load test cleanly."""
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
PORT = 8001


def main():
    env = os.environ.copy()
    env.setdefault("DATABASE_URL", "postgresql://cart:cart@localhost:5432/cart")
    env["DB_POOL"] = "15"

    print(f"== Starting uvicorn (4 workers, DB_POOL=15) on port {PORT}", flush=True)
    api = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "app.main:app",
            "--host", "127.0.0.1", "--port", str(PORT),
            "--workers", "4", "--log-level", "warning",
        ],
        cwd=ROOT, env=env,
    )
    try:
        for _ in range(40):
            try:
                r = httpx.get(f"http://127.0.0.1:{PORT}/healthz", timeout=1.5)
                if r.status_code == 200:
                    break
            except Exception:
                time.sleep(0.5)
        else:
            sys.exit("API failed to become healthy")

        cmd = [sys.executable, "scripts/load_test.py", "--url", f"http://127.0.0.1:{PORT}"] + sys.argv[1:]
        print(f"== Running: {' '.join(cmd)}", flush=True)
        subprocess.run(cmd, cwd=ROOT, env=env, check=True)
    finally:
        api.terminate()
        api.wait(timeout=10)


if __name__ == "__main__":
    main()
