"""Command-line interface for the thin YACS desktop client."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .client import Desktop
from .errors import YacsError


def _read_json(path: str) -> dict:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not read JSON request {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise TypeError("The request must contain a JSON object.")
    return payload


def _write_json(payload: dict, path: str) -> None:
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if path == "-":
        sys.stdout.write(text)
    else:
        Path(path).write_text(text, encoding="utf-8")


def _progress(status: dict) -> None:
    progress = status.get("progress") or {}
    percent = float(progress.get("percent") or 0)
    message = progress.get("message") or status.get("status")
    print(f"{percent:6.1f}%  {message}", file=sys.stderr)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog="yacs", description="Automate the licensed YACS desktop engine."
    )
    result.add_argument(
        "--no-start",
        action="store_true",
        help="Do not launch YACS when it is not already running.",
    )
    result.add_argument(
        "--connect-timeout",
        type=float,
        default=60.0,
        help="Seconds to wait for the desktop engine.",
    )
    subparsers = result.add_subparsers(dest="command", required=True)
    subparsers.add_parser("status", help="Show the connected engine and API version.")
    subparsers.add_parser("openapi", help="Print the machine-readable API contract.")
    run = subparsers.add_parser(
        "run", help="Submit any supported operation using a JSON request payload."
    )
    run.add_argument("operation")
    run.add_argument("request")
    run.add_argument("--output", "-o", default="-")
    run.add_argument("--timeout", type=float)
    analyze = subparsers.add_parser(
        "analyze", help="Submit an existing YACS analysis request JSON document."
    )
    analyze.add_argument("request")
    analyze.add_argument("--output", "-o", default="-")
    analyze.add_argument("--timeout", type=float)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        with Desktop.connect(
            start=not args.no_start, timeout=args.connect_timeout
        ) as desktop:
            if args.command == "status":
                _write_json(desktop.info(), "-")
                return 0
            if args.command == "openapi":
                _write_json(desktop.openapi(), "-")
                return 0
            payload = _read_json(args.request)
            job = (
                desktop.analyze_payload(payload)
                if args.command == "analyze"
                else desktop.submit(args.operation, payload)
            )
            if args.output == "-":
                result = job.result(timeout=args.timeout, progress=_progress)
                _write_json(result, "-")
            else:
                job.download(args.output, timeout=args.timeout, progress=_progress)
            return 0
    except (YacsError, ValueError, TypeError, TimeoutError) as exc:
        print(f"yacs: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
