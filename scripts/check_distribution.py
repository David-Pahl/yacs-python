"""Fail a release if its archives cross the public-client boundary."""

from __future__ import annotations

import sys
import tarfile
from pathlib import Path
from zipfile import ZipFile


FORBIDDEN_PARTS = {
    ".git",
    "abcd_circuits",
    "desktop",
    "yacs_floating_license_server",
    "yacs_license_server",
}
SDIST_ALLOWED_ROOTS = {
    "CHANGELOG.md",
    "LICENSE",
    "MANIFEST.in",
    "PKG-INFO",
    "README.md",
    "SECURITY.md",
    "pyproject.toml",
    "setup.cfg",
    "src",
    "tests",
}


def check_parts(name: str) -> None:
    parts = set(Path(name).parts)
    forbidden = sorted(parts & FORBIDDEN_PARTS)
    if forbidden:
        raise RuntimeError(f"{name}: forbidden archive path component {forbidden[0]!r}")


def check_wheel(path: Path) -> None:
    with ZipFile(path) as archive:
        names = archive.namelist()
        for name in names:
            check_parts(name)
            first = name.split("/", 1)[0]
            if first != "yacs_client" and not first.startswith("yacs_python-"):
                raise RuntimeError(f"{path.name}: unexpected wheel member {name!r}")
        metadata_name = next(
            name for name in names if name.endswith(".dist-info/METADATA")
        )
        metadata = archive.read(metadata_name).decode("utf-8")
        if "Requires-Dist:" in metadata:
            raise RuntimeError(
                f"{path.name}: the dependency-free client unexpectedly declares a dependency"
            )


def check_sdist(path: Path) -> None:
    with tarfile.open(path, "r:gz") as archive:
        for member in archive.getmembers():
            check_parts(member.name)
            if member.issym() or member.islnk():
                raise RuntimeError(
                    f"{path.name}: links are not permitted in the source distribution"
                )
            parts = Path(member.name).parts
            if len(parts) > 1 and parts[1] not in SDIST_ALLOWED_ROOTS:
                raise RuntimeError(
                    f"{path.name}: unexpected source member {member.name!r}"
                )


def main(argv: list[str]) -> int:
    distribution_directory = Path(argv[1] if len(argv) > 1 else "dist")
    wheels = sorted(distribution_directory.glob("*.whl"))
    sdists = sorted(distribution_directory.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise RuntimeError("expected exactly one wheel and one source distribution")
    check_wheel(wheels[0])
    check_sdist(sdists[0])
    print(f"checked {wheels[0].name} and {sdists[0].name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
