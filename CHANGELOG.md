# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.0] - 2026-12-17

### Added

- `verify_quote` (`quotes.py`): checks a passage an agent attributes to a paper against the paper
  itself, first the PubMed title and abstract, then (unless those already match exactly) the
  open-access full text from Europe PMC. Returns a verdict (`verbatim`; `approximate`, meaning a
  `difflib.SequenceMatcher` ratio of at least 0.9 after normalising case, whitespace,
  punctuation and Unicode dashes and quotes; or `not_found`), the closest source sentence with
  its location (title, abstract section or full-text section), the texts that were searched,
  `numbers_not_in_source` (figures in the quote that the matched passage lacks, because a
  ratio barely moves when 71% becomes 17%), a plain-language note and the PubMed citation fields. When the full text could not be read,
  a miss is reported as a miss in the title and abstract, not as something the paper lacks.
  A PMCID that belongs to a different paper is rejected.
- A write-up of the design choices and what the live APIs taught us:
  [`docs/building-an-mcp-server-for-biomedical-data.md`](docs/building-an-mcp-server-for-biomedical-data.md).
- Live smoke test for `verify_quote` (words copied from a real PubMed abstract come back verbatim).

### Changed

- Server instructions suggest checking a passage with `verify_quote` before quoting it.
- `europepmc.py` exposes `normalize_pmcid` and `get_full_text_passages` (the whole open-access
  text as section-labelled passages) for reuse; `get_europepmc_full_text` behaves as before.

### Fixed

- README: the timeout note now mentions the 60 s Europe PMC timeout for abstracts and full text.

## [0.2.1] - 2026-12-03

### Changed

- `search_europepmc` now defaults to Europe PMC's `lite` result type (`include_abstracts=False`).
  Against the live API, `lite` searches answered in about a second while abstract-bearing
  `core` searches often took 30 to 60 s.
- Europe PMC requests that are slow upstream (`core` search, full text) wait up to 60 s instead
  of 20 s.

### Fixed

- `get_europepmc_full_text` now explains a 5xx answer as possibly "no open-access full text":
  Europe PMC returns an HTML 500 page, not 404, for some PMCIDs without full text.
- References placed in a body section (as Europe PMC sometimes does) are found and appended
  when `include_references` is set.
- Live tests skip, rather than fail, when Europe PMC itself is unavailable (502/503, timeouts),
  and pick an open-access hit that has body sections (some hits are one-paragraph corrections).

## [0.2.0] - 2026-12-03

### Added

- Europe PMC tools (`europepmc.py`):
  - `search_europepmc`: Europe PMC REST search over PubMed/MEDLINE, PubMed Central, preprints and
    other sources, with `core`/`lite` result types, cursor pagination (`cursor` / `next_cursor`)
    and an `open_access_only` filter (`OPEN_ACCESS:y AND HAS_FT:y`). Returns compact records with
    id, source, PMID/PMCID/DOI, title, first authors, journal, year, open-access flag, a short
    abstract and a Europe PMC URL.
  - `get_europepmc_full_text`: fetches `/{PMCID}/fullTextXML` and turns the JATS XML into clean,
    Markdown-style text (title, abstract, then body and back-matter sections under numbered
    headings, nested sections flattened) plus a section `outline` and metadata (PMID, DOI,
    journal, year, licence). Tables, figures and references are opt-in; `sections` selects parts
    by title words, outline numbers or `abstract`; `max_chars` caps the text with the usual
    `[truncated ...]` marker. Articles without open-access full text return a not-found error
    that explains how to proceed.
- Opt-in on-disk response cache shared by every source, hooked into `_http.get`
  (`BIOMED_MCP_CACHE_DIR`, `BIOMED_MCP_CACHE_TTL` with a 24 h default). Only successful,
  unredirected, well-formed responses are stored, never errors; entries are keyed by method, URL
  and sorted query parameters (credentials excluded), written atomically, and ignored when
  expired or corrupt. Cache hits skip the network and the NCBI rate limiter.
- Live smoke tests for Europe PMC (search, open-access filter, cursor paging, full text, section
  selection and not-found mapping), run by the weekly live workflow.
- Europe PMC example in `examples/direct_calls.py` and the README.

### Changed

- `_http.get` sends a prebuilt request and accepts a `cacheable` predicate so a source can keep
  error bodies that arrive with HTTP 200 out of the cache; PubMed uses it for E-utilities errors.
- Server instructions mention Europe PMC and the outline/`sections` workflow for full text.

### Notes

- The Europe PMC test fixtures are hand-built after the documented Europe PMC REST (search JSON)
  and JATS (`fullTextXML`) formats, with synthetic records, because the development sandbox could
  not reach the live API. The live workflow is their first check against real responses.

## [0.1.0] - 2026-12-03

### Added

- MCP server (`biomed-mcp` console script, stdio transport) built on the official MCP Python SDK
  (FastMCP), with read-only tool annotations, input/output JSON Schemas and server instructions.
- PubMed tools via NCBI E-utilities: `search_pubmed` (esearch + esummary) and
  `get_pubmed_abstract` (efetch XML, structured abstracts, MeSH terms, PMC links).
- ClinicalTrials.gov API v2 tools: `search_clinical_trials` (condition, intervention, status
  filters) and `get_clinical_trial` (design, eligibility, outcomes, sites without contact details).
- UniProtKB tools: `search_proteins` (organism and Swiss-Prot filters) and `get_protein`
  (names, gene, function, optionally truncated sequence).
- openFDA tool: `get_drug_label` with best-label ranking and truncated key sections.
- Shared HTTP layer with per-source timeouts, bounded retries on 429/5xx (honouring
  `Retry-After`) and model-readable error messages that never echo API keys.
- NCBI rate limiter (3 requests/s, or 10 with `NCBI_API_KEY`) and `tool`/`email` identification.
- Offline pytest suite with respx-mocked HTTP and fixtures trimmed from real API responses,
  plus an optional live smoke test (`pytest --live -m live`).
- GitHub Actions CI on Python 3.11, 3.12 and 3.13 (ruff lint, ruff format, pytest).

[Unreleased]: https://github.com/tuigoku1212/biomed-mcp/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/tuigoku1212/biomed-mcp/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/tuigoku1212/biomed-mcp/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/tuigoku1212/biomed-mcp/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/tuigoku1212/biomed-mcp/releases/tag/v0.1.0
