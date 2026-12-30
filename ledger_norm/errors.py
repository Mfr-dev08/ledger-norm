"""Exceptions that the CLI reports to the user without a traceback."""


class LedgerError(Exception):
    """Base class for expected, user-facing failures."""


class ConfigError(LedgerError):
    """A profile or rules file is missing, malformed, or contradictory."""


class AmountError(LedgerError):
    """A monetary value could not be read exactly."""


class StatementError(LedgerError):
    """A bank statement could not be read or contains invalid rows."""


class DatabaseError(LedgerError):
    """The ledger database is missing, foreign, or incompatible."""
