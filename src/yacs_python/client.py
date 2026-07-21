"""Ergonomic, dependency-free client for YACS desktop automation."""

from __future__ import annotations

import hashlib
import json
import os
import socket
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

from ._version import __version__
from .connection import (
    API_VERSION,
    ConnectionDescriptor,
    descriptor_paths,
    launch_desktop,
    read_descriptor,
    wait_deadline,
)
from .errors import (
    YacsAPIError,
    YacsConnectionError,
    YacsJobCancelled,
    YacsJobFailed,
    YacsNotRunningError,
)


TERMINAL_STATES = frozenset({"succeeded", "failed", "cancelled"})
USER_AGENT = f"yacs-python/{__version__}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


class Desktop:
    """Connection to one licensed YACS desktop engine."""

    def __init__(self, descriptor: ConnectionDescriptor):
        self.descriptor = descriptor
        self._closed = False
        # Never allow environment or system proxy settings to receive the
        # short-lived bearer capability for this loopback-only service.
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect
        )

    @classmethod
    def connect(
        cls,
        *,
        start: bool = True,
        timeout: float = 60.0,
        descriptor_path: str | Path | None = None,
    ) -> "Desktop":
        deadline = wait_deadline(timeout)
        launched = False
        last_error: Exception | None = None
        while True:
            paths = (
                [Path(descriptor_path)]
                if descriptor_path is not None
                else descriptor_paths()
            )
            for path in paths:
                try:
                    client = cls(read_descriptor(path))
                    info = client.info(timeout=2.0)
                    if str(info.get("api_version")) != API_VERSION:
                        raise YacsConnectionError(
                            "The running YACS API version is incompatible with this client."
                        )
                    if str(info.get("instance_id")) != client.descriptor.instance_id:
                        raise YacsConnectionError(
                            "The YACS connection descriptor is stale."
                        )
                    return client
                except (YacsConnectionError, YacsAPIError) as exc:
                    last_error = exc
            if not launched and start:
                launch_desktop()
                launched = True
            elif not start:
                detail = f" ({last_error})" if last_error else ""
                raise YacsNotRunningError(
                    f"No running YACS desktop automation session was found{detail}."
                )
            if deadline is not None and time.monotonic() >= deadline:
                detail = f" Last error: {last_error}" if last_error else ""
                raise YacsNotRunningError(
                    f"Timed out waiting for YACS desktop.{detail}"
                )
            time.sleep(0.2)

    def __enter__(self) -> "Desktop":
        self._ensure_open()
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:  # noqa: ANN001
        self.close()

    def close(self) -> None:
        """Close this client object without quitting the desktop application."""

        self._closed = True

    def info(self, *, timeout: float = 5.0) -> dict[str, Any]:
        return self._request("GET", f"/api/v{API_VERSION}/info", timeout=timeout)

    def openapi(self) -> dict[str, Any]:
        return self._request("GET", f"/api/v{API_VERSION}/openapi.json")

    def submit(self, operation: str, payload: dict[str, Any]) -> "Job":
        response = self._request(
            "POST",
            f"/api/v{API_VERSION}/jobs",
            payload={"operation": operation, "payload": payload},
        )
        return Job(self, str(response["id"]), initial=response)

    def analyze_payload(self, payload: dict[str, Any]) -> "Job":
        """Submit an existing YACS `/api/analyze` request payload."""

        return self.submit("analyze", payload)

    def analyze(
        self,
        circuit: dict[str, Any],
        analysis: dict[str, Any] | None = None,
        *,
        wait: bool = True,
        timeout: float | None = None,
        progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any] | "Job":
        payload: dict[str, Any] = {"circuit": circuit}
        if analysis is not None:
            payload["analysis"] = analysis
        job = self.analyze_payload(payload)
        return job.result(timeout=timeout, progress=progress) if wait else job

    def _ensure_open(self) -> None:
        if self._closed:
            raise YacsConnectionError("This YACS client is closed.")

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        timeout: float | None = 30.0,
    ) -> dict[str, Any]:
        self._ensure_open()
        if not path.startswith(f"/api/v{API_VERSION}/"):
            raise ValueError(
                "the YACS client only permits versioned automation API paths"
            )
        body = (
            None
            if payload is None
            else json.dumps(payload, allow_nan=False).encode("utf-8")
        )
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self.descriptor.token}",
            "User-Agent": USER_AGENT,
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.descriptor.url + path,
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with self._opener.open(request, timeout=timeout) as response:
                data = response.read()
        except urllib.error.HTTPError as exc:
            try:
                error = json.loads(exc.read().decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                error = {}
            finally:
                exc.close()
            raise YacsAPIError(
                str(error.get("message") or f"YACS returned HTTP {exc.code}."),
                code=str(error.get("error") or "api_error"),
                status=exc.code,
            ) from None
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            raise YacsConnectionError(
                "The running YACS desktop engine could not be reached."
            ) from exc
        try:
            result = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise YacsConnectionError("YACS returned an unreadable response.") from exc
        if not isinstance(result, dict):
            raise YacsConnectionError("YACS returned an unexpected response type.")
        return result

    def _download(
        self,
        path: str,
        destination: str | Path,
        *,
        expected_sha256: str = "",
        timeout: float | None = None,
    ) -> str:
        self._ensure_open()
        if not path.startswith(f"/api/v{API_VERSION}/"):
            raise ValueError(
                "the YACS client only permits versioned automation API paths"
            )
        destination = Path(destination)
        temporary = destination.with_name(
            f".{destination.name}.{uuid.uuid4().hex}.part"
        )
        request = urllib.request.Request(
            self.descriptor.url + path,
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {self.descriptor.token}",
                "User-Agent": USER_AGENT,
            },
            method="GET",
        )
        digest = hashlib.sha256()
        try:
            with self._opener.open(request, timeout=timeout) as response:
                descriptor = os.open(
                    temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
                )
                stream = os.fdopen(descriptor, "wb")
                with stream:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        stream.write(chunk)
                        digest.update(chunk)
            actual_digest = digest.hexdigest()
            if expected_sha256 and actual_digest != expected_sha256:
                raise YacsConnectionError(
                    "The downloaded YACS result did not match its declared digest."
                )
            temporary.replace(destination)
            return actual_digest
        except urllib.error.HTTPError as exc:
            try:
                error = json.loads(exc.read().decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                error = {}
            finally:
                exc.close()
            raise YacsAPIError(
                str(error.get("message") or f"YACS returned HTTP {exc.code}."),
                code=str(error.get("error") or "api_error"),
                status=exc.code,
            ) from None
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            raise YacsConnectionError(
                "The YACS result could not be downloaded."
            ) from exc
        finally:
            temporary.unlink(missing_ok=True)


class Job:
    """A background operation owned by the running YACS desktop engine."""

    def __init__(
        self, desktop: Desktop, job_id: str, *, initial: dict[str, Any] | None = None
    ):
        self.desktop = desktop
        try:
            self.id = str(uuid.UUID(str(job_id)))
        except ValueError as exc:
            raise YacsConnectionError(
                "YACS returned an invalid automation job identifier."
            ) from exc
        self._last_status = initial

    def status(self) -> dict[str, Any]:
        self._last_status = self.desktop._request(
            "GET", f"/api/v{API_VERSION}/jobs/{self.id}"
        )
        return self._last_status

    def cancel(self) -> dict[str, Any]:
        self._last_status = self.desktop._request(
            "DELETE", f"/api/v{API_VERSION}/jobs/{self.id}"
        )
        return self._last_status

    def wait(
        self,
        *,
        timeout: float | None = None,
        poll_interval: float = 0.1,
        progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        deadline = wait_deadline(timeout)
        previous_progress = None
        while True:
            status = self.status()
            current_progress = status.get("progress")
            if progress is not None and current_progress != previous_progress:
                progress(status)
                previous_progress = current_progress
            if status.get("status") in TERMINAL_STATES:
                return status
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out waiting for YACS job {self.id}.")
            time.sleep(max(0.05, float(poll_interval)))

    def result(
        self,
        *,
        timeout: float | None = None,
        progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        status = self.wait(timeout=timeout, progress=progress)
        state = status.get("status")
        if state == "failed":
            error = status.get("error") or {}
            message = (
                error.get("message")
                or status.get("progress", {}).get("message")
                or "YACS job failed."
            )
            raise YacsJobFailed(str(message))
        if state == "cancelled":
            raise YacsJobCancelled(f"YACS job {self.id} was cancelled.")
        return self.desktop._request(
            "GET", f"/api/v{API_VERSION}/jobs/{self.id}/result", timeout=timeout
        )

    def download(
        self,
        destination: str | Path,
        *,
        timeout: float | None = None,
        progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> Path:
        """Wait for this job and atomically stream its JSON result to disk."""

        status = self.wait(timeout=timeout, progress=progress)
        state = status.get("status")
        if state == "failed":
            error = status.get("error") or {}
            raise YacsJobFailed(str(error.get("message") or "YACS job failed."))
        if state == "cancelled":
            raise YacsJobCancelled(f"YACS job {self.id} was cancelled.")
        destination = Path(destination)
        expected_digest = str((status.get("result") or {}).get("sha256") or "")
        self.desktop._download(
            f"/api/v{API_VERSION}/jobs/{self.id}/result",
            destination,
            expected_sha256=expected_digest,
            timeout=timeout,
        )
        return destination
