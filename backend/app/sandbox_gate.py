"""
TestSphere-AI — the sandbox gate: the only process that holds the Docker socket.

Whoever controls the Docker socket controls the host (a privileged container
with / mounted).  The worker drives Chromium on any site a user names, so it
must not hold it.  This small service does instead: it browses nothing,
reads no secrets, listens only on a network the worker shares, and runs only
the docker commands the sandbox itself makes (``unit_tests.refusal``), so a
compromised worker can at most start another locked-down sandbox.

    python -m app.sandbox_gate            # listens on :8100 (SANDBOX_GATE_PORT)

POST /docker   headers X-Docker-Args (JSON list) and X-Timeout (s); the body
               is the command's stdin (the repository tar for ``cp -``).
               200 {"returncode", "stdout", "stderr"}, 403 refused, 504 timed out.
GET  /health   200 when Docker answers.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import BinaryIO

from app.config import settings
from app.pipeline.unit_tests import refusal

logger = logging.getLogger("testsphere.sandbox_gate")

_CHUNK = 1 << 20
_OUTPUT = 1 << 20  # the end of a command's output is enough (the worker keeps 8 KB)
DOCKER = ["docker"]


class GateHandler(BaseHTTPRequestHandler):
    server_version = "testsphere-sandbox-gate"

    def do_GET(self) -> None:  # noqa: N802 - http.server's naming
        if self.path != "/health":
            return self._reply(404, {"error": "not found"})
        try:
            ok = subprocess.run([*DOCKER, "info", "--format", "{{.ServerVersion}}"], capture_output=True,
                                timeout=10).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        self._reply(200 if ok else 503, {"docker": ok})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/docker":
            return self._reply(404, {"error": "not found"})
        try:
            args = json.loads(self.headers.get("X-Docker-Args") or "")
            timeout = min(float(self.headers.get("X-Timeout") or 60), settings.SANDBOX_TIMEOUT + 120.0)
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._reply(400, {"error": "X-Docker-Args must be a JSON list; X-Timeout and Content-Length numbers"})
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            return self._reply(400, {"error": "X-Docker-Args must be a JSON list of strings"})
        why = refusal(args)
        if why:
            logger.warning("Refused docker %s: %s", " ".join(args)[:300], why)
            return self._reply(403, {"error": why})
        if self.headers.get("Transfer-Encoding"):
            return self._reply(411, {"error": "send the body with a Content-Length"})
        if not 0 <= length <= settings.SANDBOX_MAX_UPLOAD:
            return self._reply(413, {"error": f"the body is over {settings.SANDBOX_MAX_UPLOAD} bytes"})
        logger.info("docker %s", " ".join(args[:4]))
        done = _run(args, self.rfile, length, timeout)
        if done is None:
            return self._reply(504, {"error": f"timed out after {timeout:.0f} s"})
        self._reply(200, dict(zip(("returncode", "stdout", "stderr"), done, strict=True)))

    def _reply(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt: str, *args: object) -> None:
        logger.debug(fmt, *args)


def _run(args: list[str], body: BinaryIO, length: int, timeout: float) -> tuple[int, str, str] | None:
    """``docker *args*`` with the request body streamed into its stdin (a
    repository is never held in this small container's memory), or None
    when it outlasts *timeout* (it is killed)."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen([*DOCKER, *args], stdin=subprocess.PIPE, stdout=out, stderr=err)

        def feed() -> None:
            left = length
            try:
                while left:
                    chunk = body.read(min(_CHUNK, left))
                    if not chunk:
                        break
                    proc.stdin.write(chunk)
                    left -= len(chunk)
            except OSError:
                pass  # docker stopped reading (it failed): its exit code says why
            finally:
                with contextlib.suppress(OSError):
                    proc.stdin.close()

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            return None
        finally:
            feeder.join(timeout=5)
        out.seek(0)
        err.seek(0)
        return (proc.returncode, out.read().decode("utf-8", "replace")[-_OUTPUT:],
                err.read().decode("utf-8", "replace")[-_OUTPUT:])


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if shutil.which("docker") is None:
        raise SystemExit("the sandbox gate needs the docker CLI")
    port = int(os.getenv("SANDBOX_GATE_PORT", "8100"))
    logger.info("Sandbox gate listening on :%d", port)
    # All interfaces of its container: only the worker shares its compose network
    ThreadingHTTPServer(("0.0.0.0", port), GateHandler).serve_forever()


if __name__ == "__main__":
    main()
