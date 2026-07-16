from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
import threading
import unittest
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from yacs_client import Desktop, YacsConnectionError, YacsJobCancelled
from yacs_client.connection import read_descriptor


TOKEN = "test-automation-token-that-is-long-enough"
INSTANCE_ID = "client-test-instance"
JOB_ID = "00000000-0000-4000-8000-000000000001"


class FakeEngineHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002, ANN001
        return

    def _authorized(self) -> bool:
        return self.headers.get(
            "Authorization"
        ) == f"Bearer {TOKEN}" and not self.headers.get("Origin")

    def _json(self, payload: dict, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _job(self) -> dict:
        state = self.server.job_state  # type: ignore[attr-defined]
        result_bytes = self.server.result_bytes  # type: ignore[attr-defined]
        digest = self.server.declared_digest or hashlib.sha256(result_bytes).hexdigest()  # type: ignore[attr-defined]
        payload = {
            "id": JOB_ID,
            "operation": "analyze",
            "status": state,
            "progress": {
                "percent": 100 if state in {"succeeded", "cancelled"} else 10,
                "message": state,
            },
        }
        if state == "succeeded":
            payload["result"] = {
                "available": True,
                "bytes": len(result_bytes),
                "sha256": digest,
                "media_type": "application/json",
                "url": f"/api/v1/jobs/{JOB_ID}/result",
            }
        return payload

    def do_GET(self):  # noqa: N802
        if not self._authorized():
            self._json(
                {"error": "automation_access_denied", "message": "denied"},
                HTTPStatus.FORBIDDEN,
            )
            return
        if self.path == "/api/v1/info":
            self._json(
                {
                    "api_version": "1",
                    "instance_id": INSTANCE_ID,
                    "operations": ["analyze"],
                }
            )
            return
        if self.path == f"/api/v1/jobs/{JOB_ID}":
            self._json(self._job())
            return
        if self.path == f"/api/v1/jobs/{JOB_ID}/result":
            body = self.server.result_bytes  # type: ignore[attr-defined]
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self._json({"error": "not_found", "message": "not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self):  # noqa: N802
        if not self._authorized():
            self._json(
                {"error": "automation_access_denied", "message": "denied"},
                HTTPStatus.FORBIDDEN,
            )
            return
        length = int(self.headers.get("Content-Length", "0"))
        self.server.last_request = json.loads(self.rfile.read(length))  # type: ignore[attr-defined]
        self.server.job_state = "succeeded"  # type: ignore[attr-defined]
        self._json(self._job(), HTTPStatus.ACCEPTED)

    def do_DELETE(self):  # noqa: N802
        if not self._authorized():
            self._json(
                {"error": "automation_access_denied", "message": "denied"},
                HTTPStatus.FORBIDDEN,
            )
            return
        self.server.job_state = "cancelled"  # type: ignore[attr-defined]
        self._json(self._job())


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeEngineHandler)
        self.server.job_state = "queued"
        self.server.result_bytes = json.dumps({"answer": 42}).encode("utf-8")
        self.server.declared_digest = ""
        self.server.last_request = None
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.descriptor_path = self.root / "session.json"
        self._write_descriptor()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temporary_directory.cleanup()

    def _write_descriptor(self, **overrides) -> None:
        payload = {
            "schema_version": 1,
            "api_version": "1",
            "app_version": "test",
            "instance_id": INSTANCE_ID,
            "backend_pid": os.getpid(),
            "url": f"http://127.0.0.1:{self.server.server_address[1]}",
            "token": TOKEN,
        }
        payload.update(overrides)
        self.descriptor_path.write_text(json.dumps(payload), encoding="utf-8")
        if os.name != "nt":
            self.descriptor_path.chmod(0o600)

    def test_connect_submit_result_and_verified_download(self):
        with patch.dict(
            os.environ,
            {"HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""},
            clear=False,
        ):
            with Desktop.connect(
                start=False, descriptor_path=self.descriptor_path
            ) as desktop:
                job = desktop.submit("analyze", {"circuit": {"name": "test"}})
                self.assertEqual(job.result(timeout=2), {"answer": 42})
                destination = self.root / "result.json"
                job.download(destination, timeout=2)

        self.assertEqual(
            json.loads(destination.read_text(encoding="utf-8")), {"answer": 42}
        )
        self.assertEqual(self.server.last_request["operation"], "analyze")
        self.assertEqual(self.server.last_request["payload"]["circuit"]["name"], "test")

    def test_digest_mismatch_preserves_existing_destination(self):
        self.server.declared_digest = "0" * 64
        destination = self.root / "existing.json"
        destination.write_text("keep me", encoding="utf-8")
        with Desktop.connect(
            start=False, descriptor_path=self.descriptor_path
        ) as desktop:
            job = desktop.submit("analyze", {})
            with self.assertRaises(YacsConnectionError):
                job.download(destination, timeout=2)
        self.assertEqual(destination.read_text(encoding="utf-8"), "keep me")

    def test_cancelled_job_raises_the_public_exception(self):
        with Desktop.connect(
            start=False, descriptor_path=self.descriptor_path
        ) as desktop:
            job = desktop.submit("analyze", {})
            job.cancel()
            with self.assertRaises(YacsJobCancelled):
                job.result(timeout=2)

    @unittest.skipIf(
        os.name == "nt", "POSIX permission bits are not available on Windows"
    )
    def test_descriptor_must_be_private(self):
        self.descriptor_path.chmod(0o644)
        with self.assertRaises(YacsConnectionError):
            read_descriptor(self.descriptor_path)
        self.assertEqual(stat.S_IMODE(self.descriptor_path.stat().st_mode), 0o644)

    def test_descriptor_must_use_a_numeric_loopback_address(self):
        self._write_descriptor(url="http://example.com:8765")
        with self.assertRaises(YacsConnectionError):
            read_descriptor(self.descriptor_path)


if __name__ == "__main__":
    unittest.main()
