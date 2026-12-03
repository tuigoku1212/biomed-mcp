"""Error types raised by the data-source modules.

Every message is written to be shown to an LLM verbatim: it names the source, says what went
wrong in plain language and, where possible, what to try next. The MCP server turns these into
tool results with ``isError: true`` instead of crashing the session.
"""


class BiomedError(Exception):
    """Base class for all expected, user-facing failures."""

    def __init__(self, source: str, message: str) -> None:
        self.source = source
        self.message = message
        super().__init__(f"[{source}] {message}")


class InvalidInputError(BiomedError):
    """The arguments were rejected, either by local validation or by the upstream API."""


class NotFoundError(BiomedError):
    """The requested record does not exist in the data source."""


class UpstreamError(BiomedError):
    """The data source timed out, rate-limited us, failed or returned something unexpected."""
