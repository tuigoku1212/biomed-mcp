import pytest
from pydantic import ValidationError

from biomed_mcp.errors import InvalidInputError, NotFoundError, UpstreamError
from biomed_mcp.pubmed import _limiter_for, get_pubmed_abstract, search_pubmed
from biomed_mcp.pubmed import ncbi_limiter as real_ncbi_limiter  # conftest patches the module attr
from tests.conftest import load_bytes, load_json

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
ESEARCH = f"{EUTILS}/esearch.fcgi"
ESUMMARY = f"{EUTILS}/esummary.fcgi"
EFETCH = f"{EUTILS}/efetch.fcgi"


# --- search_pubmed -----------------------------------------------------------------------------


async def test_search_returns_compact_citable_summaries(respx_mock):
    esearch = respx_mock.get(ESEARCH).respond(json=load_json("pubmed_esearch.json"))
    esummary = respx_mock.get(ESUMMARY).respond(json=load_json("pubmed_esummary.json"))

    result = await search_pubmed("  CAR-T cytokine release syndrome ", max_results=3)

    params = esearch.calls.last.request.url.params
    assert params["db"] == "pubmed"
    assert params["term"] == "CAR-T cytokine release syndrome"
    assert params["retmax"] == "3"
    assert params["sort"] == "relevance"
    assert params["tool"] == "biomed-mcp"
    assert "email" not in params
    assert "api_key" not in params
    assert esummary.calls.last.request.url.params["id"] == "90000001,90000002,90000003"

    assert result.source == "PubMed"
    assert result.total_count == 1873
    assert result.returned == 3
    assert result.query_translation.startswith('"CAR-T"[All Fields]')

    first = result.results[0]
    assert first.pmid == "90000001"
    assert first.title.startswith("Early cytokine release syndrome")
    assert first.journal == "Journal of example immunotherapy"
    assert first.pub_date == "2024 Mar"
    assert first.doi == "10.5555/example.2024.008123"
    assert first.pmcid == "PMC9900001"
    assert first.url == "https://pubmed.ncbi.nlm.nih.gov/90000001/"
    assert first.authors == [
        "Nguyen AT",
        "Okafor BC",
        "Lindqvist E",
        "Moreau P",
        "Tanaka H",
        "Silva RM",
    ]
    assert first.author_count == 8

    review = result.results[1]
    assert review.authors[0] == "Example CAR-T Toxicity Consortium"
    assert review.publication_types == ["Journal Article", "Review"]
    assert review.pmcid is None

    third = result.results[2]
    assert third.title.startswith("Serum IL-6 kinetics and in vitro cytokine")  # markup removed
    assert third.journal == "Example Cell Ther"  # falls back to the abbreviation
    assert third.doi is None


async def test_search_sends_ncbi_identity_and_date_filter(respx_mock, monkeypatch):
    monkeypatch.setenv("NCBI_EMAIL", "dev@example.org")
    monkeypatch.setenv("NCBI_API_KEY", "test-key")
    route = respx_mock.get(ESEARCH).respond(json=load_json("pubmed_esearch_empty.json"))

    result = await search_pubmed("zzqqxxnotaword", since_year=2020, sort="date")

    params = route.calls.last.request.url.params
    assert params["email"] == "dev@example.org"
    assert params["api_key"] == "test-key"
    assert (params["datetype"], params["mindate"], params["maxdate"]) == ("pdat", "2020", "3000")
    assert params["sort"] == "pub_date"
    # No hits means no esummary call (respx would fail the test on an unmocked request).
    assert result.total_count == 0
    assert result.results == []
    assert "2020%3A3000%5Bdp%5D" in result.search_url
    assert result.search_url.endswith("&sort=date")


async def test_search_skips_records_esummary_cannot_return(respx_mock):
    summaries = load_json("pubmed_esummary.json")
    summaries["result"]["90000002"] = {"uid": "90000002", "error": "cannot get document summary"}
    respx_mock.get(ESEARCH).respond(json=load_json("pubmed_esearch.json"))
    respx_mock.get(ESUMMARY).respond(json=summaries)

    result = await search_pubmed("CAR-T cytokine release syndrome", max_results=3)

    assert [a.pmid for a in result.results] == ["90000001", "90000003"]
    assert result.returned == 2


async def test_search_reports_query_errors(respx_mock):
    respx_mock.get(ESEARCH).respond(json={"esearchresult": {"ERROR": "Invalid query syntax"}})

    with pytest.raises(InvalidInputError, match="Invalid query syntax"):
        await search_pubmed("((broken")


async def test_search_explains_ncbi_misuse_redirect(respx_mock):
    misuse = "https://misuse.ncbi.nlm.nih.gov/error/abuse.shtml"
    respx_mock.get(ESEARCH).respond(302, headers={"Location": misuse})
    respx_mock.get(misuse).respond(200, html="<html><body>Access denied</body></html>")

    with pytest.raises(UpstreamError, match="misuse page"):
        await search_pubmed("CRISPR")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"query": "x"},
        {"query": "CRISPR", "max_results": 0},
        {"query": "CRISPR", "max_results": 51},
        {"query": "CRISPR", "since_year": 1700},
        {"query": "CRISPR", "sort": "citations"},
    ],
)
async def test_search_validates_arguments(kwargs):
    with pytest.raises(ValidationError):
        await search_pubmed(**kwargs)


# --- get_pubmed_abstract -----------------------------------------------------------------------


async def test_get_abstract_parses_structured_abstract(respx_mock):
    route = respx_mock.get(EFETCH).respond(
        content=load_bytes("pubmed_efetch.xml"), headers={"Content-Type": "text/xml"}
    )

    record = await get_pubmed_abstract("PMID: 90000001")

    params = route.calls.last.request.url.params
    assert (params["id"], params["rettype"], params["retmode"]) == ("90000001", "abstract", "xml")
    assert record.title.startswith("Early cytokine release syndrome")
    assert record.abstract.startswith("BACKGROUND: Cytokine release syndrome (CRS)")
    assert record.abstract.count("\n\n") == 3  # four labelled sections
    assert "baseline tumour burden" in record.abstract  # whitespace collapsed
    assert "grade ≥3 events" in record.abstract  # character references decoded
    assert "(p<0.001) and CD4+ expansion" in record.abstract  # inline markup flattened
    assert record.authors == ["Nguyen AT", "Okafor BC", "Example CAR-T Outcomes Network"]
    assert record.journal == "Journal of example immunotherapy"
    assert record.pub_date == "2024 Mar"
    assert record.doi == "10.5555/example.2024.008123"
    assert record.pmcid == "PMC9900001"
    assert record.full_text_url == "https://pmc.ncbi.nlm.nih.gov/articles/PMC9900001/"
    assert record.url == "https://pubmed.ncbi.nlm.nih.gov/90000001/"
    assert record.publication_types == ["Journal Article", "Observational Study"]
    assert record.mesh_terms == [
        "Cytokine Release Syndrome",
        "Immunotherapy, Adoptive",
        "Interleukin-6",
    ]
    assert record.keywords == ["CAR T-cell therapy", "cytokine release syndrome"]


async def test_get_abstract_accepts_integer_pmid(respx_mock):
    respx_mock.get(EFETCH).respond(content=load_bytes("pubmed_efetch.xml"))

    record = await get_pubmed_abstract(90000001)

    assert record.pmid == "90000001"


async def test_get_abstract_reports_missing_records(respx_mock):
    respx_mock.get(EFETCH).respond(content=load_bytes("pubmed_efetch_empty.xml"))

    with pytest.raises(NotFoundError, match="PMID 90000099"):
        await get_pubmed_abstract("90000099")


@pytest.mark.parametrize("bad", ["abc", "12-34", "PMC9900001", "", "1234567890"])
async def test_get_abstract_rejects_invalid_pmids(bad):
    with pytest.raises(InvalidInputError, match="not a valid PMID"):
        await get_pubmed_abstract(bad)


@pytest.mark.parametrize(
    "payload",
    [
        b"<PubmedArticleSet><PubmedArticle>",  # truncated
        b'<!DOCTYPE x [<!ENTITY a "aaaa">]><PubmedArticleSet>&a;</PubmedArticleSet>',  # entities
    ],
)
async def test_get_abstract_rejects_malformed_or_unsafe_xml(respx_mock, payload):
    respx_mock.get(EFETCH).respond(content=payload)

    with pytest.raises(UpstreamError, match="malformed XML"):
        await get_pubmed_abstract("90000001")


# --- NCBI etiquette ----------------------------------------------------------------------------


def test_ncbi_rate_limit_depends_on_api_key(monkeypatch):
    assert real_ncbi_limiter().rate == 3.0
    assert real_ncbi_limiter() is real_ncbi_limiter()  # one shared limiter per process

    monkeypatch.setenv("NCBI_API_KEY", "test-key")
    assert real_ncbi_limiter().rate == 10.0
    assert real_ncbi_limiter() is _limiter_for(10.0)
