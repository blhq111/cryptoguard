class CryptoGuardError(Exception):
    """Base application error."""


class PolicyDenied(CryptoGuardError):
    """The tool gateway denied an operation before execution."""


class ValidationError(CryptoGuardError):
    """Input or output failed deterministic validation."""


class BudgetExceeded(CryptoGuardError):
    """A deterministic execution budget was exhausted."""


class RecoverableToolError(CryptoGuardError):
    """A read-only tool failed and may be retried."""


class NoDataError(CryptoGuardError):
    """The requested asset or source has no data. Never retried, never interpolated."""


class SourceUnavailable(CryptoGuardError):
    """An external read-only source is unreachable. Explicit degradation, never silent."""


class InvalidTransition(CryptoGuardError):
    """The requested state transition is not permitted."""
