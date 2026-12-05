"""Exercise the built browser and real API on an isolated HTTPS installation."""

from pathlib import Path
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from backend.persistence.initialize_storage import initialize_storage

ROOT = Path(__file__).resolve().parents[1]


class ReleaseStartupTest(unittest.TestCase):
    def test_built_page_and_api_start_and_shutdown(self):
        with tempfile.TemporaryDirectory(prefix="jext-release-") as directory:
            root = Path(directory)
            dist = root / "dist"
            subprocess.run(["npm", "run", "build", "--", "--outDir", str(dist)], cwd=ROOT,
                           check=True, timeout=60, stdout=subprocess.DEVNULL)
            database = root / "db.sqlite3"
            initialize_storage(database)
            key, cert = root / "key.pem", root / "cert.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)],
                           check=True, timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            origin = f"https://127.0.0.1:{port}"
            (root / "app.py").write_text(
                "from fastapi.staticfiles import StaticFiles\nfrom backend.app import create_app\n"
                f"app = create_app()\napp.mount('/', StaticFiles(directory={str(dist)!r}, html=True), name='frontend')\n"
            )
            env = dict(os.environ, JEXT_DATABASE_PATH=str(database), JEXT_TRUSTED_ORIGINS=origin,
                       JEXT_SESSION_COOKIE_NAME="jext_session", JEXT_SESSION_CSRF_SECRET=secrets.token_urlsafe(32),
                       JEXT_SESSION_LIFETIME_SECONDS="3600", JEXT_RECOVERY_LIFETIME_SECONDS="3600",
                       JEXT_ALLOCATION_CHOICES_PATH="/api/workspaces/{workspace_id}/allocation-choices",
                       JEXT_STARTUP_ORIGIN=origin)
            with tempfile.TemporaryFile(mode="w+") as log:
                server = subprocess.Popen(
                    [sys.executable, "-m", "uvicorn", "app:app", "--app-dir", str(root), "--host", "127.0.0.1",
                     "--port", str(port), "--ssl-keyfile", str(key), "--ssl-certfile", str(cert)],
                    cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                )
                try:
                    deadline = time.monotonic() + 25
                    while time.monotonic() < deadline and server.poll() is None:
                        try:
                            with socket.create_connection(("127.0.0.1", port), timeout=.2):
                                break
                        except OSError:
                            time.sleep(.2)
                    else:
                        self.fail("API did not start")
                    subprocess.run(["node", "tests/test_release_browser.mjs"], cwd=ROOT, env=env,
                                   check=True, timeout=35)
                finally:
                    if server.poll() is None:
                        server.terminate()
                    server.wait(timeout=10)
                    log.seek(0)
                    output = log.read()
                self.assertIn("Application startup complete", output)
                self.assertIn("Application shutdown complete", output)


if __name__ == "__main__":
    unittest.main()
