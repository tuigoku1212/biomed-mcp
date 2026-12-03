"""Optional smoke test against the real public APIs.

Skipped by default. Run with ``uv run pytest --live -m live``. Needs network access; set
``NCBI_EMAIL`` / ``NCBI_API_KEY`` to be a good NCBI citizen.
"""

from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from biomed_mcp import clinicaltrials, openfda, pubmed, uniprot

CALLS: dict[str, Callable[[], Awaitable[Any]]] = {
    "pubmed": lambda: pubmed.search_pubmed("CRISPR base editing", max_results=2),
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
