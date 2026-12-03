"""biomed-mcp: typed, citable MCP tools over public biomedical data sources."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("biomed-mcp")
except PackageNotFoundError:  # pragma: no cover - only when running from a raw checkout
    __version__ = "0.0.0"

__all__ = ["__version__"]
