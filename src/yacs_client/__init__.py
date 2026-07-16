"""Public Python API for automating the licensed YACS desktop engine."""

from ._version import __version__
from .client import Desktop, Job
from .errors import (
    YacsAPIError,
    YacsConnectionError,
    YacsError,
    YacsJobCancelled,
    YacsJobFailed,
    YacsNotRunningError,
)

__all__ = [
    "Desktop",
    "Job",
    "YacsAPIError",
    "YacsConnectionError",
    "YacsError",
    "YacsJobCancelled",
    "YacsJobFailed",
    "YacsNotRunningError",
    "__version__",
]
