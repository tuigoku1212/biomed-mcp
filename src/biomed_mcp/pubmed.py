"""PubMed tools backed by NCBI E-utilities (esearch, esummary and efetch).

API docs: https://www.ncbi.nlm.nih.gov/books/NBK25499/

NCBI asks every client to identify itself with ``tool`` (and ideally ``email``) and to stay at
or below 3 requests/second, or 10/second with an API key. Set ``NCBI_EMAIL`` and, optionally,
``NCBI_API_KEY`` in the server's environment; requests are rate-limited accordingly.
"""

import functools
import os
import re
from typing import Annotated, Any, Literal
from urllib.parse import quote_plus
from xml.etree.ElementTree import Element, ParseError

import httpx
from defusedxml import DefusedXmlException
from defusedxml.ElementTree import fromstring
from pydantic import BaseModel, Field, StringConstraints, validate_call

from biomed_mcp import _http
from biomed_mcp._text import clean, strip_markup, truncate
from biomed_mcp.errors import InvalidInputError, NotFoundError, UpstreamError
from biomed_mcp.ratelimit import RateLimiter

SOURCE = "PubMed"
EUTILS_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
ARTICLE_URL = "https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
PMC_URL = "https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/"
TOOL_NAME = "biomed-mcp"
TIMEOUT_SECONDS = 15.0
MAX_AUTHORS = 6  # in search summaries
MAX_DETAIL_AUTHORS = 12  # in get_pubmed_abstract
MAX_ABSTRACT_CHARS = 6000
MAX_TERMS = 25

_PMID = re.compile(r"^(?:pmid\s*:?\s*)?(\d{1,9})$", re.IGNORECASE)


class ArticleSummary(BaseModel):
    """One PubMed search hit."""

    pmid: str
    title: str
    authors: list[str] = Field(description=f"Up to {MAX_AUTHORS} authors in byline order.")
    author_count: int
    journal: str | None
    pub_date: str | None
    doi: str | None
    pmcid: str | None = Field(description="PubMed Central ID; set when free full text is in PMC.")
    publication_types: list[str]
    url: str = Field(description="PubMed page to cite.")


class PubMedSearchResult(BaseModel):
    """Result of :func:`search_pubmed`."""

    source: str = SOURCE
    query: str
    query_translation: str | None = Field(
        description="How PubMed interpreted the query (MeSH expansion, field tags)."
    )
    total_count: int = Field(description="Total matching articles in PubMed.")
    returned: int
    results: list[ArticleSummary]
    search_url: str = Field(description="The same search on the PubMed website.")


class PubMedAbstract(BaseModel):
    """Result of :func:`get_pubmed_abstract`."""

    source: str = SOURCE
    pmid: str
    title: str
    abstract: str | None = Field(description="Abstract text; structured section labels kept.")
    authors: list[str] = Field(description=f"Up to {MAX_DETAIL_AUTHORS} authors in byline order.")
    author_count: int
    journal: str | None
    pub_date: str | None
    doi: str | None
    pmcid: str | None
    publication_types: list[str]
    mesh_terms: list[str]
    keywords: list[str]
    url: str = Field(description="PubMed page to cite.")
    full_text_url: str | None = Field(description="Free full text in PubMed Central, if any.")


@validate_call
async def search_pubmed(
    query: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=2, max_length=1000),
        Field(
            description="PubMed query; full PubMed syntax works, e.g. "
            "'CAR-T AND cytokine release syndrome', 'BRCA1[tiab] AND review[pt]'."
        ),
    ],
    max_results: Annotated[int, Field(ge=1, le=50, description="Articles to return (1-50).")] = 10,
    since_year: Annotated[
        int | None,
        Field(ge=1800, le=2100, description="Only articles published in or after this year."),
    ] = None,
    sort: Annotated[
        Literal["relevance", "date"],
        Field(description="'relevance' (best match) or 'date' (newest first)."),
    ] = "relevance",
) -> PubMedSearchResult:
    """Search PubMed for biomedical literature and return compact, citable article summaries.

    Use this to find papers about a disease, drug, gene, target, method or author. Each result
    has the PMID, title, first authors, journal, publication date, DOI/PMCID and a PubMed URL to
    cite. Summaries do not include abstracts: call `get_pubmed_abstract` with a PMID before
    making claims about what a paper found.
    """
    params: dict[str, str] = {
        **ncbi_params(),
        "db": "pubmed",
        "term": query,
        "retmode": "json",
        "retmax": str(max_results),
        "sort": "pub_date" if sort == "date" else "relevance",
    }
    if since_year is not None:
        params |= {"datetype": "pdat", "mindate": str(since_year), "maxdate": "3000"}

    async with _http.new_client(TIMEOUT_SECONDS) as client:
        search = await _eutils_json(client, "esearch.fcgi", params)
        result = search.get("esearchresult")
        if not isinstance(result, dict):
            raise UpstreamError(SOURCE, "Unexpected esearch response format.")
        if result.get("ERROR"):
            raise InvalidInputError(SOURCE, f"PubMed rejected the query: {result['ERROR']}")

        ids = [str(pmid) for pmid in result.get("idlist", [])]
        articles: list[ArticleSummary] = []
        if ids:
            summary_params = {
                **ncbi_params(),
                "db": "pubmed",
                "id": ",".join(ids),
                "retmode": "json",
            }
            summaries = await _eutils_json(client, "esummary.fcgi", summary_params)
            articles = _parse_summaries(summaries)

    return PubMedSearchResult(
        query=query,
        query_translation=result.get("querytranslation") or None,
        total_count=_to_int(result.get("count")),
        returned=len(articles),
        results=articles,
        search_url=_search_url(query, since_year, sort),
    )


@validate_call
async def get_pubmed_abstract(
    pmid: Annotated[
        str | int,
        Field(description="PubMed ID, e.g. '34265844'. A 'PMID:' prefix is accepted."),
    ],
) -> PubMedAbstract:
    """Fetch the title, abstract and key metadata of one PubMed article by its PMID.

    Use after `search_pubmed` to read what a paper actually reports. Returns the abstract (with
    structured-abstract section labels; very long abstracts are truncated), authors, journal,
    date, DOI, MeSH terms and keywords, the PubMed URL to cite, and a PubMed Central link when
    free full text exists.
    """
    normalized = _normalize_pmid(pmid)
    params = {
        **ncbi_params(),
        "db": "pubmed",
        "id": normalized,
        "rettype": "abstract",
        "retmode": "xml",
    }
    async with _http.new_client(TIMEOUT_SECONDS) as client:
        response = await _eutils_get(client, "efetch.fcgi", params)
    return _parse_efetch(response.content, normalized)


# --- NCBI etiquette ----------------------------------------------------------------------------


def ncbi_params() -> dict[str, str]:
    """Identification parameters NCBI asks every E-utilities client to send."""
    params = {"tool": TOOL_NAME}
    email = os.environ.get("NCBI_EMAIL", "").strip()
    if email:
        params["email"] = email
    api_key = os.environ.get("NCBI_API_KEY", "").strip()
    if api_key:
        params["api_key"] = api_key
    return params


def ncbi_limiter() -> RateLimiter:
    """Process-wide limiter: 3 requests/s without an API key, 10 requests/s with one."""
    has_key = bool(os.environ.get("NCBI_API_KEY", "").strip())
    return _limiter_for(10.0 if has_key else 3.0)


@functools.cache
def _limiter_for(rate: float) -> RateLimiter:
    return RateLimiter(rate)


# --- HTTP --------------------------------------------------------------------------------------


async def _eutils_get(
    client: httpx.AsyncClient, endpoint: str, params: dict[str, str]
) -> httpx.Response:
    response = await _http.get(
        client,
        f"{EUTILS_BASE}/{endpoint}",
        source=SOURCE,
        params=params,
        limiter=ncbi_limiter(),
        cacheable=_cacheable,
    )
    if response.url.host.startswith("misuse."):
        raise UpstreamError(
            SOURCE,
            "NCBI redirected the request to its misuse page, which usually means this network is "
            "temporarily blocked or rate-limited. Set NCBI_EMAIL (and ideally NCBI_API_KEY), "
            "wait a while and try again.",
        )
    return response


def _cacheable(response: httpx.Response) -> bool:
    """Keep E-utilities' HTTP-200 error bodies (some are transient backend failures) uncached."""
    if not response.content.lstrip().startswith(b"{"):
        return True  # XML from efetch
    try:
        data = response.json()
    except ValueError:
        return False
    if not isinstance(data, dict) or data.get("error"):
        return False
    result = data.get("esearchresult")
    return not (isinstance(result, dict) and result.get("ERROR"))


async def _eutils_json(
    client: httpx.AsyncClient, endpoint: str, params: dict[str, str]
) -> dict[str, Any]:
    data = _http.json_body(await _eutils_get(client, endpoint, params), SOURCE)
    if not isinstance(data, dict):
        raise UpstreamError(SOURCE, f"Unexpected {endpoint} response format.")
    if isinstance(data.get("error"), str):
        raise UpstreamError(SOURCE, f"E-utilities error: {data['error']}")
    return data


# --- Parsing -----------------------------------------------------------------------------------


def _parse_summaries(data: dict[str, Any]) -> list[ArticleSummary]:
    result = data.get("result")
    if not isinstance(result, dict):
        raise UpstreamError(SOURCE, "Unexpected esummary response format.")

    articles = []
    for uid in result.get("uids", []):
        doc = result.get(str(uid))
        if not isinstance(doc, dict) or doc.get("error"):
            continue  # withdrawn or otherwise unavailable record
        pmid = str(doc.get("uid") or uid)
        ids = {
            a.get("idtype"): a.get("value")
            for a in doc.get("articleids", [])
            if isinstance(a, dict)
        }
        authors = [
            a["name"] for a in doc.get("authors", []) if isinstance(a, dict) and a.get("name")
        ]
        articles.append(
            ArticleSummary(
                pmid=pmid,
                title=strip_markup(doc.get("title")) or "(untitled)",
                authors=authors[:MAX_AUTHORS],
                author_count=len(authors),
                journal=strip_markup(doc.get("fulljournalname")) or strip_markup(doc.get("source")),
                pub_date=strip_markup(doc.get("pubdate")),
                doi=ids.get("doi") or None,
                pmcid=ids.get("pmc") or None,
                publication_types=[str(t) for t in doc.get("pubtype", [])],
                url=ARTICLE_URL.format(pmid=pmid),
            )
        )
    return articles


def _parse_efetch(content: bytes, pmid: str) -> PubMedAbstract:
    try:
        root = fromstring(content)
    except (ParseError, DefusedXmlException) as exc:
        raise UpstreamError(SOURCE, "efetch returned malformed XML; try again later.") from exc

    record = root.find("PubmedArticle")
    citation = record.find("MedlineCitation") if record is not None else None
    article = citation.find("Article") if citation is not None else None
    if record is None or citation is None or article is None:
        raise NotFoundError(
            SOURCE,
            f"No PubMed journal article found for PMID {pmid}. Check the ID or find it with "
            "search_pubmed.",
        )

    ids = {
        node.get("IdType"): (node.text or "").strip()
        for node in record.iterfind("PubmedData/ArticleIdList/ArticleId")
    }
    doi = ids.get("doi") or _text(article.find("ELocationID[@EIdType='doi']"))
    pmcid = ids.get("pmc") or None

    abstract_parts = []
    for node in article.iterfind("Abstract/AbstractText"):
        text = _text(node)
        if text:
            label = node.get("Label")
            abstract_parts.append(f"{label}: {text}" if label else text)
    abstract = "\n\n".join(abstract_parts) or None

    authors = [name for name in map(_author_name, article.iterfind("AuthorList/Author")) if name]
    journal = _text(article.find("Journal/Title")) or _text(article.find("Journal/ISOAbbreviation"))
    mesh = [_text(n) for n in citation.iterfind("MeshHeadingList/MeshHeading/DescriptorName")]
    keywords = [_text(n) for n in citation.iterfind("KeywordList/Keyword")]

    return PubMedAbstract(
        pmid=pmid,
        title=_text(article.find("ArticleTitle")) or "(untitled)",
        abstract=truncate(abstract, MAX_ABSTRACT_CHARS),
        authors=authors[:MAX_DETAIL_AUTHORS],
        author_count=len(authors),
        journal=journal,
        pub_date=_pub_date(article),
        doi=doi or None,
        pmcid=pmcid,
        publication_types=[
            t for t in map(_text, article.iterfind("PublicationTypeList/PublicationType")) if t
        ],
        mesh_terms=[t for t in mesh if t][:MAX_TERMS],
        keywords=[t for t in keywords if t][:MAX_TERMS],
        url=ARTICLE_URL.format(pmid=pmid),
        full_text_url=PMC_URL.format(pmcid=pmcid) if pmcid else None,
    )


def _text(node: Element | None) -> str | None:
    """All text inside ``node``, with inline markup such as <i> or <sup> flattened."""
    if node is None:
        return None
    return clean("".join(node.itertext()))


def _author_name(node: Element) -> str | None:
    collective = _text(node.find("CollectiveName"))
    if collective:
        return collective
    parts = [_text(node.find("LastName")), _text(node.find("Initials"))]
    return " ".join(p for p in parts if p) or None


def _pub_date(article: Element) -> str | None:
    date = article.find("Journal/JournalIssue/PubDate")
    if date is None:
        return None
    medline_date = _text(date.find("MedlineDate"))
    if medline_date:
        return medline_date
    parts = [_text(date.find(tag)) for tag in ("Year", "Month", "Day")]
    return " ".join(p for p in parts if p) or None


# --- Helpers -----------------------------------------------------------------------------------


def _normalize_pmid(value: str | int) -> str:
    match = _PMID.match(str(value).strip())
    if not match:
        raise InvalidInputError(
            SOURCE, f"'{value}' is not a valid PMID. PMIDs are numeric, e.g. '34265844'."
        )
    return match.group(1)


def _search_url(query: str, since_year: int | None, sort: str) -> str:
    term = query if since_year is None else f"({query}) AND {since_year}:3000[dp]"
    url = f"https://pubmed.ncbi.nlm.nih.gov/?term={quote_plus(term)}"
    return f"{url}&sort=date" if sort == "date" else url


def _to_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
