"""Error types and the documented process exit codes."""

from __future__ import annotations

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_INVALID = 3
EXIT_DRIFT = 4
EXIT_CONFIRMATION = 5
EXIT_INTERRUPTED = 130

EXIT_NAMES = {
    EXIT_OK: "ok",
    EXIT_ERROR: "error",
    EXIT_USAGE: "usage",
    EXIT_INVALID: "invalid",
    EXIT_DRIFT: "drift",
    EXIT_CONFIRMATION: "confirmation-required",
    EXIT_INTERRUPTED: "interrupted",
}


class CliError(Exception):
    """User facing failure carrying a process exit code and optional hint.

    `data` merges extra keys into the JSON error document (a command that fails after
    doing work still reports what happened); `detail` adds lines to the text output.
    """

    exit_code = EXIT_ERROR

    def __init__(self, message: str, hint: str = "", exit_code: int = None, data: dict = None, detail=None):
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.data = dict(data or {})
        self.detail = list(detail or [])
        if exit_code is not None:
            self.exit_code = exit_code

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.message


class UsageError(CliError):
    exit_code = EXIT_USAGE


class ConfigError(CliError):
    exit_code = EXIT_INVALID


class SchemaError(CliError):
    exit_code = EXIT_INVALID


class InvalidError(CliError):
    exit_code = EXIT_INVALID


class DriftError(CliError):
    exit_code = EXIT_DRIFT


class ConfirmationError(CliError):
    exit_code = EXIT_CONFIRMATION


class SiblingUnavailableError(CliError):
    """A sibling scope module is missing or does not expose the agreed API."""

    exit_code = EXIT_ERROR
