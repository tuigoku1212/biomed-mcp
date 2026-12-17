"""MCP server: registers the data-source functions as read-only tools and runs over stdio.

Tool names, input schemas and descriptions come straight from the functions in the source
modules (their signatures and docstrings), so this file only wires them up.
"""

import functools
import inspect
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from biomed_mcp import __version__, clinicaltrials, europepmc, openfda, pubmed, quotes, uniprot
from biomed_mcp.errors import BiomedError

logger = logging.getLogger(__name__)

# httpx/httpcore log full request URLs at INFO level. Those URLs carry NCBI/openFDA API keys as
# query parameters, so keep these loggers quiet to avoid writing secrets to client log files.
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

INSTRUCTIONS = """\
Read-only tools over public biomedical sources: PubMed and Europe PMC (literature, including \
open-access full text and preprints), ClinicalTrials.gov (registered studies), UniProt (proteins) \
and openFDA (US drug labels).
- Prefer these tools over memory for biomedical facts, and cite the `url` of every record used.
- Search tools return compact summaries; fetch a single record (abstract, full text, trial, \
protein, label) before relying on its details.
- Before quoting a paper, check the passage with `verify_quote`, and quote the source's own \
wording when it differs.
- Long text is truncated and marked '[truncated ...]'; follow the URL for the full record. For \
full text, use the returned `outline` and request only the `sections` you need.
- Errors come back as plain-language messages; fix the arguments or retry as they suggest.
- Outputs are research aids, not medical advice."""

TOOLS: list[tuple[Callable[..., Awaitable[Any]], str]] = [
    (pubmed.search_pubmed, "Search PubMed"),
    (pubmed.get_pubmed_abstract, "Get PubMed abstract"),
    (europepmc.search_europepmc, "Search Europe PMC"),
    (europepmc.get_europepmc_full_text, "Get Europe PMC full text"),
    (quotes.verify_quote, "Verify a quote against its paper"),
    (clinicaltrials.search_clinical_trials, "Search ClinicalTrials.gov"),
    (clinicaltrials.get_clinical_trial, "Get clinical trial"),
    (uniprot.search_proteins, "Search UniProt proteins"),
    (uniprot.get_protein, "Get UniProt protein"),
    (openfda.get_drug_label, "Get FDA drug label"),
]


def guarded(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """Turn any failure into a clear tool error for the model instead of a stack trace."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return await fn(*args, **kwargs)
        except BiomedError as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:
            logger.exception("Unhandled error in tool %s", fn.__name__)
            raise ToolError(
                f"Internal error in {fn.__name__} ({type(exc).__name__}). This is a bug in "
                "biomed-mcp, not a problem with your arguments; try a different tool or query."
            ) from exc

    return wrapper


def create_server() -> FastMCP:
    """Build the FastMCP server with all tools registered."""
    server = FastMCP(
        "biomed-mcp",
        instructions=INSTRUCTIONS,
        website_url="https://github.com/tuigoku1212/biomed-mcp",
    )
    for fn, title in TOOLS:
        server.add_tool(
            guarded(fn),
            title=title,
            description=inspect.cleandoc(fn.__doc__ or ""),
            annotations=ToolAnnotations(
                title=title,
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=True,
            ),
        )
    # FastMCP 1.x has no public setter; without this, clients see the SDK version instead.
    server._mcp_server.version = __version__
    return server


mcp = create_server()


def main() -> None:
    """Console-script entry point: serve the tools over stdio."""
    mcp.run("stdio")


if __name__ == "__main__":
    main()
