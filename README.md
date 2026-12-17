# biomed-mcp

**An MCP server that gives LLM agents safe, typed, citable tools over public biomedical data: PubMed, Europe PMC, ClinicalTrials.gov, UniProt and openFDA.**

[![CI](https://github.com/tuigoku1212/biomed-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/tuigoku1212/biomed-mcp/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![MCP](https://img.shields.io/badge/MCP-server-8A2BE2)](https://modelcontextprotocol.io)

> **Not medical advice.** biomed-mcp is a research and engineering tool. Its outputs are excerpts of public databases, which can be incomplete or out of date, and must not be used for diagnosis, treatment or other clinical decisions. See the [disclaimer](#disclaimer).

## Why

LLM agents are increasingly asked biomedical questions: what a trial measures, what a protein does, what a drug label warns about, what the literature says. Answered from model memory alone, those answers can be stale, unverifiable or simply invented. Agents need **grounded** data with **citations** a human can check.

biomed-mcp exposes a small set of read-only tools over authoritative public sources through the [Model Context Protocol](https://modelcontextprotocol.io), so any MCP client (Claude Desktop, Claude Code, IDE agents, custom agents) can:

- **search and read** the primary record instead of guessing;
- get **compact, structured** results (typed JSON with an output schema) that fit in a context window;
- **cite** every claim, because every record carries a canonical URL;
- **check a quote** before using it, because `verify_quote` looks for the passage in the paper's own abstract and full text;
- **recover from mistakes**, because bad input and upstream failures come back as plain-language tool errors rather than crashes.

## Tools

| Tool | Source | Returns |
| --- | --- | --- |
| `search_pubmed(query, max_results, since_year, sort)` | PubMed (NCBI E-utilities) | PMID, title, first authors, journal, date, DOI/PMCID, PubMed URL; total hit count and query translation |
| `get_pubmed_abstract(pmid)` | PubMed | Abstract (structured sections kept), authors, journal, DOI, MeSH terms, keywords, PubMed + PMC links |
| `search_europepmc(query, max_results, open_access_only, include_abstracts, cursor)` | Europe PMC REST | Europe PMC id and source (PubMed, PMC, preprints, ...), PMID/PMCID/DOI, title, first authors, journal, year, open-access flag, Europe PMC URL, and a short abstract with `include_abstracts` (slower); hit count and `next_cursor` for paging |
| `get_europepmc_full_text(pmcid, sections, max_chars, include_tables_and_figures, include_references)` | Europe PMC (JATS full text) | Open-access article as clean Markdown-style text (title, abstract, numbered sections), section outline, PMID, DOI, journal, year, licence; optional tables, figures and references; cut to a character budget |
| `verify_quote(pmid, quote, pmcid, include_full_text)` | PubMed, then Europe PMC full text | Whether a quoted passage is in the paper verbatim, approximately (at least 90% similar after normalising case, punctuation and typography) or not at all; numbers in the quote that the source lacks; the closest source sentence and where it is (title, abstract or full-text section); which texts were searched; title, authors, journal, date, DOI and the PubMed URL to cite |
| `search_clinical_trials(condition, intervention, status, max_results, term)` | ClinicalTrials.gov API v2 | NCT ID, title, status, phases, conditions, interventions, sponsor, enrollment, key dates, registry URL |
| `get_clinical_trial(nct_id)` | ClinicalTrials.gov API v2 | Summary, design, eligibility criteria, primary/secondary outcomes, collaborators, sites and countries (no contact details) |
| `search_proteins(query, organism, reviewed_only, max_results)` | UniProtKB REST | Accession, entry name, protein and gene names, organism, length, UniProt URL |
| `get_protein(accession, include_sequence, max_sequence_length)` | UniProtKB REST | Names and synonyms, gene, organism, mass, curated function (with PubMed citations), sequence (optionally truncated), FASTA URL |
| `get_drug_label(drug_name, max_section_chars)` | openFDA drug labels | Boxed warning, indications, dosage, contraindications, warnings; manufacturer, pharmacologic class, label date, DailyMed URL |

All tools are annotated `readOnlyHint: true` and publish JSON Schemas for both inputs (with ranges, enums and descriptions) and outputs.

## Quickstart

You need [uv](https://docs.astral.sh/uv/getting-started/installation/). Nothing else: uv fetches a suitable Python (3.11+) and the dependencies.

**Run straight from GitHub** (no clone):

```bash
uvx --from git+https://github.com/tuigoku1212/biomed-mcp biomed-mcp
```

The server speaks MCP over stdio, so on its own it simply waits for a client. Normally your MCP client launches it for you, as configured below.

**From a local clone:**

```bash
git clone https://github.com/tuigoku1212/biomed-mcp.git
cd biomed-mcp
uv sync                                   # create .venv and install dependencies
uv run biomed-mcp                         # start the stdio server
uv run python examples/direct_calls.py    # call the tools directly, no MCP client needed
uv run pytest                             # offline test suite
```

To poke at the tools interactively, the [MCP Inspector](https://github.com/modelcontextprotocol/inspector) works well: `npx @modelcontextprotocol/inspector uv run biomed-mcp`.

### Claude Desktop

Add the server to `claude_desktop_config.json` (macOS: `~/Library/Application Support/Claude/`, Windows: `%APPDATA%\Claude\`) and restart Claude Desktop:

```json
{
  "mcpServers": {
    "biomed": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/tuigoku1212/biomed-mcp", "biomed-mcp"],
      "env": {
        "NCBI_EMAIL": "you@example.org"
      }
    }
  }
}
```

If Claude Desktop cannot find `uvx`, use its absolute path (`which uvx`). To run a local clone instead, use `"command": "uv"` with `"args": ["--directory", "/path/to/biomed-mcp", "run", "biomed-mcp"]`.

### Claude Code

```bash
claude mcp add biomed -- uvx --from git+https://github.com/tuigoku1212/biomed-mcp biomed-mcp
```

Pass environment variables with `-e`, for example `claude mcp add biomed -e NCBI_EMAIL=you@example.org -- uvx --from git+https://github.com/tuigoku1212/biomed-mcp biomed-mcp`.

### Configuration

All settings are optional environment variables.

| Variable | Effect |
| --- | --- |
| `NCBI_EMAIL` | Sent to NCBI with every E-utilities request, as [NCBI asks](https://www.ncbi.nlm.nih.gov/books/NBK25497/). Strongly recommended. |
| `NCBI_API_KEY` | Raises the NCBI rate limit from 3 to 10 requests/second (free with an NCBI account; see [API keys](https://www.ncbi.nlm.nih.gov/books/NBK25497/)). |
| `OPENFDA_API_KEY` | Raises openFDA's anonymous daily quota ([get a key](https://open.fda.gov/apis/authentication/)). |
| `BIOMED_MCP_CACHE_DIR` | Enables the on-disk response cache in this directory (see below). Off when unset. |
| `BIOMED_MCP_CACHE_TTL` | How long cached responses stay fresh: seconds, or a number with `s`/`m`/`h`/`d` (e.g. `90m`, `7d`). Default `24h`; `0` turns the cache off. |

Europe PMC, ClinicalTrials.gov and UniProt need no credentials.

### Response cache

Agents often repeat the same lookups within a session or across sessions. Point `BIOMED_MCP_CACHE_DIR` at a directory (for example `~/.cache/biomed-mcp`) and every source shares an on-disk cache of successful responses:

- Only plain `200 OK` responses are stored, and only when they were not redirected and have a non-empty, well-formed body. Errors are never cached, and neither are PubMed error messages that arrive with HTTP 200, so a transient failure cannot stick.
- Entries are keyed by a SHA-256 of the method, URL and sorted query parameters. `api_key` and `email` are left out of the key, so nothing derived from your credentials is written to disk and rotating a key keeps the cache warm.
- Each entry is one file, written to a temporary name and moved into place atomically. Expired, corrupt or unreadable entries are ignored and refetched; if the directory is not writable the server logs a warning and carries on uncached.
- Cache hits skip the network and NCBI's rate limiter. Nothing is evicted automatically: delete the directory to clear the cache.

## Example

**An agent conversation** (illustrative: the flow is real, but the IDs and numbers below are placeholders, not actual records):

> **User:** What does the recent literature say about cytokine release syndrome with BCMA-directed CAR-T, and are any trials recruiting?
>
> **Agent** calls `search_pubmed(query="BCMA CAR-T cytokine release syndrome", since_year=2022, sort="date", max_results=5)`
> and receives five summaries, each with a PMID, journal, date and `https://pubmed.ncbi.nlm.nih.gov/<PMID>/` URL.
>
> **Agent** calls `get_pubmed_abstract(pmid="<PMID>")` for the two most relevant hits
> and reads the BACKGROUND / METHODS / RESULTS / CONCLUSIONS sections before summarising.
>
> **Agent** calls `search_clinical_trials(condition="multiple myeloma", intervention="BCMA CAR-T", status=["RECRUITING", "NOT_YET_RECRUITING"])`
> and receives `total_count: <N>` plus the first studies, each with phase, sponsor and `https://clinicaltrials.gov/study/<NCT ID>`.
>
> **Agent** answers with a short synthesis in which every statement carries a numbered citation, followed by the sources:
> `[1] https://pubmed.ncbi.nlm.nih.gov/<PMID>/` · `[2] …` · `[3] https://clinicaltrials.gov/study/<NCT ID>`

**Reading open-access full text with Europe PMC.** A whole article can exceed 100 kB, so the full-text tool returns an outline and a character budget, and the agent then asks only for the sections it needs:

> **Agent** calls `search_europepmc(query="CAR-T IL-6 kinetics", open_access_only=true, max_results=3)`
> and picks a hit with `is_open_access: true` and a `pmcid`.
>
> **Agent** calls `get_europepmc_full_text(pmcid="<PMCID>", max_chars=4000)`
> and reads the abstract, the start of the body and the `outline`.
>
> **Agent** calls `get_europepmc_full_text(pmcid="<PMCID>", sections=["methods", "3.1"], include_tables_and_figures=true)`
> to read just the methods and one results subsection, tables included, before answering with the Europe PMC URL as the citation.

The result for the synthetic article in the offline test fixtures, called with `sections=["2.2"]` (section 2.2 and its subsection, LaTeX kept for the formula):

```json
{
  "source": "Europe PMC",
  "pmcid": "PMC9900011",
  "pmid": "90000011",
  "doi": "10.5555/example.2025.010011",
  "title": "Serum IL-6 kinetics after CD19-directed CAR T-cell infusion: a synthetic cohort study",
  "journal": "Journal of Example Immunotherapy",
  "year": 2025,
  "license": "https://creativecommons.org/licenses/by/4.0/",
  "outline": ["1 Introduction", "2 Methods", "2.1 Synthetic cohort", "2.2 Statistical analysis", "2.2.1 Sensitivity analyses", "3 Results", "3.1 Predictors of severe CRS", "4 Discussion", "5 Acknowledgements", "6 Footnotes"],
  "text": "# Serum IL-6 kinetics after CD19-directed CAR T-cell infusion: a synthetic cohort study\n\n### 2.2 Statistical analysis\n\nSerum IL-6 was modelled as\n\n(1) $$\\log C(t) = \\alpha + \\beta t$$\n\nwhere t is days since infusion.\n\n#### 2.2.1 Sensitivity analyses\n\nExcluding early deaths did not change the estimates.",
  "truncated": false,
  "total_chars": 303,
  "url": "https://europepmc.org/article/PMC/PMC9900011"
}
```

**Checking a quote before citing it.** Agents misquote: a number drifts, a qualifier goes missing, a sentence comes from the wrong paper. `verify_quote` looks the passage up in the paper and hands back the source's own sentence. Against the synthetic PubMed fixture, with a deliberately wrong number:

> **Agent** calls `verify_quote(pmid="90000001", quote="CRS of any grade occurred in 17% of patients")`

```json
{
  "source": "PubMed",
  "pmid": "90000001",
  "pmcid": "PMC9900001",
  "quote": "CRS of any grade occurred in 17% of patients",
  "verdict": "approximate",
  "similarity": 0.977,
  "best_match": {
    "text": "CRS of any grade occurred in 71% of patients; grade ≥3 events were associated with higher peak IL-6 (p<0.001) and CD4+ expansion.",
    "location": "abstract (RESULTS)"
  },
  "checked": ["title", "abstract"],
  "full_text_checked": false,
  "numbers_not_in_source": ["17"],
  "note": "Misquoted figure: the closest passage, in the abstract (RESULTS), is 98% similar but does not contain 17. Quote `best_match.text` with the source's numbers, not your wording. The full text was not searched (Europe PMC has no open-access full text for PMC9900001), so it may contain the exact wording. Read it before quoting: https://pmc.ncbi.nlm.nih.gov/articles/PMC9900001/.",
  "title": "Early cytokine release syndrome after CD19-directed CAR T-cell therapy: a retrospective cohort study.",
  "authors": ["Nguyen AT", "Okafor BC", "Example CAR-T Outcomes Network"],
  "journal": "Journal of example immunotherapy",
  "pub_date": "2024 Mar",
  "doi": "10.5555/example.2024.008123",
  "url": "https://pubmed.ncbi.nlm.nih.gov/90000001/",
  "full_text_url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC9900001/"
}
```

**A real tool result**, from `get_protein(accession="P01308", max_sequence_length=24)` (function text shortened here):

```json
{
  "accession": "P01308",
  "entry_name": "INS_HUMAN",
  "reviewed": true,
  "protein_name": "Insulin",
  "gene": "INS",
  "organism": "Homo sapiens",
  "taxon_id": 9606,
  "length": 110,
  "url": "https://www.uniprot.org/uniprotkb/P01308/entry",
  "source": "UniProt",
  "alternative_names": [],
  "gene_synonyms": [],
  "mass_da": 11981,
  "function": "Hormone secreted by pancreatic islet beta cells, that is the principal anabolic regulator of glucose, lipid, and protein metabolism … (PubMed:32291281) …",
  "sequence": "MALWMRLLPLLALLALWGPDPAAA",
  "sequence_truncated": true,
  "fasta_url": "https://rest.uniprot.org/uniprotkb/P01308.fasta"
}
```

## Architecture

```mermaid
flowchart LR
    client["MCP client<br/>Claude Desktop · Claude Code · agents"] -- "JSON-RPC over stdio" --> server["server.py<br/>FastMCP · tool registry · error guard"]
    server --> pubmed["pubmed.py"]
    server --> europepmc["europepmc.py"]
    server --> trials["clinicaltrials.py"]
    server --> uniprot["uniprot.py"]
    server --> openfda["openfda.py"]
    server --> quotes["quotes.py"]
    quotes --> pubmed & europepmc
    pubmed -. "≤ 3 req/s (10 with key)" .-> limiter["ratelimit.py"]
    pubmed & europepmc & trials & uniprot & openfda --> http["_http.py<br/>timeouts · retries · error mapping"]
    http <-. "opt-in" .-> cache[("_cache.py<br/>on-disk response cache")]
    http --> apis[("NCBI E-utilities · Europe PMC REST<br/>ClinicalTrials.gov v2 · UniProt REST · openFDA")]
```

```text
src/biomed_mcp/
├── server.py           # thin: registers the tool functions with FastMCP, runs stdio
├── pubmed.py           # esearch + esummary, efetch (XML) for abstracts
├── europepmc.py        # /search and /{PMCID}/fullTextXML (JATS → sectioned text)
├── clinicaltrials.py   # /api/v2/studies search and single-study lookup
├── uniprot.py          # /uniprotkb/search and /uniprotkb/{accession}
├── openfda.py          # /drug/label.json lookup and best-label ranking
├── quotes.py           # verify_quote: a quoted passage against the abstract and full text
├── _http.py            # shared client factory, retries, HTTP status → error mapping
├── _cache.py           # opt-in on-disk response cache used by _http.get
├── ratelimit.py        # asyncio rate limiter used for NCBI
├── _text.py            # whitespace cleanup and truncation helpers
└── errors.py           # BiomedError → InvalidInputError / NotFoundError / UpstreamError
```

Each data source is one self-contained module of plain async functions. A function's signature (with `Annotated` pydantic constraints) becomes the tool's input schema, its docstring becomes the tool description, and its pydantic return model becomes the output schema. `server.py` only registers them, so the same functions are usable directly from Python (see [`examples/direct_calls.py`](examples/direct_calls.py)). `quotes.py` is the one module without an API of its own: it reads the paper through `pubmed.py` and `europepmc.py`.

## Design notes

The reasoning behind these choices, and what the real APIs taught me, is in the write-up
[*Tools an agent can trust: notes from building an MCP server for biomedical data*](docs/building-an-mcp-server-for-biomedical-data.md).

- **Rate limiting.** NCBI allows 3 requests/second without an API key and 10 with one. A process-wide limiter hands out evenly spaced time slots (no locks, safe under concurrent tool calls), and the rate switches automatically when `NCBI_API_KEY` is set. Every request identifies the client with `tool=biomed-mcp` and, if configured, `email`.
- **Retries and timeouts.** Each source has its own timeout (15 to 20 s; 60 s for Europe PMC abstracts and full text, which can be slow; 5 s to connect). HTTP 429 and 5xx responses are retried at most twice with exponential backoff, honouring `Retry-After`. Everything else fails fast.
- **Compact output.** Searches return summaries; detail tools return one record. Long text (abstracts, eligibility criteria, label sections, function annotations) is truncated at a word boundary with an explicit `… [truncated, N more characters]` marker, and lists are capped (authors, outcomes, sites). Where the API supports it, only the needed fields are requested (UniProt `fields`, ClinicalTrials.gov `fields`), which also keeps responses small.
- **Full text on a budget.** `get_europepmc_full_text` flattens the JATS XML into Markdown-style text with numbered headings (`2.1 Cohort`), drops tables, figures, file links and references unless asked, and cuts the result to `max_chars` (20,000 by default). The `outline` lists every section, so an agent can request just `["methods"]` or `["3.1"]` instead of paging through a whole article.
- **Citations.** Every record includes a canonical `url` (PubMed, Europe PMC, ClinicalTrials.gov, UniProt, DailyMed); searches add a `search_url` that reproduces the query on the source website, and PubMed records include DOI and a PubMed Central link when free full text exists.
- **Quote checks.** `verify_quote` searches the PubMed title and abstract first and, unless they already match word for word, the open-access full text from Europe PMC (abstract, sections, captions and tables; not the references). *Verbatim* means the same characters, whitespace aside. Otherwise both texts are normalised (Unicode NFKC, Unicode dashes and quotation marks folded, case folded, punctuation dropped, whitespace collapsed), and every sentence, or run of up to six consecutive sentences, is scored with `difflib.SequenceMatcher` against the quote's best-aligned stretch of the same length. A best score of 0.9 or more is *approximate*: that accepts a changed number or one swapped word in a sentence-length quote, and rejects a sentence that only shares the quote's frame. A ratio measures wording, not meaning (*least common* for *most common* still scores about 0.95), so an approximate match always returns the source's own sentence to quote instead, and figures are compared separately: `numbers_not_in_source` lists any number in the quote that the source passage lacks (*17%* quoted for *71%* scores 0.98 but is flagged). When the full text cannot be read (no PMCID, not open access, Europe PMC down), the result says so: a miss is reported as a miss in the title and abstract, never as a passage the paper lacks.
- **Error handling.** Expected failures raise typed `BiomedError`s whose messages are written for the model: which source failed, why, and what to try next (for example, *"'EGFR' is not a UniProtKB accession … Use search_proteins to look up a protein or gene name"*). MCP clients receive them as `isError: true` tool results. Unexpected exceptions are logged and returned as a clear internal-error message instead of a stack trace.
- **Input validation.** The same `Annotated` constraints are enforced whether a tool is called through MCP (FastMCP's argument model) or directly from Python (`pydantic.validate_call`), and they are published in the input schema so the model can see them up front. Identifiers are checked against their official formats (PMID, NCT ID, UniProt accession) before any request is made, and drug names are allow-listed so they cannot inject openFDA query syntax.
- **Safety and privacy.** All tools are read-only. XML is parsed with `defusedxml`. Trial records are returned without investigator or site contact details. Error messages never echo request URLs, and the HTTP client's URL logging is silenced, so API keys sent as query parameters do not end up in transcripts or client logs.
- **Caching.** The opt-in [response cache](#response-cache) lives in the shared HTTP layer, so every source gets it without source-specific code; sources can only veto storing a response (PubMed does, for error bodies sent with HTTP 200).
- **Simplicity over cleverness.** Each tool call uses a short-lived HTTP client: no shared state to manage across event loops, and the cost is negligible at agent call rates. Connection pooling is on the roadmap.

## Development

```bash
uv sync                       # install runtime + dev dependencies
uv run ruff check .           # lint
uv run ruff format --check .  # formatting
uv run pytest                 # offline tests (HTTP mocked with respx)
uv run pytest --live -m live  # optional smoke test against the real APIs
```

The test suite runs fully offline. Fixtures in `tests/fixtures/` are trimmed real responses from ClinicalTrials.gov, UniProt and openFDA (contact details removed); the PubMed and Europe PMC fixtures are hand-built after the documented E-utilities, Europe PMC REST and JATS formats, with synthetic records. CI runs lint, format and tests on Python 3.11, 3.12 and 3.13; a weekly [live workflow](.github/workflows/live.yml) checks every source, Europe PMC included, against the real APIs.

## Roadmap

- [x] Europe PMC: full-text search and retrieval for open-access articles
- [ ] ChEMBL: compounds, bioactivity, mechanisms of action and targets
- [ ] RCSB PDB: structure search and entry metadata
- [x] Response caching (TTL, optional on-disk)
- [ ] Pooled connections
- [ ] Streamable HTTP transport for remote / multi-user deployment
- [ ] openFDA adverse events (FAERS) and recalls
- [ ] Pagination for the remaining search tools (Europe PMC has cursors)
- [ ] Migrate to MCP Python SDK v2 (`MCPServer`)
- [ ] Publish to PyPI

## Contributing

Issues and pull requests are welcome. To add a data source:

1. Create one module under `src/biomed_mcp/` with async functions whose `Annotated` signatures and docstrings read well as tool schemas and descriptions, and pydantic return models that include a `url` for citation.
2. Route HTTP through `_http.get` so timeouts, retries and error messages stay consistent.
3. Add trimmed fixtures captured from real responses to `tests/fixtures/`, with offline tests for parsing, validation and error paths.
4. Register the functions in `server.TOOLS` and document them in the tools table above.

Please run `uv run ruff check . && uv run ruff format --check . && uv run pytest` before opening a pull request, and add an entry to [`CHANGELOG.md`](CHANGELOG.md).

## License

[MIT](LICENSE) © 2026 tuigoku1212

## Disclaimer

biomed-mcp is provided for **research and educational use only**. It is **not a medical device and does not provide medical advice**. Tool outputs are automated, possibly truncated excerpts of third-party databases that may be incomplete, outdated or wrong, and they can be misread by both people and language models. Always verify information against the primary source and consult qualified healthcare professionals for medical decisions.

This project is not affiliated with or endorsed by the U.S. National Library of Medicine, NCBI, Europe PMC, EMBL-EBI, ClinicalTrials.gov, the UniProt Consortium or the U.S. Food and Drug Administration. Use of each data source is subject to its own terms; see [NCBI](https://www.ncbi.nlm.nih.gov/home/about/policies/), [Europe PMC](https://europepmc.org/Copyright), [ClinicalTrials.gov](https://clinicaltrials.gov/about-site/terms-conditions), [UniProt](https://www.uniprot.org/help/license) and [openFDA](https://open.fda.gov/terms/). Full text returned by `get_europepmc_full_text` keeps the article's own licence, reported in its `license` field.
