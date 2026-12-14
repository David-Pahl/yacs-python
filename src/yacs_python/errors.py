"""Public exceptions raised by :mod:`yacs_python`."""


class YacsError(RuntimeError):
    """Base class for YACS client failures."""


class YacsNotRunningError(YacsError):
    """Raised when no licensed YACS desktop automation session is available."""


class YacsConnectionError(YacsError):
    """Raised when a discovered YACS session cannot be reached safely."""


class YacsAPIError(YacsError):
    """An error response from the YACS automation API."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "api_error",
        status: int | None = None,
        details: dict | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = dict(details or {})


class YacsJobFailed(YacsError):
    """Raised when a background YACS job fails."""


class YacsJobCancelled(YacsError):
    """Raised when a background YACS job is cancelled."""
