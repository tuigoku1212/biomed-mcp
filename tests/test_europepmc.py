import pytest
from pydantic import ValidationError

from biomed_mcp.errors import InvalidInputError, NotFoundError, UpstreamError
from biomed_mcp.europepmc import (
    MAX_ABSTRACT_CHARS,
    get_europepmc_full_text,
    search_europepmc,
)
from tests.conftest import load_bytes, load_json

API = "https://www.ebi.ac.uk/europepmc/webservices/rest"
SEARCH = f"{API}/search"
FULL_TEXT = f"{API}/PMC9900011/fullTextXML"
MARKER = " … [truncated, "


@pytest.fixture
def article(respx_mock):
    return respx_mock.get(FULL_TEXT).respond(
        content=load_bytes("europepmc_fulltext.xml"), headers={"Content-Type": "application/xml"}
    )


# --- search_europepmc --------------------------------------------------------------------------


async def test_search_returns_compact_citable_records(respx_mock):
    route = respx_mock.get(SEARCH).respond(json=load_json("europepmc_search_core.json"))

    result = await search_europepmc("  CAR-T IL-6 kinetics ", max_results=3, include_abstracts=True)

    params = route.calls.last.request.url.params
    assert params["query"] == "CAR-T IL-6 kinetics"
    assert (params["format"], params["resultType"]) == ("json", "core")
    assert (params["pageSize"], params["cursorMark"]) == ("3", "*")

    assert result.source == "Europe PMC"
    assert result.total_count == 57
    assert result.returned == 3
    assert result.next_cursor == "AoIIP4AAACg5MDAwMDAxMw=="
    assert result.search_url == "https://europepmc.org/search?query=CAR-T%20IL-6%20kinetics"

    first = result.results[0]
    assert (first.id, first.source, first.pmid, first.pmcid) == (
        "90000011",
        "MED",
        "90000011",
        "PMC9900011",
    )
    assert first.doi == "10.5555/example.2025.010011"
    assert first.title.startswith("Serum IL-6 kinetics after CD19-directed CAR T-cell infusion: a ")
    assert "<i>" not in first.title
    assert first.authors == [
        "Nguyen AT",
        "Okafor BC",
        "Lindqvist E",
        "Moreau P",
        "Tanaka H",
        "Silva RM",
    ]
    assert first.author_count == 8
    assert first.journal == "Journal of example immunotherapy"
    assert first.year == 2025
    assert first.is_open_access is True
    assert first.url == "https://europepmc.org/article/MED/90000011"
    # Structured HTML abstract: headings become labels, markup and entities are cleaned up.
    assert first.abstract.startswith("Background: Cytokine release syndrome (CRS) is the most")
    assert "Methods: We simulated 120 adults" in first.abstract
    assert "grade ≥3 CRS in a synthetic cohort" in first.abstract
    assert MARKER in first.abstract
    assert len(first.abstract.split(MARKER)[0]) <= MAX_ABSTRACT_CHARS

    closed = result.results[1]
    assert closed.is_open_access is False
    assert closed.pmcid is None
    assert closed.journal == "Example Cell Ther"  # falls back to the abbreviation
    assert closed.year == 2024  # from journalInfo when pubYear is missing
    assert closed.abstract == "A short, unstructured abstract with escaped markup."

    preprint = result.results[2]
    assert (preprint.id, preprint.source, preprint.pmid) == ("PPR900013", "PPR", None)
    assert preprint.authors == ["Tanaka H", "Example Consortium"]
    assert preprint.journal == "Example Preprint Server"
    assert preprint.abstract is None
    assert preprint.url == "https://europepmc.org/article/PPR/PPR900013"


async def test_open_access_lite_search_with_cursor(respx_mock):
    cursor = "AoIIP4AAACg5MDAwMDAxMw=="
    route = respx_mock.get(SEARCH).respond(json=load_json("europepmc_search_lite.json"))

    result = await search_europepmc(
        "CAR-T IL-6 kinetics",
        max_results=3,
        open_access_only=True,
        include_abstracts=False,
        cursor=cursor,
    )

    params = route.calls.last.request.url.params
    assert params["query"] == "(CAR-T IL-6 kinetics) AND OPEN_ACCESS:y AND HAS_FT:y"
    assert params["resultType"] == "lite"
    assert params["cursorMark"] == cursor
    assert result.query == params["query"]
    assert result.next_cursor is None  # last page: fewer hits than requested, cursor unchanged

    record = result.results[0]
    assert (record.id, record.source, record.pmid, record.pmcid) == (
        "PMC9900014",
        "PMC",
        None,
        "PMC9900014",
    )
    assert record.authors == ["Silva RM", "Haddad L", "Moreau P"]  # from the byline string
    assert record.author_count == 3
    assert record.journal == "Journal of example immunotherapy"
    assert record.year == 2025
    assert record.abstract is None
    assert record.url == "https://europepmc.org/article/PMC/PMC9900014"
    assert all(r.is_open_access for r in result.results)


async def test_search_skips_records_without_ids_and_handles_no_hits(respx_mock):
    respx_mock.get(SEARCH).respond(
        json={
            "hitCount": 1,
            "nextCursorMark": "*",
            "resultList": {
                "result": [
                    {"source": "MED", "title": "no id"},
                    "junk",
                    {"id": "1", "source": "MED"},
                ]
            },
        }
    )
    odd = await search_europepmc("odd records")

    respx_mock.get(SEARCH).respond(json={"version": "6.9", "hitCount": 0})
    empty = await search_europepmc("zzqqxxnotaword")

    (bare,) = odd.results
    assert (bare.title, bare.authors, bare.author_count, bare.year) == ("(untitled)", [], 0, None)
    assert (empty.total_count, empty.results, empty.next_cursor) == (0, [], None)


@pytest.mark.parametrize("payload", [[], {"resultList": []}, {"resultList": {"result": {}}}])
async def test_search_rejects_unexpected_response_shapes(respx_mock, payload):
    respx_mock.get(SEARCH).respond(json=payload)

    with pytest.raises(UpstreamError, match="Unexpected search response format"):
        await search_europepmc("CRISPR")


async def test_search_surfaces_rejected_queries(respx_mock):
    respx_mock.get(SEARCH).respond(400, text="Invalid query syntax near 'AND AND'")

    with pytest.raises(InvalidInputError, match="Invalid query syntax"):
        await search_europepmc("CRISPR AND AND")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"query": "x"},
        {"query": "CRISPR", "max_results": 0},
        {"query": "CRISPR", "max_results": 51},
        {"query": "CRISPR", "cursor": "abc&pageSize=1000"},
        {"query": "CRISPR", "cursor": "A" * 501},
    ],
)
async def test_search_validates_arguments(kwargs):
    with pytest.raises(ValidationError):
        await search_europepmc(**kwargs)


# --- get_europepmc_full_text -------------------------------------------------------------------


async def test_full_text_is_clean_sectioned_text(article):
    result = await get_europepmc_full_text("pmc9900011")

    assert article.called
    assert result.source == "Europe PMC"
    assert (result.pmcid, result.pmid) == ("PMC9900011", "90000011")
    assert result.doi == "10.5555/example.2025.010011"
    assert result.title == (
        "Serum IL-6 kinetics after CD19-directed CAR T-cell infusion: a synthetic cohort study"
    )
    assert result.journal == "Journal of Example Immunotherapy"
    assert result.year == 2025
    assert result.license == "https://creativecommons.org/licenses/by/4.0/"
    assert result.url == "https://europepmc.org/article/PMC/PMC9900011"
    assert result.truncated is False
    assert result.total_chars == len(result.text)
    assert result.outline == [
        "1 Introduction",
        "2 Methods",
        "2.1 Synthetic cohort",
        "2.2 Statistical analysis",
        "2.2.1 Sensitivity analyses",
        "3 Results",
        "3.1 Predictors of severe CRS",
        "4 Discussion",
        "5 Acknowledgements",
        "6 Footnotes",
    ]  # the empty "Supplementary material" section is dropped

    text = result.text
    assert text.startswith(f"# {result.title}\n\n## Abstract\n\nBackground: Cytokine release")
    assert "\n\nMethods: We simulated 120 adults" in text  # structured abstract keeps labels
    assert "plain-language summary" not in text  # secondary abstracts are skipped
    headings = [line for line in text.splitlines() if line.startswith("#")]
    assert headings == [
        f"# {result.title}",
        "## Abstract",
        "## 1 Introduction",
        "## 2 Methods",
        "### 2.1 Synthetic cohort",
        "### 2.2 Statistical analysis",
        "#### 2.2.1 Sensitivity analyses",
        "## 3 Results",
        "### 3.1 Predictors of severe CRS",
        "## 4 Discussion",
        "## 5 Acknowledgements",
        "## 6 Footnotes",
    ]
    assert "in most patients [1,2]. Interleukin-6" in text  # citations stay inline
    assert "who met two criteria: age 18 years or older; one prior line" in text
    assert "(1) $$\\log C(t) = \\alpha + \\beta t$$" in text  # LaTeX preferred, preamble dropped
    assert "where t is days since infusion." in text
    assert "(Table 1).\n\nAn untitled subsection whose paragraphs belong to Results." in text
    assert "Box 1. Key points\n\nEarly IL-6 monitoring is feasible." in text
    assert "The authors declare no competing interests." in text
    # Tables, figures, file links and references are left out by default.
    for absent in ("Median age, years", "[Figure", "Study flow", "Data S1", "## References"):
        assert absent not in text


async def test_full_text_can_include_tables_figures_and_references(article):
    result = await get_europepmc_full_text(
        "PMC9900011", include_tables_and_figures=True, include_references=True
    )

    text = result.text
    assert (
        "[Table 1] Baseline characteristics.\n"
        "Characteristic | Value\n"
        "Median age, years | 61\n"
        "Grade ≥3 CRS, n (%) | 14 (12)\n"
        "Synthetic values."
    ) in text
    assert "[Figure 1] IL-6 over time. Median serum IL-6 by CRS grade." in text
    assert result.outline[-1] == "7 Figures and tables"
    assert "## 7 Figures and tables\n\n[Figure 2] Study flow diagram." in text
    assert text.endswith(
        "## References\n\n"
        "[1] Example A. A synthetic reference on CRS grading. J Example Immunother. "
        "2020;8:1\u20139.\n"
        "[2] Sample B IL-6 as a biomarker in a test dataset Example Cell Ther 2022 3 10"
    )


async def test_full_text_section_filter_by_title_number_or_abstract(article):
    methods = await get_europepmc_full_text("PMC9900011", sections="METHODS")
    picked = await get_europepmc_full_text("PMC9900011", sections=["abstract", "3.1", "ack"])

    assert [line for line in methods.text.splitlines() if line.startswith("#")] == [
        f"# {methods.title}",
        "## 2 Methods",
        "### 2.1 Synthetic cohort",
        "### 2.2 Statistical analysis",
        "#### 2.2.1 Sensitivity analyses",
    ]
    assert "Background:" not in methods.text  # abstract only when asked for
    assert methods.outline[0] == "1 Introduction"  # the outline always lists everything
    assert methods.total_chars == len(methods.text)

    assert [line for line in picked.text.splitlines() if line.startswith("#")] == [
        f"# {picked.title}",
        "## Abstract",
        "### 3.1 Predictors of severe CRS",
        "## 5 Acknowledgements",
    ]
    assert "71% of simulated patients" not in picked.text  # parent section text not included


async def test_full_text_outline_numbers_match_exactly(article):
    discussion = await get_europepmc_full_text("PMC9900011", sections=["4."])
    nested = await get_europepmc_full_text("PMC9900011", sections=["2.2.1", "1"])

    assert [line for line in discussion.text.splitlines() if line.startswith("##")] == [
        "## 4 Discussion"
    ]
    # "1" selects section 1 only, not every section with a 1 in its number or title.
    assert [line for line in nested.text.splitlines() if line.startswith("##")] == [
        "## 1 Introduction",
        "#### 2.2.1 Sensitivity analyses",
    ]


async def test_full_text_reports_sections_that_do_not_exist(article):
    with pytest.raises(InvalidInputError) as info:
        await get_europepmc_full_text("PMC9900011", sections=["limitations"])

    message = str(info.value)
    assert "No section of PMC9900011 matches ['limitations']" in message
    assert "Available sections: 1 Introduction; 2 Methods; 2.1 Synthetic cohort" in message


async def test_full_text_respects_the_character_budget(article):
    result = await get_europepmc_full_text("PMC9900011", max_chars=1000)

    assert result.truncated is True
    assert result.total_chars > 1000
    body, marker = result.text.split(MARKER)
    assert len(body) <= 1000
    assert marker == f"{result.total_chars - len(body):,} more characters]"
    assert result.text.startswith(f"# {result.title}")


async def test_full_text_not_open_access_is_a_helpful_not_found(respx_mock):
    respx_mock.get(f"{API}/PMC9900012/fullTextXML").respond(404, content=b"")

    with pytest.raises(NotFoundError) as info:
        await get_europepmc_full_text("PMC9900012")

    message = str(info.value)
    assert message.startswith("[Europe PMC] Europe PMC has no open-access full text for PMC9900012")
    assert "is_open_access" in message
    assert "get_pubmed_abstract" in message


async def test_search_defaults_to_the_fast_lite_result_type(respx_mock):
    route = respx_mock.get(SEARCH).respond(json=load_json("europepmc_search_lite.json"))

    await search_europepmc("CAR-T IL-6 kinetics", max_results=3)

    assert route.calls.last.request.url.params["resultType"] == "lite"


async def test_full_text_server_error_mentions_missing_open_access(respx_mock):
    # Europe PMC answers some PMCIDs without open-access full text with an HTML 500 page.
    respx_mock.get(f"{API}/PMC9900012/fullTextXML").respond(500, html="<html>error</html>")

    with pytest.raises(UpstreamError) as info:
        await get_europepmc_full_text("PMC9900012")

    message = str(info.value)
    assert message.startswith("[Europe PMC] ")
    assert "is_open_access" in message
    assert "get_pubmed_abstract" in message


async def test_full_text_finds_references_inside_the_body(respx_mock):
    respx_mock.get(FULL_TEXT).respond(
        content=b"""<article><front><article-meta><title-group><article-title>T</article-title>
        </title-group></article-meta></front><body><sec><title>Results</title><p>Found.</p></sec>
        <sec><title>References</title><ref-list><ref><mixed-citation>Doe J. A study. 2024.
        </mixed-citation></ref></ref-list></sec></body></article>"""
    )

    result = await get_europepmc_full_text("PMC9900011", include_references=True)

    assert result.outline == ["1 Results"]
    assert "## References" in result.text
    assert "Doe J. A study. 2024." in result.text
    assert result.text.index("## 1 Results") < result.text.index("## References")


async def test_full_text_empty_body_is_not_found(respx_mock):
    respx_mock.get(FULL_TEXT).respond(200, content=b"  \n")

    with pytest.raises(NotFoundError, match="no open-access full text"):
        await get_europepmc_full_text("PMC9900011")


async def test_full_text_handles_minimal_and_older_jats_markup(respx_mock):
    respx_mock.get(FULL_TEXT).respond(
        content=b"""<articles><article xmlns:mml="http://www.w3.org/1998/Math/MathML">
        <front><journal-meta><journal-title>Example Letters</journal-title></journal-meta>
        <article-meta><permissions><license><license-p>Free to read under an example
        licence.</license-p></license></permissions>
        <abstract><title>Abstract</title><p>A plain abstract.</p></abstract></article-meta></front>
        <body><p>Loose paragraph with <alternatives><graphic/><mml:math><mml:mi>x</mml:mi>
        </mml:math></alternatives> inline.</p><sec><title>Only section</title><list>
        <list-item><p>one</p></list-item><list-item><p>two</p></list-item></list></sec></body>
        <back><sec><p>An untitled back-matter note.</p></sec><ref-list><ref><label>1</label></ref>
        <ref><mixed-citation> </mixed-citation></ref></ref-list></back></article></articles>"""
    )

    result = await get_europepmc_full_text("PMC9900011", include_references=True)

    assert result.title == "(untitled)"
    assert (result.pmid, result.doi, result.year) == (None, None, None)
    assert result.journal == "Example Letters"
    assert result.license == "Free to read under an example licence."
    assert result.outline == ["1 Only section", "2 Additional information"]
    assert result.text == (
        "# (untitled)\n\n## Abstract\n\nA plain abstract.\n\n"
        "Loose paragraph with x inline.\n\n## 1 Only section\n\n- one\n- two\n\n"
        "## 2 Additional information\n\nAn untitled back-matter note."
    )  # references without a citation are skipped, so no References section


async def test_full_text_without_front_matter(respx_mock):
    respx_mock.get(FULL_TEXT).respond(content=b"<article><body><p>Text only.</p></body></article>")

    result = await get_europepmc_full_text("PMC9900011")

    assert (result.title, result.journal, result.license, result.outline) == (
        "(untitled)",
        None,
        None,
        [],
    )
    assert result.text == "# (untitled)\n\nText only."


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (b"<article><body><p>cut off", "malformed XML"),
        (b'<!DOCTYPE x [<!ENTITY a "aaaa">]><article>&a;</article>', "malformed XML"),
        (b"<responseWrapper><error>unavailable</error></responseWrapper>", "no <article>"),
    ],
)
async def test_full_text_rejects_malformed_unsafe_or_unexpected_xml(respx_mock, payload, message):
    respx_mock.get(FULL_TEXT).respond(content=payload)

    with pytest.raises(UpstreamError, match=message):
        await get_europepmc_full_text("PMC9900011")


@pytest.mark.parametrize("bad", ["9900011", "PMID:90000011", "PMCabc", "PMC 9900011", "10.5555/x"])
async def test_full_text_rejects_non_pmcids(bad):
    with pytest.raises(InvalidInputError, match="is not a PMCID"):
        await get_europepmc_full_text(bad)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_chars": 999},
        {"max_chars": 100001},
        {"sections": ["  "]},
        {"sections": [f"part {i}" for i in range(21)]},
    ],
)
async def test_full_text_validates_arguments(kwargs):
    with pytest.raises(ValidationError):
        await get_europepmc_full_text("PMC9900011", **kwargs)
