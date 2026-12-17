"""Optional smoke test against the real public APIs.

Skipped by default. Run with ``uv run pytest --live -m live``. Needs network access; set
``NCBI_EMAIL`` / ``NCBI_API_KEY`` to be a good NCBI citizen.
"""

from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from biomed_mcp import clinicaltrials, europepmc, openfda, pubmed, quotes, uniprot
from biomed_mcp.errors import NotFoundError, UpstreamError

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


async def _europepmc(call: Awaitable[Any]) -> Any:
    """Run a Europe PMC call; skip (not fail) when the service itself is down or too slow.

    Europe PMC regularly answers with 502/503 or takes over a minute; that says nothing about
    this code. Shape and parsing problems still fail the test.
    """
    try:
        return await call
    except UpstreamError as exc:
        if "not valid JSON" in exc.message or "Unexpected" in exc.message:
            raise
        pytest.skip(f"Europe PMC unavailable: {exc}")


@pytest.mark.live
async def test_live_europepmc_open_access_search_to_full_text() -> None:
    """The field names, OA filter, cursor and JATS parsing hold up against the real API."""
    query = "CRISPR base editing"
    first = await _europepmc(
        europepmc.search_europepmc(query, max_results=5, open_access_only=True)
    )
    assert first.total_count > 0
    assert first.next_cursor, "expected a cursor for the next page"
    assert all(hit.is_open_access for hit in first.results)

    second = await _europepmc(
        europepmc.search_europepmc(
            query, max_results=5, open_access_only=True, cursor=first.next_cursor
        )
    )
    assert {hit.id for hit in second.results}.isdisjoint(hit.id for hit in first.results)

    with_abstracts = await _europepmc(
        europepmc.search_europepmc(query, max_results=2, include_abstracts=True)
    )
    assert any(hit.abstract for hit in with_abstracts.results)

    # Some open-access hits are short notices (corrections, errata) with no sections, so use
    # the first one that has a body outline.
    article = None
    for pmcid in [hit.pmcid for hit in first.results if hit.pmcid][:3]:
        candidate = await _europepmc(europepmc.get_europepmc_full_text(pmcid, max_chars=3000))
        assert candidate.title != "(untitled)"
        assert candidate.text.startswith(f"# {candidate.title}")
        assert len(candidate.text) <= 3000 + len(" … [truncated, 999,999 more characters]")
        if candidate.outline:
            article = candidate
            break
    if article is None:
        pytest.skip("none of the first open-access hits has body sections")

    section = article.outline[0].split(" ", 1)[0]
    part = await _europepmc(europepmc.get_europepmc_full_text(article.pmcid, sections=[section]))
    assert f" {article.outline[0]}" in part.text


@pytest.mark.live
async def test_live_europepmc_missing_full_text_is_explained() -> None:
    # Europe PMC answers a missing PMCID with 404 or with an HTML 5xx page; either way the
    # message must point the model at the open-access flag.
    with pytest.raises((NotFoundError, UpstreamError)) as info:
        await europepmc.get_europepmc_full_text("PMC999999999")
    assert "is_open_access" in str(info.value)


@pytest.mark.live
async def test_live_verify_quote_finds_words_copied_from_a_real_abstract() -> None:
    hits = await pubmed.search_pubmed("CRISPR base editing", max_results=5)
    for hit in hits.results:
        record = await pubmed.get_pubmed_abstract(hit.pmid)
        words = (record.abstract or "").split("\n\n")[0].split()
        if len(words) >= 20:
            break
    else:
        pytest.skip("none of the first hits has an abstract")
    quote = " ".join(words[8:20])  # clear of a leading "BACKGROUND:"-style label

    result = await quotes.verify_quote(record.pmid, quote, include_full_text=False)

    assert result.verdict == "verbatim", result.note
    assert result.best_match.location.startswith("abstract")
    assert result.url == record.url
