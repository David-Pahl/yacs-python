"""Ergonomic, dependency-free client for YACS desktop automation."""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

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
    def redirect_request(self, req, fp, code, msg, headers, newurl):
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
    ) -> Desktop:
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

    def __enter__(self) -> Desktop:
        self._ensure_open()
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    def close(self) -> None:
        """Close this client object without quitting the desktop application."""

        self._closed = True

    def info(self, *, timeout: float = 5.0) -> dict[str, Any]:
        return self._request("GET", f"/api/v{API_VERSION}/info", timeout=timeout)

    def openapi(self) -> dict[str, Any]:
        return self._request("GET", f"/api/v{API_VERSION}/openapi.json")

    def submit(self, operation: str, payload: dict[str, Any]) -> Job:
        response = self._request(
            "POST",
            f"/api/v{API_VERSION}/jobs",
            payload={"operation": operation, "payload": payload},
        )
        return Job(self, str(response["id"]), initial=response)

    def analyze_payload(self, payload: dict[str, Any]) -> Job:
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
    ) -> dict[str, Any] | Job:
        payload: dict[str, Any] = {"circuit": circuit}
        if analysis is not None:
            payload["analysis"] = analysis
        job = self.analyze_payload(payload)
        return job.result(timeout=timeout, progress=progress) if wait else job

    def define_circuit(
        self,
        spec: Mapping[str, Any] | None = None,
        *,
        name: str | None = None,
        variables: Mapping[str, Any] | None = None,
        ports: Sequence[Mapping[str, Any]] | None = None,
        elements: Sequence[Mapping[str, Any]] | None = None,
        subcircuits: Mapping[str, Any] | None = None,
        instances: Sequence[Mapping[str, Any]] | None = None,
        params: Mapping[str, Any] | None = None,
        circuit_id: str | None = None,
        layout: str = "auto",
        mode: str = "headless",
        document_id: str = "active",
        owner_id: str = "",
        new_page: bool = False,
        fit_to_canvas: bool = True,
        compact: bool = True,
        timeout: float | None = 60.0,
    ) -> dict[str, Any]:
        """Define or patch a declarative named-node circuit (headless by default)."""
        payload: dict[str, Any] = dict(spec) if isinstance(spec, Mapping) else {}
        if name is not None:
            payload["name"] = name
        if variables is not None:
            payload["variables"] = dict(variables)
        if ports is not None:
            payload["ports"] = [dict(p) for p in ports]
        if elements is not None:
            payload["elements"] = [dict(e) for e in elements]
        if subcircuits is not None:
            payload["subcircuits"] = dict(subcircuits)
        if instances is not None:
            payload["instances"] = [dict(i) for i in instances]
        if params is not None:
            payload["params"] = dict(params)
        if circuit_id is not None:
            payload["circuit_id"] = circuit_id
        payload.setdefault("layout", layout)
        payload.setdefault("mode", mode)
        if payload.get("mode") == "document":
            payload.setdefault("document_id", document_id)
            payload.setdefault("fit_to_canvas", fit_to_canvas)
            payload.setdefault("compact", compact)
            if owner_id:
                payload["owner_id"] = owner_id
            if new_page:
                payload["new_page"] = True
        return self._request(
            "POST",
            f"/api/v{API_VERSION}/circuits/define",
            payload=payload,
            timeout=timeout,
        )

    def list_circuits(self, *, timeout: float | None = 15.0) -> dict[str, Any]:
        """List active headless circuits registered in the desktop backend."""
        return self._request("GET", f"/api/v{API_VERSION}/circuits", timeout=timeout)

    def get_circuit(
        self, circuit_id: str, *, timeout: float | None = 15.0
    ) -> dict[str, Any]:
        """Fetch compact metadata and summary for one headless circuit."""
        encoded = urllib.parse.quote(str(circuit_id), safe="")
        return self._request(
            "GET", f"/api/v{API_VERSION}/circuits/{encoded}", timeout=timeout
        )

    def materialize_circuit(
        self,
        circuit_id: str,
        *,
        document_id: str = "active",
        owner_id: str = "",
        new_page: bool = False,
        fit_to_canvas: bool = True,
        compact: bool = True,
        base_revision: int | str = "latest",
        timeout: float | None = 60.0,
    ) -> dict[str, Any]:
        """Materialize a headless circuit into a YACS desktop document page."""
        encoded = urllib.parse.quote(str(circuit_id), safe="")
        payload: dict[str, Any] = {
            "document_id": document_id,
            "fit_to_canvas": fit_to_canvas,
            "compact": compact,
            "base_revision": base_revision,
        }
        if owner_id:
            payload["owner_id"] = owner_id
        if new_page:
            payload["new_page"] = True
        return self._request(
            "POST",
            f"/api/v{API_VERSION}/circuits/{encoded}/materialize",
            payload=payload,
            timeout=timeout,
        )

    def evaluate(
        self,
        *,
        circuit_id: str | None = None,
        document_id: str | None = None,
        owner_id: str = "",
        netlist: Mapping[str, Any] | None = None,
        analyses: Sequence[str] | None = None,
        scenarios: Sequence[Mapping[str, Any]] | None = None,
        f_min_ghz: float | None = None,
        f_max_ghz: float | None = None,
        f_points: int = 161,
        linewidth_min_mhz: float = -5.0,
        linewidth_max_mhz: float = 150.0,
        linewidth_points: int = 41,
        n_roots: int | str = "auto",
        s_port_pair: Mapping[str, str] | None = None,
        s_f_points: int = 401,
        include_s_trace: bool = False,
        readout: Mapping[str, Any] | None = None,
        max_workers: int | None = None,
        timeout: float | None = 120.0,
    ) -> dict[str, Any]:
        """Synchronously evaluate detY -> EPR -> portwiseT1 -> S/Z/Y across parallel scenarios."""
        payload: dict[str, Any] = {
            "f_points": f_points,
            "linewidth_min_mhz": linewidth_min_mhz,
            "linewidth_max_mhz": linewidth_max_mhz,
            "linewidth_points": linewidth_points,
            "n_roots": n_roots,
            "s_f_points": s_f_points,
            "include_s_trace": include_s_trace,
        }
        if circuit_id:
            payload["circuit_id"] = circuit_id
        if document_id:
            payload["document_id"] = document_id
        if owner_id:
            payload["owner_id"] = owner_id
        if netlist is not None:
            payload["netlist"] = dict(netlist)
        if analyses is not None:
            payload["analyses"] = list(analyses)
        if scenarios is not None:
            payload["scenarios"] = [dict(s) for s in scenarios]
        if f_min_ghz is not None:
            payload["f_min_ghz"] = f_min_ghz
        if f_max_ghz is not None:
            payload["f_max_ghz"] = f_max_ghz
        if s_port_pair is not None:
            payload["s_port_pair"] = dict(s_port_pair)
        if readout is not None:
            payload["readout"] = dict(readout)
        if max_workers is not None:
            payload["max_workers"] = int(max_workers)
        return self._request(
            "POST",
            f"/api/v{API_VERSION}/circuits/evaluate",
            payload=payload,
            timeout=timeout,
        )

    def sensitivity(
        self,
        parameters: Sequence[str],
        *,
        circuit_id: str | None = None,
        document_id: str | None = None,
        owner_id: str = "",
        netlist: Mapping[str, Any] | None = None,
        metrics: Sequence[str] | None = None,
        rel_step: float = 1e-3,
        f_min_ghz: float | None = None,
        f_max_ghz: float | None = None,
        target_deltas: Mapping[str, float] | None = None,
        max_workers: int | None = None,
        timeout: float | None = 120.0,
    ) -> dict[str, Any]:
        """Compute parallel centered finite-difference Jacobians d(metric)/d(param)."""
        payload: dict[str, Any] = {
            "parameters": list(parameters),
            "rel_step": float(rel_step),
        }
        if circuit_id:
            payload["circuit_id"] = circuit_id
        if document_id:
            payload["document_id"] = document_id
        if owner_id:
            payload["owner_id"] = owner_id
        if netlist is not None:
            payload["netlist"] = dict(netlist)
        if metrics is not None:
            payload["metrics"] = list(metrics)
        if f_min_ghz is not None:
            payload["f_min_ghz"] = f_min_ghz
        if f_max_ghz is not None:
            payload["f_max_ghz"] = f_max_ghz
        if target_deltas is not None:
            payload["target_deltas"] = dict(target_deltas)
        if max_workers is not None:
            payload["max_workers"] = int(max_workers)
        return self._request(
            "POST",
            f"/api/v{API_VERSION}/circuits/sensitivity",
            payload=payload,
            timeout=timeout,
        )

    def solve_targets(
        self,
        targets: Mapping[str, Any] | Sequence[Mapping[str, Any]],
        free_parameters: Sequence[str | Mapping[str, Any]],
        *,
        circuit_id: str | None = None,
        document_id: str | None = None,
        owner_id: str = "",
        netlist: Mapping[str, Any] | None = None,
        max_iterations: int = 15,
        rel_step: float = 1e-3,
        f_min_ghz: float | None = None,
        f_max_ghz: float | None = None,
        apply: bool = True,
        max_workers: int | None = None,
        timeout: float | None = 120.0,
    ) -> dict[str, Any]:
        """Run in-process damped Levenberg-Marquardt synthesis to hit modal/cQED targets."""
        payload: dict[str, Any] = {
            "targets": dict(targets)
            if isinstance(targets, Mapping)
            else [dict(t) for t in targets],
            "free_parameters": [
                dict(p) if isinstance(p, Mapping) else str(p) for p in free_parameters
            ],
            "max_iterations": int(max_iterations),
            "rel_step": float(rel_step),
            "apply": bool(apply),
        }
        if circuit_id:
            payload["circuit_id"] = circuit_id
        if document_id:
            payload["document_id"] = document_id
        if owner_id:
            payload["owner_id"] = owner_id
        if netlist is not None:
            payload["netlist"] = dict(netlist)
        if f_min_ghz is not None:
            payload["f_min_ghz"] = f_min_ghz
        if f_max_ghz is not None:
            payload["f_max_ghz"] = f_max_ghz
        if max_workers is not None:
            payload["max_workers"] = int(max_workers)
        return self._request(
            "POST",
            f"/api/v{API_VERSION}/circuits/solve-targets",
            payload=payload,
            timeout=timeout,
        )

    def estimate_readout_fidelity(
        self,
        kappa_c_mhz: float,
        two_chi_mhz: float,
        t1_us: float,
        n_peak: float,
        *,
        eta: float = 0.25,
        kappa_i_mhz: float = 0.0,
        tau_max_us: float | None = None,
        timeout: float | None = 15.0,
    ) -> dict[str, Any]:
        """Estimate optimal integration time tau_opt and unsqueezed single-shot readout fidelity."""
        payload: dict[str, Any] = {
            "kappa_c_mhz": float(kappa_c_mhz),
            "two_chi_mhz": float(two_chi_mhz),
            "t1_us": float(t1_us),
            "n_peak": float(n_peak),
            "eta": float(eta),
            "kappa_i_mhz": float(kappa_i_mhz),
        }
        if tau_max_us is not None:
            payload["tau_max_us"] = float(tau_max_us)
        return self._request(
            "POST",
            f"/api/v{API_VERSION}/circuits/readout-fidelity",
            payload=payload,
            timeout=timeout,
        )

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
            details = {
                key: error[key]
                for key in (
                    "action_index",
                    "entity_id",
                    "reason",
                    "fix_hint",
                    "revision",
                )
                if key in error and error[key] is not None
            }
            raise YacsAPIError(
                str(error.get("message") or f"YACS returned HTTP {exc.code}."),
                code=str(error.get("error") or "api_error"),
                status=exc.code,
                details=details,
            ) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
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
            details = {
                key: error[key]
                for key in (
                    "action_index",
                    "entity_id",
                    "reason",
                    "fix_hint",
                    "revision",
                )
                if key in error and error[key] is not None
            }
            raise YacsAPIError(
                str(error.get("message") or f"YACS returned HTTP {exc.code}."),
                code=str(error.get("error") or "api_error"),
                status=exc.code,
                details=details,
            ) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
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
