"""Domain errors raised by the service layer.

Services raise these; the MCP tool layer turns them into ToolError messages the model
reads. So every message must be safe to show (no other user's private data) and
should say how to fix the problem, e.g. "Only the host can run the draw".
"""


class DomainError(Exception):
    """Base class for every expected, user-facing error."""


class Unauthenticated(DomainError):
    """We can't tell who is calling (missing or unknown token)."""


class NotFound(DomainError):
    """The thing doesn't exist - OR the caller isn't allowed to know it exists.

    Non-members get NotFound (not Forbidden) for an event, so IDs can't be probed.
    """


class Forbidden(DomainError):
    """The caller can see the thing but may not do this (e.g. a guest editing the event)."""


class Conflict(DomainError):
    """The action clashes with the current state (e.g. Secret Santa already drawn)."""


class RateLimited(DomainError):
    """Too many attempts in a short time (e.g. wrong invite codes): wait, then retry."""


class InvalidInput(DomainError):
    """The input itself is wrong (e.g. a negative amount, a bad date)."""


class StartupError(Exception):
    """At startup, not from a tool: the database can't be brought up to date (db.init_db).
    The CLI shows the message as one "Error:" line and stops."""


class DatabaseTooOld(StartupError):
    """The database predates migrations and can't be adopted."""


class MigrationFailed(StartupError):
    """A migration was rolled back (e.g. it left rows pointing at nothing)."""
