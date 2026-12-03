"""Optional smoke test against the real public APIs.

Skipped by default. Run with ``uv run pytest --live -m live``. Needs network access; set
``NCBI_EMAIL`` / ``NCBI_API_KEY`` to be a good NCBI citizen.
"""

from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from biomed_mcp import clinicaltrials, europepmc, openfda, pubmed, uniprot
from biomed_mcp.errors import NotFoundError

CALLS: dict[str, Callable[[], Awaitable[Any]]] = {
    "pubmed": lambda: pubmed.search_pubmed("CRISPR base editing", max_results=2),
    "europepmc": lambda: europepmc.search_europepmc("CRISPR base editing", max_results=2),
    "clinicaltrials": lambda: clinicaltrials.search_clinical_trials(
        condition="asthma", status="RECRUITING", max_results=2
    ),
    "uniprot": lambda: uniprot.get_protein("P01308", max_sequence_length=20),
    "openfda": lambda: openfda.get_drug_label("ibuprofen", max_section_chars=200),
}


@pytest.mark.live
@pytest.mark.parametrize("source", list(CALLS))
async def test_live_smoke(source: str) -> None:
    result = await CALLS[source]()

    records = getattr(result, "results", [result])
    assert records, f"{source} returned no records"
    assert all(record.url.startswith("https://") for record in records)


@pytest.mark.live
async def test_live_europepmc_open_access_search_to_full_text() -> None:
    """The field names, OA filter, cursor and JATS parsing hold up against the real API."""
    first = await europepmc.search_europepmc(
        "CRISPR base editing", max_results=3, open_access_only=True
    )
    assert first.total_count > 0
    assert first.next_cursor, "expected a cursor for the next page"
    assert all(hit.is_open_access for hit in first.results)
    assert any(hit.abstract for hit in first.results)

    second = await europepmc.search_europepmc(
        "CRISPR base editing", max_results=3, open_access_only=True, cursor=first.next_cursor
    )
    assert {hit.id for hit in second.results}.isdisjoint(hit.id for hit in first.results)

    pmcid = next(hit.pmcid for hit in first.results if hit.pmcid)
    article = await europepmc.get_europepmc_full_text(pmcid, max_chars=3000)
    assert article.title != "(untitled)"
    assert article.outline, "expected numbered body sections"
    assert article.text.startswith(f"# {article.title}")
    assert len(article.text) <= 3000 + len(" … [truncated, 999,999 more characters]")

    section = article.outline[0].split(" ", 1)[0]
    part = await europepmc.get_europepmc_full_text(pmcid, sections=[section])
    assert f" {article.outline[0]}" in part.text


@pytest.mark.live
async def test_live_europepmc_missing_full_text_is_not_found() -> None:
    with pytest.raises(NotFoundError):
        await europepmc.get_europepmc_full_text("PMC999999999")
