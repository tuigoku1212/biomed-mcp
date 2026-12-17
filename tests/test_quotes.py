import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from pydantic import ValidationError

from biomed_mcp.errors import InvalidInputError, NotFoundError, UpstreamError
from biomed_mcp.quotes import (
    APPROXIMATE_THRESHOLD,
    _abstract_paragraphs,
    _score,
    missing_numbers,
    normalize,
    verify_quote,
)
from biomed_mcp.server import mcp
from tests.conftest import load_bytes

EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
EUROPEPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"
CLOSED_FULL_TEXT = f"{EUROPEPMC}/PMC9900001/fullTextXML"
OPEN_FULL_TEXT = f"{EUROPEPMC}/PMC9900011/fullTextXML"
RESULTS_SENTENCE = (
    "CRS of any grade occurred in 71% of patients; grade ≥3 events were associated with higher "
    "peak IL-6 (p<0.001) and CD4+ expansion."
)
NOT_IN_PAPER = "IL-6 rose before clinical CRS in this synthetic cohort."


@pytest.fixture
def closed_article(respx_mock):
    """PMID 90000001: abstract in PubMed and a PMCID, but no open-access full text."""
    respx_mock.get(EFETCH).respond(content=load_bytes("pubmed_efetch.xml"))
    return respx_mock.get(CLOSED_FULL_TEXT).respond(404)


@pytest.fixture
def open_article(respx_mock):
    """PMID 90000011, whose open-access full text is PMC9900011."""
    respx_mock.get(EFETCH).respond(content=load_bytes("pubmed_efetch_open_access.xml"))
    return respx_mock.get(OPEN_FULL_TEXT).respond(content=load_bytes("europepmc_fulltext.xml"))


# --- Verdicts ----------------------------------------------------------------------------------


async def test_verbatim_quote_in_the_abstract_skips_the_full_text(closed_article):
    quote = (
        " \N{LEFT DOUBLE QUOTATION MARK}CRS of any grade occurred in 71% of\n"
        "patients\N{RIGHT DOUBLE QUOTATION MARK} "
    )

    result = await verify_quote("PMID: 90000001", quote)

    assert not closed_article.called  # an exact match in the abstract needs no full text
    assert result.verdict == "verbatim"
    assert result.similarity == 1.0
    assert result.quote == "CRS of any grade occurred in 71% of patients"
    assert result.best_match.text == RESULTS_SENTENCE
    assert result.best_match.location == "abstract (RESULTS)"
    assert result.checked == ["title", "abstract"]
    assert result.full_text_checked is False
    assert result.source == "PubMed"
    assert result.note == "The quote appears word for word in the abstract (RESULTS)."
    # The citation fields get_pubmed_abstract returns.
    assert (result.pmid, result.pmcid) == ("90000001", "PMC9900001")
    assert result.title.startswith("Early cytokine release syndrome after CD19-directed CAR")
    assert result.authors == ["Nguyen AT", "Okafor BC", "Example CAR-T Outcomes Network"]
    assert (result.journal, result.pub_date) == ("Journal of example immunotherapy", "2024 Mar")
    assert result.doi == "10.5555/example.2024.008123"
    assert result.url == "https://pubmed.ncbi.nlm.nih.gov/90000001/"
    assert result.full_text_url == "https://pmc.ncbi.nlm.nih.gov/articles/PMC9900001/"


@pytest.mark.parametrize(
    ("quote", "text", "location"),
    [
        (
            "Peak IL-6 above 1,000 pg/mL was the strongest predictor.",
            "Peak IL-6 above 1,000 pg/mL was the strongest predictor.",
            "full text: 3.1 Predictors of severe CRS",
        ),
        (  # across a sentence boundary: both sentences come back
            "in most patients [1,2]. Interleukin-6 (IL-6) is its best-studied",
            "Cytokine release syndrome follows CAR T-cell infusion in most patients [1,2]. "
            "Interleukin-6 (IL-6) is its best-studied marker.",
            "full text: 1 Introduction",
        ),
        (  # figure captions and tables are searched too
            "Median serum IL-6 by CRS grade",
            "Median serum IL-6 by CRS grade.",
            "full text: 3 Results",
        ),
    ],
)
async def test_verbatim_quote_in_the_full_text(open_article, quote, text, location):
    result = await verify_quote("90000011", quote)

    assert open_article.called
    assert result.verdict == "verbatim"
    assert result.best_match.text == text
    assert result.best_match.location == location
    assert result.checked == ["title", "abstract", "full text"]
    assert result.full_text_checked is True
    assert result.source == "PubMed and Europe PMC"
    assert result.pmcid == "PMC9900011"
    assert result.url == "https://pubmed.ncbi.nlm.nih.gov/90000011/"
    assert result.full_text_url == "https://europepmc.org/article/PMC/PMC9900011"


async def test_case_punctuation_and_typography_differences_are_approximate(open_article):
    quote = "peak IL\N{HYPHEN}6 above 1000 pg/mL was the strongest predictor"

    result = await verify_quote("90000011", quote, pmcid=" pmc9900011 ")

    assert result.verdict == "approximate"
    assert result.similarity == 1.0
    assert result.best_match.text == "Peak IL-6 above 1,000 pg/mL was the strongest predictor."
    assert result.best_match.location == "full text: 3.1 Predictors of severe CRS"
    assert "same words with different case, punctuation or typography" in result.note
    assert result.numbers_not_in_source == []
    assert "quote `best_match.text`" in result.note


async def test_changed_number_is_approximate_and_returns_the_source_wording(closed_article):
    result = await verify_quote("90000001", "CRS of any grade occurred in 17% of patients")

    assert closed_article.called  # no exact match in the abstract, so the full text was tried
    assert result.verdict == "approximate"
    assert APPROXIMATE_THRESHOLD <= result.similarity < 1.0
    assert result.best_match.text == RESULTS_SENTENCE
    assert result.best_match.location == "abstract (RESULTS)"
    assert result.full_text_checked is False
    assert result.numbers_not_in_source == ["17"]
    # The README shows this exact result; keep the two in step.
    assert result.note == (
        "Misquoted figure: the closest passage, in the abstract (RESULTS), is 98% similar but "
        "does not contain 17. Quote `best_match.text` with the source's numbers, not your "
        "wording. The full text was not searched (Europe PMC has no open-access full text for "
        "PMC9900001), so it may contain the exact wording. Read it before quoting: "
        "https://pmc.ncbi.nlm.nih.gov/articles/PMC9900001/."
    )


async def test_swapped_word_without_a_number_change_keeps_the_general_warning(closed_article):
    result = await verify_quote("90000001", "CRS of any grade occurred in 71% of all patients")

    assert result.verdict == "approximate"
    assert result.numbers_not_in_source == []
    assert "compare numbers, negations and qualifiers" in result.note


@pytest.mark.parametrize(
    ("quote", "source", "missing"),
    [
        ("in 17% of patients", "in 71% of patients", ["17"]),
        ("above 1000 pg/mL", "above 1,000 pg/mL", []),
        ("HR 0.62 (95% CI 0.41-0.93)", "HR 0.62 (95% CI 0.41-0.93)", []),
        ("HR 0.26 at 12 and 12 months", "HR 0.62 at 12 months", ["0.26"]),
        ("no figures here", "71%", []),
    ],
)
def test_missing_numbers(quote, source, missing):
    assert missing_numbers(quote, source) == missing


async def test_absent_quote_after_searching_the_full_text(open_article):
    result = await verify_quote("90000011", "Tocilizumab halved mortality in this cohort.")

    assert result.verdict == "not_found"
    assert result.similarity < APPROXIMATE_THRESHOLD
    assert result.best_match is not None  # closest passage, reported but not a match
    assert result.full_text_checked is True
    assert result.note.startswith(
        "The quote does not appear in the title, abstract or full text; the closest passage, in "
    )
    assert "Do not present it as a quotation from this paper." in result.note
    assert "not searched" not in result.note


@pytest.mark.parametrize(
    ("setup", "kwargs", "reason"),
    [
        ("missing", {}, "Europe PMC has no open-access full text for PMC9900001"),
        ("unavailable", {}, "Europe PMC did not return the full text of PMC9900001"),
        ("no_pmcid", {}, "PubMed lists no PubMed Central full text for this article"),
        ("missing", {"include_full_text": False}, "include_full_text is false"),
    ],
)
async def test_abstract_only_miss_does_not_claim_the_paper_lacks_the_quote(
    respx_mock, setup, kwargs, reason
):
    efetch = load_bytes("pubmed_efetch.xml")
    if setup == "no_pmcid":  # no full-text route at all: respx fails any request to it
        efetch = efetch.replace(b'<ArticleId IdType="pmc">PMC9900001</ArticleId>', b"")
    respx_mock.get(EFETCH).respond(content=efetch)
    full_text = respx_mock.get(CLOSED_FULL_TEXT).respond(404 if setup == "missing" else 503)

    result = await verify_quote("90000001", NOT_IN_PAPER, **kwargs)

    assert full_text.called is (setup != "no_pmcid" and "include_full_text" not in kwargs)
    assert result.verdict == "not_found"
    assert result.checked == ["title", "abstract"]
    assert result.full_text_checked is False
    assert result.source == "PubMed"
    note = result.note
    assert note.startswith("The quote does not appear in the title or abstract; ")
    assert f"The full text was not searched ({reason}" in note
    assert "this does not show that the paper lacks the passage" in note
    assert "Do not present" not in note


async def test_quote_found_only_in_the_full_text_is_not_a_miss(open_article):
    # The same quote as above, against the paper whose full text has it.
    result = await verify_quote("90000011", NOT_IN_PAPER)

    assert result.verdict == "verbatim"
    assert result.best_match.location == "full text: 4 Discussion"


# --- Errors ------------------------------------------------------------------------------------


async def test_pubmed_failures_raise_the_usual_errors(respx_mock):
    respx_mock.get(EFETCH).respond(500)
    with pytest.raises(UpstreamError, match=r"^\[PubMed\] The service returned HTTP 500"):
        await verify_quote("90000001", NOT_IN_PAPER)

    respx_mock.get(EFETCH).respond(content=load_bytes("pubmed_efetch_empty.xml"))
    with pytest.raises(NotFoundError, match="No PubMed journal article found for PMID 90000099"):
        await verify_quote("90000099", NOT_IN_PAPER)


async def test_fetch_errors_reach_the_model_as_tool_errors(respx_mock):
    respx_mock.get(EFETCH).respond(content=load_bytes("pubmed_efetch_empty.xml"))

    async with create_connected_server_and_client_session(mcp) as client:
        result = await client.call_tool("verify_quote", {"pmid": "90000099", "quote": NOT_IN_PAPER})

    assert result.isError is True
    assert "[PubMed] No PubMed journal article found for PMID 90000099" in result.content[0].text


async def test_tool_call_returns_structured_verdict(closed_article):
    async with create_connected_server_and_client_session(mcp) as client:
        result = await client.call_tool(
            "verify_quote", {"pmid": 90000001, "quote": "Early IL-6 monitoring may identify"}
        )

    assert result.isError is False
    assert result.structuredContent["verdict"] == "verbatim"
    assert result.structuredContent["best_match"]["location"] == "abstract (CONCLUSIONS)"
    assert result.structuredContent["url"] == "https://pubmed.ncbi.nlm.nih.gov/90000001/"


async def test_pmcid_of_another_paper_is_rejected(respx_mock):
    respx_mock.get(EFETCH).respond(content=load_bytes("pubmed_efetch.xml"))
    with pytest.raises(InvalidInputError, match="PMID 90000001 is linked to PMC9900001, not PMC99"):
        await verify_quote("90000001", NOT_IN_PAPER, pmcid="PMC9900011")

    # When PubMed lists no PMCID, the full text's own PMID is checked instead.
    efetch = load_bytes("pubmed_efetch.xml")
    efetch = efetch.replace(b'<ArticleId IdType="pmc">PMC9900001</ArticleId>', b"")
    respx_mock.get(EFETCH).respond(content=efetch)
    respx_mock.get(OPEN_FULL_TEXT).respond(content=load_bytes("europepmc_fulltext.xml"))
    with pytest.raises(InvalidInputError, match="PMC9900011 is the full text of PMID 90000011"):
        await verify_quote("90000001", NOT_IN_PAPER, pmcid="PMC9900011")


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"pmid": "abc"}, "not a valid PMID"),
        ({"pmcid": "9900011"}, "is not a PMCID"),
        ({"quote": "... ?! -- ... ?! --"}, "no letters or digits"),
    ],
)
async def test_bad_input_is_rejected_before_any_request(respx_mock, kwargs, message):
    arguments = {"pmid": "90000001", "quote": NOT_IN_PAPER} | kwargs

    with pytest.raises(InvalidInputError, match=message):
        await verify_quote(**arguments)
    assert not respx_mock.calls


@pytest.mark.parametrize(
    "kwargs",
    [
        {"quote": "too short"},
        {"quote": "x" * 1001},
        {"quote": NOT_IN_PAPER, "pmcid": " "},
    ],
)
async def test_validates_arguments(kwargs):
    with pytest.raises(ValidationError):
        await verify_quote("90000001", **kwargs)


# --- Matching rule -----------------------------------------------------------------------------


def test_normalize_folds_case_punctuation_dashes_and_quotes():
    raw = (
        "\N{LEFT DOUBLE QUOTATION MARK}Peak IL\N{NON-BREAKING HYPHEN}6"
        "\N{RIGHT DOUBLE QUOTATION MARK} \N{EM DASH} 1,000\N{NO-BREAK SPACE}pg/mL;  GRADE ≥3"
    )

    assert normalize(raw) == "peak il6 1000 pgml grade ≥3"  # symbols such as ≥ are kept
    assert normalize("IL-6") == normalize("IL\N{EN DASH}6") == normalize("il\N{MINUS SIGN}6")


@pytest.mark.parametrize(
    ("quote", "approximate"),
    [
        ("the most common acute toxicity", True),  # a fragment of the sentence
        ("Cytokine release syndrome is the most common acute toxicity of CAR T-cell therapy", True),
        ("CRS is the least common acute toxicity of CAR T-cell therapy", True),  # not meaning
        ("Neurotoxicity is the most common late toxicity of CAR T-cell therapy", False),
        ("CRS is a common toxicity of bispecific antibodies", False),
    ],
)
def test_similarity_threshold_measures_wording_not_meaning(quote, approximate):
    sentence = (
        "Cytokine release syndrome (CRS) is the most common acute toxicity of CAR T-cell therapy."
    )

    score = _score(normalize(quote), normalize(sentence))

    assert (score >= APPROXIMATE_THRESHOLD) is approximate, score


def test_structured_abstract_labels_are_kept_out_of_the_text():
    labelled = _abstract_paragraphs("abstract", ["AIMS: To test.", "Results: It worked."])
    lone_prose = _abstract_paragraphs("abstract", ["Here we show: a result."])

    assert [(p.location, p.text) for p in labelled] == [
        ("abstract (AIMS)", "To test."),
        ("abstract (Results)", "It worked."),
    ]
    assert [(p.location, p.text) for p in lone_prose] == [("abstract", "Here we show: a result.")]
