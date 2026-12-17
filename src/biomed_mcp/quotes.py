"""Quote checks: does a paper really say what an agent is about to quote from it?

Agents increasingly back their answers with quotations from papers, and a misquotation reads as
fluently as the real thing: a number misremembered, a "not" dropped, a sentence taken from a
different paper. :func:`verify_quote` looks the passage up in the article itself, first in the
PubMed title and abstract and then, for open-access articles, in the Europe PMC full text, and
says how closely it matches and which texts were searched.

Matching rule:

1. **verbatim**: the quote occurs character for character in one paragraph of the source,
   ignoring only differences in whitespace. Surrounding quotation marks and leading or trailing
   ellipses are removed from the quote first.
2. **approximate**: both texts are normalised (Unicode NFKC, Unicode dashes and quotation marks
   folded to ASCII, case folded, punctuation removed, whitespace collapsed) and compared with
   :class:`difflib.SequenceMatcher`. Each sentence, and each run of up to
   ``MAX_RUN_SENTENCES`` consecutive sentences in a paragraph, scores the ratio between the quote
   and its best-aligned stretch of the run of the same length (the plain ratio when the run is
   shorter than the quote). To keep long articles fast, only runs from the
   ``MAX_CANDIDATES`` sentences sharing the most words with the quote are scored. A best score
   of at least :data:`APPROXIMATE_THRESHOLD` is an
   approximate match; 1.0 means the same words, differing only in case, punctuation or
   typography.
3. **not_found**: anything below the threshold. The closest passage is still returned.

The threshold of 0.9 accepts a changed number or one swapped word in a sentence-length quote,
and rejects a sentence that only shares the quote's frame: "Neurotoxicity is the most common
late toxicity of CAR T-cell therapy" scores 0.85 against "Cytokine release syndrome (CRS) is the
most common acute toxicity of CAR T-cell therapy". A high score is no guarantee of the same
meaning ("least common" for "most common" still scores 0.95), which is why an approximate match
always comes with the source's own wording to quote instead.
"""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, validate_call

from biomed_mcp import europepmc, pubmed
from biomed_mcp._text import clean
from biomed_mcp.errors import InvalidInputError, NotFoundError, UpstreamError

SOURCE = "Quote check"
APPROXIMATE_THRESHOLD = 0.9
MAX_QUOTE_CHARS = 1000
MAX_RUN_SENTENCES = 6  # longest run of consecutive sentences compared with the quote
MAX_CANDIDATES = 25  # run starts scored with difflib, after a cheap shared-word filter
MAX_ANCHORS = 5  # alignments of the quote tried within one run

Verdict = Literal["verbatim", "approximate", "not_found"]

_TRUNCATED = re.compile(r" … \[truncated, [\d,]+ more characters\]$")
# A sentence ends with '.', '!' or '?' (perhaps followed by a closing quote or bracket), then
# whitespace and anything but a lowercase letter, so "e.g. the" stays one sentence.
_CLOSERS = r")\]\"'\N{RIGHT SINGLE QUOTATION MARK}\N{RIGHT DOUBLE QUOTATION MARK}"
_SENTENCE_BREAK = re.compile(rf"(?:(?<=[.!?])|(?<=[.!?][{_CLOSERS}]))\s+(?=[^a-z\s])")
# Structured-abstract labels as rendered by get_pubmed_abstract and Europe PMC: "RESULTS: ...".
_ABSTRACT_LABEL = re.compile(r"^([A-Z][\w ,/&()'-]{0,60}?):\s+(?=\S)")
_ELLIPSIS = re.compile(
    r"^(?:\.\.\.|\N{HORIZONTAL ELLIPSIS})\s*|\s*(?:\.\.\.|\N{HORIZONTAL ELLIPSIS})$"
)
_DASHES = (
    "\N{HYPHEN}\N{NON-BREAKING HYPHEN}\N{FIGURE DASH}\N{EN DASH}\N{EM DASH}\N{HORIZONTAL BAR}"
    "\N{MINUS SIGN}\N{TWO-EM DASH}\N{THREE-EM DASH}\N{SMALL EM DASH}\N{SMALL HYPHEN-MINUS}"
    "\N{FULLWIDTH HYPHEN-MINUS}"
)
_SINGLE_QUOTES = (
    "\N{LEFT SINGLE QUOTATION MARK}\N{RIGHT SINGLE QUOTATION MARK}"
    "\N{SINGLE LOW-9 QUOTATION MARK}\N{SINGLE HIGH-REVERSED-9 QUOTATION MARK}"
    "\N{PRIME}\N{REVERSED PRIME}\N{ACUTE ACCENT}\N{GRAVE ACCENT}"
)
_DOUBLE_QUOTES = (
    "\N{LEFT DOUBLE QUOTATION MARK}\N{RIGHT DOUBLE QUOTATION MARK}"
    "\N{DOUBLE LOW-9 QUOTATION MARK}\N{DOUBLE HIGH-REVERSED-9 QUOTATION MARK}"
    "\N{DOUBLE PRIME}\N{REVERSED DOUBLE PRIME}"
    "\N{LEFT-POINTING DOUBLE ANGLE QUOTATION MARK}\N{RIGHT-POINTING DOUBLE ANGLE QUOTATION MARK}"
)
_TYPOGRAPHY = str.maketrans(
    dict.fromkeys(_DASHES, "-")
    | dict.fromkeys(_SINGLE_QUOTES, "'")
    | dict.fromkeys(_DOUBLE_QUOTES, '"')
)


class SourcePassage(BaseModel):
    """The sentence(s) of the source closest to the quote."""

    text: str = Field(description="The source's own wording.")
    location: str = Field(
        description="Where it is: 'title', 'abstract' (with its section label, if any) or "
        "'full text: <section heading>'."
    )


class QuoteCheck(BaseModel):
    """Result of :func:`verify_quote`."""

    source: str = Field(description="Services whose text was searched.")
    pmid: str
    pmcid: str | None = Field(description="PubMed Central ID of the full text, if there is one.")
    quote: str = Field(
        description="The quote as checked (surrounding quotation marks and ellipses removed)."
    )
    verdict: Verdict = Field(
        description="'verbatim': word for word in the source. 'approximate': at least "
        f"{APPROXIMATE_THRESHOLD:.0%} similar after normalising case, punctuation and "
        "typography; quote `best_match.text` instead. 'not_found': nothing that close in the "
        "texts listed in `checked`."
    )
    similarity: float = Field(
        description="0-1 similarity between the normalised quote and `best_match`; 1.0 means "
        "the same words."
    )
    best_match: SourcePassage | None = Field(
        description="Closest sentence(s) in the searched text; a match only when `verdict` is "
        "not 'not_found'."
    )
    checked: list[str] = Field(
        description="Texts that were searched: 'title', 'abstract' and, when available, "
        "'full text'."
    )
    full_text_checked: bool = Field(
        description="False means only the title and abstract were searched."
    )
    numbers_not_in_source: list[str] = Field(
        default_factory=list,
        description="Numbers in the quote that `best_match` does not contain, for an "
        "'approximate' verdict. Non-empty means the quote misstates a figure: use the source's.",
    )
    note: str = Field(description="What the verdict means here and what to do next.")
    title: str
    authors: list[str] = Field(
        description=f"Up to {pubmed.MAX_DETAIL_AUTHORS} authors in byline order."
    )
    journal: str | None
    pub_date: str | None
    doi: str | None
    url: str = Field(description="PubMed page to cite.")
    full_text_url: str | None = Field(
        description="Full text: the Europe PMC copy that was searched, else PubMed Central's."
    )


@validate_call
async def verify_quote(
    pmid: Annotated[
        str | int,
        Field(
            description="PubMed ID of the paper the quote is attributed to, e.g. '34265844'. "
            "A 'PMID:' prefix is accepted."
        ),
    ],
    quote: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=10, max_length=MAX_QUOTE_CHARS),
        Field(
            description="The passage as you intend to quote it, word for word: a phrase or one "
            f"to a few sentences (10-{MAX_QUOTE_CHARS:,} characters)."
        ),
    ],
    pmcid: Annotated[
        str | None,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=20),
        Field(
            description="PubMed Central ID of the paper's full text, e.g. 'PMC9900011'. "
            "Default: the one PubMed lists for the PMID."
        ),
    ] = None,
    include_full_text: Annotated[
        bool,
        Field(
            description="Also search the open-access full text when the title and abstract have "
            "no exact match. Slower: Europe PMC full text often takes 30 s or more."
        ),
    ] = True,
) -> QuoteCheck:
    """Check that a passage you attribute to a paper really appears in it, before quoting it.

    Give the PMID and the passage, word for word. The title and abstract (PubMed) are searched
    first, then, unless they already match exactly, the open-access full text (Europe PMC).
    `verdict` is 'verbatim', 'approximate' (at least 90% similar after ignoring case,
    punctuation and typography: quote `best_match.text` instead of your wording) or
    'not_found'. `best_match` is the closest source sentence and where it is (title, abstract or
    full-text section). `checked` lists the texts searched: a miss in the title and abstract
    alone does not show that the paper lacks the passage. Matching compares wording, not
    meaning. Cite `url`.
    """
    text = _unwrap(quote)
    if not normalize(text):
        raise InvalidInputError(
            SOURCE,
            "The quote has no letters or digits to compare. Pass the passage itself, e.g. a "
            "sentence from the abstract.",
        )
    wanted_pmcid = europepmc.normalize_pmcid(pmcid) if pmcid else None  # before any request

    record = await pubmed.get_pubmed_abstract(pmid)
    if wanted_pmcid and record.pmcid and wanted_pmcid != record.pmcid:
        raise InvalidInputError(
            pubmed.SOURCE,
            f"PMID {record.pmid} is linked to {record.pmcid}, not {wanted_pmcid}. Check which "
            "paper the quote comes from, or leave out pmcid to use the article's own.",
        )
    article_pmcid = wanted_pmcid or record.pmcid

    paragraphs = _paragraphs("title", [record.title])
    checked = ["title"]
    if record.abstract:
        abstract = _TRUNCATED.sub("", record.abstract)
        paragraphs += _abstract_paragraphs("abstract", abstract.split("\n\n"))
        checked.append(
            "abstract"
            if abstract == record.abstract
            else f"abstract (first {pubmed.MAX_ABSTRACT_CHARS:,} characters)"
        )
    match = _verbatim(text, paragraphs)

    full_text_url = record.full_text_url
    full_text_checked = False
    skipped: str | None = None  # why the full text was not searched
    if match is None:
        if not include_full_text:
            skipped = "include_full_text is false"
        elif article_pmcid is None:
            skipped = "PubMed lists no PubMed Central full text for this article"
        else:
            try:
                article = await europepmc.get_full_text_passages(article_pmcid)
            except NotFoundError:
                skipped = f"Europe PMC has no open-access full text for {article_pmcid}"
            except UpstreamError:
                skipped = (
                    f"Europe PMC did not return the full text of {article_pmcid}; it may be busy, "
                    "or the article may not be open access"
                )
            else:
                if article.pmid and article.pmid != record.pmid:
                    raise InvalidInputError(
                        europepmc.SOURCE,
                        f"{article_pmcid} is the full text of PMID {article.pmid}, not PMID "
                        f"{record.pmid}. Check which paper the quote comes from, or leave out "
                        "pmcid to use the one PubMed lists.",
                    )
                full_text = _full_text_paragraphs(article.passages)
                paragraphs += full_text
                checked.append("full text")
                full_text_checked = True
                full_text_url = article.url
                match = _verbatim(text, full_text)

    if match is not None:
        verdict: Verdict = "verbatim"
        score = 1.0
    else:
        match, score = _closest(normalize(text), paragraphs)
        score = round(score, 3)
        verdict = "approximate" if score >= APPROXIMATE_THRESHOLD else "not_found"
    differing = missing_numbers(text, match.text) if verdict == "approximate" and match else []

    return QuoteCheck(
        source="PubMed and Europe PMC" if full_text_checked else "PubMed",
        pmid=record.pmid,
        pmcid=article_pmcid,
        quote=text,
        verdict=verdict,
        similarity=score,
        best_match=match,
        checked=checked,
        full_text_checked=full_text_checked,
        numbers_not_in_source=differing,
        note=_note(verdict, score, match, checked, skipped, full_text_url, differing),
        title=record.title,
        authors=record.authors,
        journal=record.journal,
        pub_date=record.pub_date,
        doi=record.doi,
        url=record.url,
        full_text_url=full_text_url,
    )


# --- Normalisation and similarity --------------------------------------------------------------


_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def missing_numbers(quote: str, source: str) -> list[str]:
    """Numbers in ``quote`` that ``source`` does not contain (thousands separators ignored).

    A similarity ratio barely moves when "71%" becomes "17%", yet that is the misquote that
    matters most, so figures are compared on their own.
    """

    def numbers(text: str) -> list[str]:
        return [n.replace(",", "") for n in _NUMBER.findall(text)]

    present = set(numbers(source))
    return list(dict.fromkeys(n for n in numbers(quote) if n not in present))


def normalize(text: str) -> str:
    """Reduce text for approximate matching: NFKC, ASCII dashes and quotes, case folded,
    punctuation dropped, whitespace collapsed."""
    folded = unicodedata.normalize("NFKC", text).translate(_TYPOGRAPHY).casefold()
    kept = "".join(ch for ch in folded if not unicodedata.category(ch).startswith("P"))
    return " ".join(kept.split())


def _score(quote: str, passage: str) -> float:
    """Similarity (0-1) of a normalised quote to its best-aligned stretch of a normalised run."""
    if not quote or not passage:
        return 0.0
    if quote in passage:
        return 1.0
    if len(passage) <= len(quote):
        return SequenceMatcher(None, quote, passage, autojunk=False).ratio()
    # Partial ratio: align the quote on its longest common blocks with the passage and score
    # the stretch of passage it lands on.
    blocks = SequenceMatcher(None, quote, passage, autojunk=False).get_matching_blocks()
    largest = sorted((b for b in blocks if b.size), key=lambda b: b.size, reverse=True)
    starts = {min(max(b.b - b.a, 0), len(passage) - len(quote)) for b in largest[:MAX_ANCHORS]}
    return max(
        (
            SequenceMatcher(None, quote, passage[s : s + len(quote)], autojunk=False).ratio()
            for s in starts
        ),
        default=0.0,
    )


# --- Source text -------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Paragraph:
    location: str
    text: str  # whitespace collapsed
    sentences: tuple[tuple[int, int], ...]  # (start, end) offsets into text
    normalized: tuple[str, ...]  # one per sentence


def _paragraphs(location: str, texts: Iterable[str]) -> list[_Paragraph]:
    """Split ``texts`` into one-line paragraphs (list items and table rows stay apart)."""
    paragraphs = []
    for text in texts:
        for line in text.splitlines():
            cleaned = clean(line)
            if not cleaned:
                continue
            spans = _sentence_spans(cleaned)
            paragraphs.append(
                _Paragraph(
                    location,
                    cleaned,
                    tuple(spans),
                    tuple(normalize(cleaned[start:end]) for start, end in spans),
                )
            )
    return paragraphs


def _abstract_paragraphs(location: str, parts: list[str]) -> list[_Paragraph]:
    """Abstract parts, with structured-abstract labels moved from the text to the location."""
    parts = [part for part in parts if part.strip()]
    labels = [label for label in map(_ABSTRACT_LABEL.match, parts) if label]
    # A lone "Background: ..." may be ordinary prose; PubMed's own labels are upper case.
    if not parts or len(labels) < len(parts) or (len(parts) == 1 and not labels[0][1].isupper()):
        return _paragraphs(location, parts)
    paragraphs = []
    for part, label in zip(parts, labels, strict=True):
        paragraphs += _paragraphs(f"{location} ({label[1]})", [part[label.end() :]])
    return paragraphs


def _full_text_paragraphs(passages: list[europepmc.Passage]) -> list[_Paragraph]:
    abstract = [p.text for p in passages if p.location == "Abstract"]
    paragraphs = _abstract_paragraphs("full text: Abstract", abstract)
    for passage in passages:
        if passage.location != "Abstract":
            location = f"full text: {passage.location}" if passage.location else "full text"
            paragraphs += _paragraphs(location, [passage.text])
    return paragraphs


def _sentence_spans(text: str) -> list[tuple[int, int]]:
    spans, start = [], 0
    for gap in _SENTENCE_BREAK.finditer(text):
        spans.append((start, gap.start()))
        start = gap.end()
    spans.append((start, len(text)))
    return [(s, e) for s, e in spans if e > s]


# --- Matching ----------------------------------------------------------------------------------


def _unwrap(quote: str) -> str:
    """The quote without surrounding quotation marks or ellipses, whitespace collapsed."""
    text = clean(quote) or ""
    for _ in range(2):  # e.g. '"... text"'
        text = _ELLIPSIS.sub("", text).strip()
        ends = (text[:1] + text[-1:]).translate(_TYPOGRAPHY)
        if len(text) > 1 and ends[0] in "\"'" and ends[1] in "\"'":
            text = text[1:-1].strip()
    return text


def _verbatim(quote: str, paragraphs: list[_Paragraph]) -> SourcePassage | None:
    """The sentence(s) containing ``quote`` word for word, if any paragraph has it."""
    for paragraph in paragraphs:
        start = paragraph.text.find(quote)
        if start < 0:
            continue
        end = start + len(quote)
        first = next(i for i, (_, e) in enumerate(paragraph.sentences) if e > start)
        last = next(i for i, (_, e) in enumerate(paragraph.sentences) if e >= end)
        return _passage(paragraph, first, last)
    return None


def _closest(quote: str, paragraphs: list[_Paragraph]) -> tuple[SourcePassage | None, float]:
    """The run of sentences most similar to the normalised ``quote``, and its score."""
    words = set(quote.split())
    starts = []  # (shared words, paragraph, first sentence, last sentence of the longest run)
    for paragraph in paragraphs:
        sentences = paragraph.normalized
        for first in range(len(sentences)):
            last, length = first, len(sentences[first])
            # Long enough to hold a quote that starts anywhere in the first sentence.
            while (
                length < len(quote) + len(sentences[first])
                and last + 1 < len(sentences)
                and last - first + 1 < MAX_RUN_SENTENCES
            ):
                last += 1
                length += 1 + len(sentences[last])
            run_words = set().union(*(s.split() for s in sentences[first : last + 1]))
            starts.append((len(words & run_words), paragraph, first, last))
    starts.sort(key=lambda start: -start[0])  # stable: ties keep title, abstract, full text order

    best: tuple[float, int, _Paragraph, int, int] | None = None
    for _, paragraph, first, longest in starts[:MAX_CANDIDATES]:
        for last in range(first, longest + 1):
            run = " ".join(s for s in paragraph.normalized[first : last + 1] if s)
            key = (_score(quote, run), first - last)  # higher score, then fewer sentences
            if best is None or key > best[:2]:
                best = (*key, paragraph, first, last)
    if best is None:
        return None, 0.0
    score, _, paragraph, first, last = best
    return _passage(paragraph, first, last), score


def _passage(paragraph: _Paragraph, first: int, last: int) -> SourcePassage:
    start, end = paragraph.sentences[first][0], paragraph.sentences[last][1]
    return SourcePassage(text=paragraph.text[start:end], location=paragraph.location)


# --- Explanation -------------------------------------------------------------------------------


def _note(
    verdict: Verdict,
    score: float,
    match: SourcePassage | None,
    checked: list[str],
    skipped: str | None,
    full_text_url: str | None,
    differing: list[str] | None = None,
) -> str:
    where = match.location if match else ""
    if verdict == "verbatim":
        return f"The quote appears word for word in the {where}."
    if verdict == "approximate" and score == 1.0:
        note = (
            f"The {where} has the same words with different case, punctuation or typography; "
            "quote `best_match.text` to match the source exactly."
        )
    elif verdict == "approximate" and differing:
        note = (
            f"Misquoted figure: the closest passage, in the {where}, is {score:.0%} similar but "
            f"does not contain {_join(differing, 'or')}. Quote `best_match.text` with the "
            "source's numbers, not your wording."
        )
    elif verdict == "approximate":
        note = (
            f"No exact match. The closest passage, in the {where}, is {score:.0%} similar: quote "
            "`best_match.text` rather than your wording, and compare numbers, negations and "
            "qualifiers, which a small change can reverse."
        )
    else:
        closest = f"; the closest passage, in the {where}, is {score:.0%} similar" if match else ""
        note = f"The quote does not appear in the {_join(checked, 'or')}{closest}."
        if skipped is None:
            note += (
                " Do not present it as a quotation from this paper. Matching compares wording, "
                "not meaning, so read the source before citing it for a paraphrase."
            )
    if skipped is not None:
        unseen = (
            "it may contain the exact wording"
            if verdict == "approximate"
            else "this does not show that the paper lacks the passage"
        )
        read = f": {full_text_url}" if full_text_url else ""
        note += (
            f" The full text was not searched ({skipped}), so {unseen}. Read it before "
            f"quoting{read}."
        )
    return note


def _join(items: list[str], conjunction: str) -> str:
    if len(items) < 2:
        return "".join(items)
    return f"{', '.join(items[:-1])} {conjunction} {items[-1]}"
