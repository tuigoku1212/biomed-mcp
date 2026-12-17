"""Europe PMC tools: literature search and open-access full text via the Europe PMC REST API.

API docs: https://europepmc.org/RestfulWebService

Europe PMC indexes PubMed/MEDLINE, PubMed Central, preprints and other sources. Its search
endpoint flags open-access records, and ``/{PMCID}/fullTextXML`` serves the JATS XML of
open-access articles, which :func:`get_europepmc_full_text` turns into compact, sectioned text
within a character budget so a client never receives a whole 200 kB article.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Annotated, Any
from urllib.parse import quote
from xml.etree.ElementTree import Element, ParseError

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import fromstring
from pydantic import BaseModel, BeforeValidator, Field, StringConstraints, validate_call

from biomed_mcp import _http
from biomed_mcp._text import clean, strip_markup, truncate
from biomed_mcp.errors import InvalidInputError, NotFoundError, UpstreamError

SOURCE = "Europe PMC"
API_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"
ARTICLE_URL = "https://europepmc.org/article/{source}/{id}"
# Measured against the live API (Dec 2026): `lite` searches answer in about a second, while
# `core` searches (with abstracts) and fullTextXML often take 30 s or more.
TIMEOUT_SECONDS = 20.0  # lite search
SLOW_TIMEOUT_SECONDS = 60.0  # core search and full text
MAX_AUTHORS = 6
MAX_ABSTRACT_CHARS = 600  # per search hit
MAX_LICENSE_CHARS = 300
OPEN_ACCESS_FILTER = "OPEN_ACCESS:y AND HAS_FT:y"

_PMCID = re.compile(r"^PMC(\d{1,10})$", re.IGNORECASE)
# Europe PMC abstracts in search results are HTML with <h4> headings for structured sections.
_ABSTRACT_HEADING = re.compile(r"<h[1-6][^>]*>(.*?)</h[1-6]>", re.IGNORECASE | re.DOTALL)
_ABSTRACT_BREAK = re.compile(r"</?(?:p|br|div)\b[^>]*>", re.IGNORECASE)
# PMC wraps formulas in a full LaTeX document; keep only the maths.
_TEX_DOCUMENT = re.compile(r"\\begin\{document\}(.*?)\\end\{document\}", re.DOTALL)
_XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
_OUTLINE_NUMBER = re.compile(r"^\d+(?:\.\d+)*\.?$")

_FLOATS = frozenset({"fig", "table-wrap"})
_FLOAT_GROUPS = frozenset({"fig-group", "table-wrap-group"})
# Never part of the text: file links and pieces rendered elsewhere (headings, references).
_SKIPPED = frozenset(
    {
        "title",
        "label",
        "sec-meta",
        "supplementary-material",
        "graphic",
        "inline-graphic",
        "media",
        "ref-list",
        "object-id",
    }
)
# Elements whose text must not run into their neighbours ("end.Start") when flattened.
_BLOCK_TAGS = frozenset(
    {"p", "title", "label", "caption", "list", "list-item", "term", "def", "tr", "th", "td", "fn"}
)
# Left out of flattened text: floats are rendered separately, file links never.
_NOT_INLINE = _FLOATS | _FLOAT_GROUPS | (_SKIPPED - {"title", "label"})
# Transparent wrappers: their paragraphs (and titled sections) belong to the enclosing section.
_CONTAINERS = frozenset({"boxed-text", "disp-quote", "statement", "glossary", "def-list"})
# Back matter kept as text, with the heading used when the element has no <title>.
_BACK_SECTIONS = {
    "ack": "Acknowledgements",
    "notes": "Notes",
    "sec": "Additional information",
    "app": "Appendix",
    "fn-group": "Footnotes",
}
_SECONDARY_ABSTRACTS = frozenset(
    {"graphical", "teaser", "toc", "short", "summary", "author-summary", "editor-summary"}
)


def _as_list(value: Any) -> Any:
    """Accept a single section name as well as a list."""
    return [value] if isinstance(value, str) else value


_SectionNames = Annotated[
    list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]],
    Field(max_length=20),
]


class EuropePMCArticle(BaseModel):
    """One Europe PMC search hit."""

    id: str = Field(description="Europe PMC record ID, unique within `source`.")
    source: str = Field(
        description="Record source: MED (PubMed), PMC, PPR (preprint), AGR, CBA, CTX, ETH, HIR "
        "or PAT."
    )
    pmid: str | None
    pmcid: str | None = Field(description="PubMed Central ID; get_europepmc_full_text needs it.")
    doi: str | None
    title: str
    authors: list[str] = Field(description=f"Up to {MAX_AUTHORS} authors in byline order.")
    author_count: int
    journal: str | None
    year: int | None
    is_open_access: bool = Field(
        description="Open-access article: with a pmcid, its full text can be fetched."
    )
    abstract: str | None = Field(
        description=f"Abstract cut to about {MAX_ABSTRACT_CHARS} characters (core results only)."
    )
    url: str = Field(description="Europe PMC page to cite.")


class EuropePMCSearchResult(BaseModel):
    """Result of :func:`search_europepmc`."""

    source: str = SOURCE
    query: str = Field(description="The exact Europe PMC query that was run.")
    total_count: int = Field(description="Total matching records in Europe PMC.")
    returned: int
    results: list[EuropePMCArticle]
    next_cursor: str | None = Field(
        description="Pass as `cursor` with the same arguments for the next page; null at the end."
    )
    search_url: str = Field(description="The same search on the Europe PMC website.")


class EuropePMCFullText(BaseModel):
    """Result of :func:`get_europepmc_full_text`."""

    source: str = SOURCE
    pmcid: str
    pmid: str | None
    doi: str | None
    title: str
    journal: str | None
    year: int | None
    license: str | None = Field(description="Reuse licence (URL or statement) of the article.")
    outline: list[str] = Field(
        description="Numbered headings of every section; pass titles or numbers as `sections` "
        "to read specific parts."
    )
    text: str = Field(
        description="Markdown: title, abstract, then sections under numbered headings "
        "(nested sections flattened), cut to `max_chars`."
    )
    truncated: bool = Field(description="True when `text` was cut to fit `max_chars`.")
    total_chars: int = Field(description="Length of the selected text before truncation.")
    url: str = Field(description="Europe PMC page to cite.")


@validate_call
async def search_europepmc(
    query: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=2, max_length=1000),
        Field(
            description="Europe PMC query; its search syntax works, e.g. 'long COVID fatigue', "
            "'TITLE:\"base editing\" AND PUB_YEAR:[2022 TO 2025]', 'SRC:PPR AND malaria'."
        ),
    ],
    max_results: Annotated[int, Field(ge=1, le=50, description="Records to return (1-50).")] = 10,
    open_access_only: Annotated[
        bool,
        Field(description="Only open-access articles whose full text Europe PMC can serve."),
    ] = False,
    include_abstracts: Annotated[
        bool,
        Field(
            description="Add a short abstract to each hit. Slower: Europe PMC's abstract-bearing "
            "search often takes 30 s or more, the default lighter search about a second."
        ),
    ] = False,
    cursor: Annotated[
        str | None,
        Field(
            max_length=500,
            pattern=r"^[A-Za-z0-9+/=*_.-]+$",
            description="`next_cursor` from a previous call, to fetch the next page.",
        ),
    ] = None,
) -> EuropePMCSearchResult:
    """Search Europe PMC (PubMed/MEDLINE, PubMed Central, preprints and more) for literature.

    Each hit has the Europe PMC id and source, PMID/PMCID/DOI, title, first authors, journal,
    year, an open-access flag and a URL to cite, plus a short abstract when `include_abstracts`
    is set. Set `open_access_only` to find articles whose full text `get_europepmc_full_text`
    can read (hits with `is_open_access` and a `pmcid`). For more results, call again with
    `cursor` set to the returned `next_cursor`.
    """
    full_query = f"({query}) AND {OPEN_ACCESS_FILTER}" if open_access_only else query
    cursor_mark = cursor or "*"
    params = {
        "query": full_query,
        "format": "json",
        "resultType": "core" if include_abstracts else "lite",
        "pageSize": max_results,
        "cursorMark": cursor_mark,
    }
    timeout = SLOW_TIMEOUT_SECONDS if include_abstracts else TIMEOUT_SECONDS
    async with _http.new_client(timeout) as client:
        response = await _http.get(client, f"{API_BASE}/search", source=SOURCE, params=params)
    data = _http.json_body(response, SOURCE)
    result_list = data.get("resultList", {}) if isinstance(data, dict) else None
    records = result_list.get("result", []) if isinstance(result_list, dict) else None
    if not isinstance(records, list):
        raise UpstreamError(SOURCE, "Unexpected search response format.")

    articles = [article for article in map(_summary, records) if article is not None]
    next_cursor = data.get("nextCursorMark")
    if not isinstance(next_cursor, str) or next_cursor == cursor_mark or len(records) < max_results:
        next_cursor = None
    return EuropePMCSearchResult(
        query=full_query,
        total_count=_to_int(data.get("hitCount")) or 0,
        returned=len(articles),
        results=articles,
        next_cursor=next_cursor,
        search_url=f"https://europepmc.org/search?query={quote(full_query)}",
    )


@validate_call
async def get_europepmc_full_text(
    pmcid: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=20),
        Field(description="PubMed Central ID of an open-access article, e.g. 'PMC9900011'."),
    ],
    sections: Annotated[
        _SectionNames | None,
        BeforeValidator(_as_list),
        Field(
            description="Only these parts: words from section titles, matched case-insensitively "
            "(e.g. ['methods', 'results']), outline numbers (e.g. '2', '3.1') or 'abstract'. "
            "Default: the whole article.",
        ),
    ] = None,
    max_chars: Annotated[
        int,
        Field(ge=1000, le=100000, description="Character budget for `text` (1,000-100,000)."),
    ] = 20000,
    include_tables_and_figures: Annotated[
        bool, Field(description="Add figure captions and tables (rows as 'a | b | c').")
    ] = False,
    include_references: Annotated[bool, Field(description="Append the reference list.")] = False,
) -> EuropePMCFullText:
    """Read the full text of an open-access article from Europe PMC as clean, sectioned text.

    Returns the title, abstract and body sections (numbered headings, nested sections
    flattened) as Markdown-style text, an `outline` of all section headings, and metadata (PMID,
    DOI, journal, year, licence) with a URL to cite. Tables, figures and references are left out
    unless requested. Text beyond `max_chars` ends with a '[truncated ...]' marker: call again
    with `sections` (titles or outline numbers) to read the rest. Only open-access articles have
    full text; find them with `search_europepmc` and `open_access_only=true`.
    """
    normalized = normalize_pmcid(pmcid)
    article = await _fetch_article(normalized)
    if include_tables_and_figures and article.floats:
        floats_section = _Section("Figures and tables", list(article.floats))
        article.content = _number([*article.content, floats_section])

    wanted = [s.lower() for s in sections] if sections else None
    outline = [s.heading for s in _walk(article.content)]
    if wanted and not (
        _wants_abstract(wanted) or any(_matches(s, wanted) for s in _walk(article.content))
    ):
        raise InvalidInputError(
            SOURCE,
            f"No section of {normalized} matches {sections}. "
            + truncate(f"Available sections: {'; '.join(outline) or 'none'}.", 1500),
        )

    text = _render(article, wanted, include_tables_and_figures, include_references)
    return EuropePMCFullText(
        pmcid=normalized,
        pmid=article.pmid,
        doi=article.doi,
        title=article.title,
        journal=article.journal,
        year=article.year,
        license=article.license,
        outline=outline,
        text=truncate(text, max_chars) or "",
        truncated=len(text) > max_chars,
        total_chars=len(text),
        url=ARTICLE_URL.format(source="PMC", id=normalized),
    )


# --- Full text for other modules ---------------------------------------------------------------


@dataclass(frozen=True)
class Passage:
    """One paragraph, list, table or caption of an article, with the section it belongs to."""

    # 'Abstract', a numbered heading such as '2.1 Cohort', 'Figures and tables', or '' for body
    # text outside any section.
    location: str
    text: str


@dataclass(frozen=True)
class ArticlePassages:
    """Result of :func:`get_full_text_passages`."""

    pmcid: str
    pmid: str | None
    title: str
    url: str
    passages: list[Passage]


def normalize_pmcid(pmcid: str) -> str:
    """Return ``pmcid`` as 'PMC' + digits, or raise :class:`InvalidInputError`."""
    match = _PMCID.match(pmcid.strip())
    if not match:
        raise InvalidInputError(
            SOURCE,
            f"'{pmcid}' is not a PMCID. Expected 'PMC' followed by digits, e.g. 'PMC9900011'; "
            "search_europepmc returns the pmcid of each hit.",
        )
    return f"PMC{match.group(1)}"


async def get_full_text_passages(pmcid: str) -> ArticlePassages:
    """The whole open-access text of an article as passages labelled with their section.

    Not an MCP tool: :mod:`biomed_mcp.quotes` uses it to search an article without the
    character budget, Markdown rendering or section filter of :func:`get_europepmc_full_text`.
    Abstract, body, back matter, figure captions and tables are included; references are not.
    Raises the same errors as :func:`get_europepmc_full_text`.
    """
    normalized = normalize_pmcid(pmcid)
    article = await _fetch_article(normalized)
    abstract = (article.abstract or "").split("\n\n")
    passages = [Passage("Abstract", part) for part in abstract if part]
    passages.extend(_passages(article.content, ""))
    passages.extend(Passage("Figures and tables", item.text) for item in article.floats)
    return ArticlePassages(
        pmcid=normalized,
        pmid=article.pmid,
        title=article.title,
        url=ARTICLE_URL.format(source="PMC", id=normalized),
        passages=passages,
    )


def _passages(items: list[Any], location: str) -> Iterator[Passage]:
    for item in items:
        if isinstance(item, _Section):
            yield from _passages(item.content, item.heading)
        else:
            yield Passage(location, item.text if isinstance(item, _Float) else item)


async def _fetch_article(normalized: str) -> "_Article":
    """Fetch and parse the JATS full text of ``normalized`` (an already validated PMCID)."""
    not_found = (
        f"Europe PMC has no open-access full text for {normalized}. Full text is only available "
        "for open-access articles (see `is_open_access` in search_europepmc results); otherwise "
        "read the abstract with get_pubmed_abstract or search_europepmc."
    )
    async with _http.new_client(SLOW_TIMEOUT_SECONDS) as client:
        try:
            response = await _http.get(
                client, f"{API_BASE}/{normalized}/fullTextXML", source=SOURCE, not_found=not_found
            )
        except UpstreamError as exc:
            # Europe PMC also answers some PMCIDs without open-access full text with a 5xx
            # (an HTML error page) rather than 404, so say both things.
            raise UpstreamError(
                SOURCE,
                f"{exc.message} Europe PMC also fails this way for some PMCIDs that have no "
                "open-access full text: check `is_open_access` in search_europepmc results, or "
                "read the abstract with get_pubmed_abstract.",
            ) from exc
    return _parse_article(response.content, not_found)


# --- Search parsing ----------------------------------------------------------------------------


def _summary(record: Any) -> EuropePMCArticle | None:
    if not isinstance(record, dict) or not record.get("id") or not record.get("source"):
        return None
    record_id, source = str(record["id"]), str(record["source"])
    authors = _authors(record)
    return EuropePMCArticle(
        id=record_id,
        source=source,
        pmid=_str(record.get("pmid")),
        pmcid=_str(record.get("pmcid")),
        doi=_str(record.get("doi")),
        title=strip_markup(record.get("title")) or "(untitled)",
        authors=authors[:MAX_AUTHORS],
        author_count=len(authors),
        journal=_journal(record),
        year=_to_int(record.get("pubYear"))
        or _to_int((record.get("journalInfo") or {}).get("yearOfPublication")),
        is_open_access=record.get("isOpenAccess") == "Y",
        abstract=truncate(_abstract_html_to_text(record.get("abstractText")), MAX_ABSTRACT_CHARS),
        url=ARTICLE_URL.format(source=source, id=record_id),
    )


def _authors(record: dict[str, Any]) -> list[str]:
    """Full author list ('core' results), else the byline string ('lite' results)."""
    listed = (record.get("authorList") or {}).get("author")
    if isinstance(listed, list):
        names = [
            clean(a.get("fullName") or a.get("collectiveName"))
            for a in listed
            if isinstance(a, dict)
        ]
        if any(names):
            return [n for n in names if n]
    byline = _str(record.get("authorString"))
    if not byline:
        return []
    return [name for name in map(clean, byline.rstrip(".").split(",")) if name]


def _journal(record: dict[str, Any]) -> str | None:
    journal = (record.get("journalInfo") or {}).get("journal") or {}
    return (
        _str(record.get("journalTitle"))  # 'lite' results
        or _str(journal.get("title"))  # 'core' results
        or _str(journal.get("isoabbreviation"))
        or _str((record.get("bookOrReportDetails") or {}).get("publisher"))  # preprints
    )


def _abstract_html_to_text(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    text = _ABSTRACT_HEADING.sub(lambda m: f" {m.group(1).strip().rstrip(':')}: ", raw)
    return strip_markup(_ABSTRACT_BREAK.sub(" ", text))


# --- Full-text (JATS) parsing ------------------------------------------------------------------


@dataclass
class _Float:
    """A figure or table: kept in the tree so numbering never depends on rendering options."""

    text: str


@dataclass
class _Section:
    title: str
    content: list["str | _Float | _Section"]
    number: str = ""

    @property
    def heading(self) -> str:
        return f"{self.number} {self.title}"


@dataclass
class _Article:
    title: str
    pmid: str | None = None
    doi: str | None = None
    journal: str | None = None
    year: int | None = None
    license: str | None = None
    abstract: str | None = None
    content: list[str | _Float | _Section] = field(default_factory=list)
    floats: list[_Float] = field(default_factory=list)  # from <floats-group>, outside the body
    references: list[str] = field(default_factory=list)


def _parse_article(content: bytes, not_found: str) -> _Article:
    if not content.strip():
        raise NotFoundError(SOURCE, not_found)
    try:
        root = fromstring(content)
    except (ParseError, DefusedXmlException) as exc:
        raise UpstreamError(SOURCE, "fullTextXML returned malformed XML; try again later.") from exc
    for element in root.iter():  # drop namespaces from tag names (e.g. mml:math -> math)
        if isinstance(element.tag, str) and element.tag.startswith("{"):
            element.tag = element.tag.partition("}")[2]
    if root.tag != "article":
        root = root.find("article")
        if root is None:
            raise UpstreamError(SOURCE, "Unexpected full-text response format (no <article>).")

    front = root.find("front")
    meta = front.find("article-meta") if front is not None else None
    meta = meta if meta is not None else Element("article-meta")
    ids = {node.get("pub-id-type"): _str(node.text) for node in meta.iterfind("article-id")}
    journal_meta = front.find("journal-meta") if front is not None else None
    article = _Article(
        title=_inline(meta.find("title-group/article-title")) or "(untitled)",
        pmid=ids.get("pmid"),
        doi=ids.get("doi"),
        journal=_journal_title(journal_meta),
        year=_to_int(meta.findtext("pub-date/year")),
        license=_license(meta.find("permissions/license")),
        abstract=_abstract(meta),
    )

    body = root.find("body")
    if body is not None:
        article.content.extend(_content(body))
    back = root.find("back")
    if back is not None:
        article.content.extend(_back_sections(back))
    # Europe PMC sometimes places the reference list in a body <sec>, not in <back>.
    article.references = [ref for ref in map(_reference, root.iterfind(".//ref-list/ref")) if ref]
    floats_group = root.find("floats-group")
    if floats_group is not None:
        article.floats = [b for b in _blocks(floats_group) if isinstance(b, _Float)]
    article.content = _number(article.content)
    return article


def _content(node: Element) -> list[str | _Float | _Section]:
    """Text blocks, floats and titled sections of ``node``, in document order."""
    items: list[str | _Float | _Section] = []
    for child in node:
        if child.tag == "sec":
            title = _inline(child.find("title"))
            if title:
                items.append(_Section(title, _content(child)))
            else:  # untitled sections are transparent
                items.extend(_content(child))
        elif child.tag in _CONTAINERS:
            items.extend(_content(child))
        elif child.tag not in _SKIPPED:
            items.extend(_blocks(child))
    return items


def _blocks(node: Element) -> list[str | _Float]:
    """One paragraph-level element as text, followed by any figures or tables inside it."""
    if node.tag in _FLOATS:
        return [_Float(_float_text(node))]
    if node.tag == "list":
        lines = [f"- {text}" for text in map(_inline, node.iterfind("list-item")) if text]
        return ["\n".join(lines)] if lines else []
    blocks: list[str | _Float] = []
    text = None if node.tag in _FLOAT_GROUPS else _inline(node)
    if text:
        blocks.append(text)
    blocks.extend(_Float(_float_text(n)) for n in node.iter() if n.tag in _FLOATS and n is not node)
    return blocks


def _back_sections(back: Element) -> list[_Section]:
    """Acknowledgements, notes, appendices and footnotes, each as a titled top-level section."""
    items: list[_Section] = []
    for child in back:
        for node in child.iterfind("app") if child.tag == "app-group" else [child]:
            if node.tag not in _BACK_SECTIONS:
                continue  # ref-list (see include_references), glossary, ...
            title = _inline(node.find("title")) or _BACK_SECTIONS[node.tag]
            items.append(_Section(title, _content(node)))
    return items


def _number(
    items: list[str | _Float | _Section], prefix: str = ""
) -> list[str | _Float | _Section]:
    """Number sections 1, 1.1, 1.2, 2, ... and drop sections without any content."""
    kept: list[str | _Float | _Section] = []
    count = 0
    for item in items:
        if isinstance(item, _Section):
            if not _has_content(item):
                continue
            count += 1
            item.number = f"{prefix}{count}"
            item.content = _number(item.content, f"{item.number}.")
        kept.append(item)
    return kept


def _has_content(section: _Section) -> bool:
    return any(not isinstance(i, _Section) or _has_content(i) for i in section.content)


def _walk(items: list[Any]) -> Iterator[_Section]:
    for item in items:
        if isinstance(item, _Section):
            yield item
            yield from _walk(item.content)


def _inline(node: Element | None) -> str | None:
    """Text of ``node`` with inline markup flattened; figures, tables and file links left out."""
    if node is None:
        return None
    return clean("".join(_inline_parts(node)))


def _inline_parts(node: Element) -> Iterator[str]:
    if node.text:
        yield node.text
    for child in node:
        if child.tag in _NOT_INLINE:
            pass
        elif child.tag == "alternatives":
            yield from _alternative(child)
        else:
            gap = " " if child.tag in _BLOCK_TAGS else ""
            yield gap
            yield from _inline_parts(child)
            yield gap
        if child.tail:
            yield child.tail


def _alternative(node: Element) -> Iterator[str]:
    """Pick one rendering of a formula: LaTeX if present, else the first textual one."""
    tex = node.find("tex-math")
    if tex is not None:
        latex = "".join(tex.itertext())
        match = _TEX_DOCUMENT.search(latex)
        yield (match.group(1) if match else latex).strip()
        return
    for child in node:
        if child.tag not in _SKIPPED:
            yield from _inline_parts(child)
            return


def _float_text(node: Element) -> str:
    kind = "Table" if node.tag == "table-wrap" else "Figure"
    label = _inline(node.find("label")) or kind
    caption = _inline(node.find("caption"))
    lines = [f"[{label}] {caption}" if caption else f"[{label}]"]
    for row in node.iter("tr"):
        cells = [_inline(cell) or "" for cell in row if cell.tag in ("th", "td")]
        if any(cells):
            lines.append(" | ".join(cells))
    footer = _inline(node.find("table-wrap-foot"))
    if footer:
        lines.append(footer)
    return "\n".join(lines)


def _abstract(meta: Element) -> str | None:
    abstracts = meta.findall("abstract")
    main = next(
        (a for a in abstracts if a.get("abstract-type") not in _SECONDARY_ABSTRACTS),
        abstracts[0] if abstracts else None,
    )
    if main is None:
        return None
    parts = []
    for child in main:
        if child.tag == "sec":
            heading = _inline(child.find("title"))
            text = " ".join(
                t for t in (_inline(c) for c in child if c.tag not in ("title", "label")) if t
            )
            parts.append(f"{heading}: {text}" if heading else text)
        elif child.tag not in ("title", "label"):
            parts.append(_inline(child) or "")
    return "\n\n".join(p for p in parts if p) or None


def _journal_title(journal_meta: Element | None) -> str | None:
    if journal_meta is None:
        return None
    return _inline(journal_meta.find("journal-title-group/journal-title")) or _inline(
        journal_meta.find("journal-title")
    )


def _license(node: Element | None) -> str | None:
    if node is None:
        return None
    return (
        _inline(node.find("license_ref"))  # <ali:license_ref>, namespace stripped
        or _str(node.get(_XLINK_HREF))
        or truncate(_inline(node), MAX_LICENSE_CHARS)
    )


def _reference(ref: Element) -> str | None:
    citation = next(
        (c for c in ref if c.tag in ("mixed-citation", "element-citation", "nlm-citation")), None
    )
    if citation is None:
        return None
    if citation.tag == "mixed-citation":  # punctuation is part of the text
        text = _inline(citation)
    else:  # structured fields without separators
        text = clean(" ".join(part.strip() for part in citation.itertext()))
    if not text:
        return None
    label = _inline(ref.find("label"))
    return f"[{label.strip('[].')}] {text}" if label else f"- {text}"


# --- Rendering ---------------------------------------------------------------------------------


def _render(article: _Article, wanted: list[str] | None, floats: bool, references: bool) -> str:
    blocks = [f"# {article.title}"]
    if article.abstract and (wanted is None or _wants_abstract(wanted)):
        blocks.append(f"## Abstract\n\n{article.abstract}")
    blocks.extend(_render_items(article.content, wanted, wanted is None, floats))
    if references and article.references:
        blocks.append("## References\n\n" + "\n".join(article.references))
    return "\n\n".join(blocks)


def _render_items(
    items: list[Any], wanted: list[str] | None, selected: bool, floats: bool
) -> list[str]:
    out: list[str] = []
    for item in items:
        if isinstance(item, _Section):
            chosen = selected or (wanted is not None and _matches(item, wanted))
            inner = _render_items(item.content, wanted, chosen, floats)
            if inner and chosen:
                level = "#" * min(item.number.count(".") + 2, 6)
                out.append(f"{level} {item.heading}")
            out.extend(inner)
        elif selected and isinstance(item, str):
            out.append(item)
        elif selected and floats and isinstance(item, _Float):
            out.append(item.text)
    return out


def _matches(section: _Section, wanted: list[str]) -> bool:
    """Outline numbers ('3', '3.1.') match exactly; anything else is a title substring."""
    title = section.title.lower()
    return any(
        w.rstrip(".") == section.number if _OUTLINE_NUMBER.match(w) else w in title for w in wanted
    )


def _wants_abstract(wanted: list[str]) -> bool:
    return any(w in "abstract" for w in wanted)


# --- Helpers -----------------------------------------------------------------------------------


def _str(value: Any) -> str | None:
    return clean(value) if isinstance(value, str) else None


def _to_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
