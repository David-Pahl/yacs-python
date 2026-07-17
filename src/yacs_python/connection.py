"""Secure discovery of a running YACS desktop automation session."""

from __future__ import annotations

import ipaddress
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .errors import YacsConnectionError, YacsNotRunningError


DESCRIPTOR_VERSION = 1
API_VERSION = "1"


@dataclass(frozen=True)
class ConnectionDescriptor:
    path: Path
    url: str
    token: str
    api_version: str
    app_version: str
    instance_id: str
    backend_pid: int


def session_directory() -> Path:
    override = os.getenv("YACS_AUTOMATION_SESSION_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    if sys.platform == "darwin":
        return (
            Path.home()
            / "Library"
            / "Application Support"
            / "Yacs"
            / "automation"
            / "sessions"
        )
    if os.name == "nt":
        appdata = os.getenv("APPDATA", "").strip()
        return (
            (Path(appdata) if appdata else Path.home() / "AppData" / "Roaming")
            / "Yacs"
            / "automation"
            / "sessions"
        )
    config = os.getenv("XDG_CONFIG_HOME", "").strip()
    return (
        (Path(config) if config else Path.home() / ".config")
        / "Yacs"
        / "automation"
        / "sessions"
    )


def descriptor_paths() -> list[Path]:
    connection_file = os.getenv("YACS_CONNECTION_FILE", "").strip()
    if connection_file:
        return [Path(connection_file).expanduser()]
    directory = session_directory()
    try:
        entries = []
        for path in directory.glob("*.json"):
            if path.is_file() and not path.is_symlink():
                try:
                    entries.append((path.stat().st_mtime_ns, path))
                except OSError:
                    continue
    except OSError:
        return []
    return [path for _, path in sorted(entries, key=lambda item: item[0], reverse=True)]


def read_descriptor(path: str | Path) -> ConnectionDescriptor:
    path = Path(path).expanduser()
    try:
        file_stat = path.lstat()
    except OSError as exc:
        raise YacsConnectionError(
            f"Cannot read YACS connection descriptor {path}."
        ) from exc
    if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
        raise YacsConnectionError(
            f"YACS connection descriptor {path} is not a regular file."
        )
    if os.name != "nt":
        if hasattr(os, "getuid") and file_stat.st_uid != os.getuid():
            raise YacsConnectionError(
                f"YACS connection descriptor {path} belongs to another user."
            )
        if stat.S_IMODE(file_stat.st_mode) & 0o077:
            raise YacsConnectionError(
                f"YACS connection descriptor {path} is not private to this user."
            )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise YacsConnectionError(
            f"YACS connection descriptor {path} is invalid."
        ) from exc
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != DESCRIPTOR_VERSION
    ):
        raise YacsConnectionError(
            f"YACS connection descriptor {path} has an unsupported format."
        )
    api_version = str(payload.get("api_version") or "")
    if api_version != API_VERSION:
        raise YacsConnectionError(
            f"YACS API version {api_version or 'unknown'} is not supported by this client."
        )
    url = str(payload.get("url") or "").rstrip("/")
    parsed = urlsplit(url)
    try:
        loopback = (
            parsed.hostname is not None
            and ipaddress.ip_address(parsed.hostname).is_loopback
        )
        port = parsed.port
    except ValueError as exc:
        raise YacsConnectionError(
            "The YACS connection descriptor contains an invalid address."
        ) from exc
    if (
        parsed.scheme != "http"
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or not loopback
        or not port
    ):
        raise YacsConnectionError(
            "The YACS connection descriptor does not point to a local HTTP service."
        )
    token = str(payload.get("token") or "")
    instance_id = str(payload.get("instance_id") or "")
    if len(token) < 32 or not instance_id:
        raise YacsConnectionError(
            "The YACS connection descriptor is missing its session capability."
        )
    try:
        backend_pid = int(payload.get("backend_pid"))
    except (TypeError, ValueError) as exc:
        raise YacsConnectionError(
            "The YACS connection descriptor is missing its backend process."
        ) from exc
    return ConnectionDescriptor(
        path=path,
        url=url,
        token=token,
        api_version=api_version,
        app_version=str(payload.get("app_version") or ""),
        instance_id=instance_id,
        backend_pid=backend_pid,
    )


def launch_desktop() -> None:
    override = os.getenv("YACS_APP_PATH", "").strip()
    if override:
        target = Path(override).expanduser()
        if sys.platform == "darwin" and target.suffix == ".app":
            command = ["/usr/bin/open", "-gj", str(target)]
        else:
            command = [str(target)]
        try:
            subprocess.Popen(
                command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            return
        except OSError as exc:
            raise YacsNotRunningError(
                f"Could not launch YACS from YACS_APP_PATH={target}."
            ) from exc
    if sys.platform == "darwin":
        attempts = [
            ["/usr/bin/open", "-gj", "-b", "studio.yacs.desktop"],
            ["/usr/bin/open", "-gj", "-a", "Yacs"],
        ]
        for command in attempts:
            if (
                subprocess.run(
                    command,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                ).returncode
                == 0
            ):
                return
    elif os.name == "nt":
        local_appdata = os.getenv("LOCALAPPDATA", "").strip()
        program_files = os.getenv("ProgramFiles", "").strip()
        candidates = []
        if local_appdata:
            candidates.append(Path(local_appdata) / "Programs" / "Yacs" / "Yacs.exe")
        if program_files:
            candidates.append(Path(program_files) / "Yacs" / "Yacs.exe")
        for candidate in candidates:
            if candidate.is_file():
                os.startfile(candidate)  # type: ignore[attr-defined]
                return
    else:
        # The lower-case `yacs` command belongs to this package, so it must
        # never be treated as the desktop executable.
        executable = shutil.which("Yacs")
        candidates = [Path(executable)] if executable else []
        candidates.extend([Path("/opt/Yacs/yacs"), Path("/opt/yacs/Yacs")])
        for candidate in candidates:
            if candidate.is_file():
                subprocess.Popen(
                    [str(candidate)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
    raise YacsNotRunningError(
        "YACS is not running and the installed desktop application could not be launched."
    )


def wait_deadline(timeout: float | None) -> float | None:
    if timeout is None:
        return None
    return time.monotonic() + max(0.0, float(timeout))
