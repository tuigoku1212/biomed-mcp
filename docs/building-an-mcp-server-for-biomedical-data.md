# Tools an agent can trust: notes from building an MCP server for biomedical data

*December 2026 · written alongside biomed-mcp v0.2.1*

Ask a language model what a drug label warns about, or which trials are recruiting for a
condition, and you get a fluent answer. Whether it is true is another matter: the model's
memory is months old, it cannot show its sources, and when it does not know, it rarely says so.

So I built [biomed-mcp](https://github.com/tuigoku1212/biomed-mcp), a small
[Model Context Protocol](https://modelcontextprotocol.io) server that gives any MCP client
(Claude Desktop, Claude Code, IDE agents, your own agent loop) read-only tools over public
biomedical sources: PubMed, Europe PMC, ClinicalTrials.gov, UniProt and openFDA. The code is
the easy part. Most of the work went into a different question: **what makes a tool easy for a
model to use correctly?** Here is what I ended up believing.

## 1. The model is the user, so write for it

A human reads your API docs once. A model reads your tool description on every call, and it
has nothing else to go on. Three things helped most:

- **Signatures are documentation.** Each tool is a plain async Python function whose
  `Annotated` parameters carry ranges, enums and one-line descriptions. FastMCP turns them into
  the input schema, so the model sees `max_results: 1-50` before it ever calls the tool, and the
  same constraints are enforced when the function is called directly from Python.
- **Errors are instructions.** `"Not found"` is useless to a model. `"'EGFR' is not a UniProtKB
  accession … Use search_proteins to look up a protein or gene name"` tells it what to do
  next. Every expected failure in biomed-mcp is a typed error whose message names the source,
  says what went wrong in plain language, and suggests the next call. The MCP client receives
  it as an `isError` result instead of a stack trace, and the agent usually recovers on its own.
- **Validate before you spend a request.** PMIDs, NCT IDs, UniProt accessions and PMCIDs are
  checked against their official formats first. A bare number passed as a PMCID is rejected,
  not silently fetched, because a PMID and a PMCID can look alike and point at different papers.

## 2. Context is a budget

An open-access article can run past 100 kB of text. Dumping that into a context window is
expensive and buries the part the agent needed. The full-text tool in v0.2 works more like a
table of contents:

1. The first call returns the title, the abstract, the opening of the body, and an `outline`
   of numbered section headings, all within `max_chars`.
2. The agent then asks for just what it needs: `sections=["methods", "3.1"]`.

Tables, figure captions and references are opt-in. Long fields everywhere else (abstracts,
eligibility criteria, label sections) are cut at a word boundary with an explicit
`… [truncated, N more characters]` marker, so the model knows that text is missing instead of
assuming it read everything.

## 3. Citations are part of the schema

Every record carries a canonical URL: PubMed, Europe PMC, ClinicalTrials.gov, UniProt, DailyMed.
Searches also return a `search_url` that reproduces the query on the source website. Making the
URL a required output field means the agent always has something to cite, and a human
can check the claim in one click. For a biomedical assistant, I think "show me where that
came from" matters more than anything else.

## 4. Real APIs are slower and stranger than their docs

v0.2 added Europe PMC search and open-access full text. The offline test fixtures were built by
hand from the documented formats, so the weekly live test in GitHub Actions was the first time
the code met the real service. It failed, and the failures were more useful than the parts
that passed:

- In my probes, a `lite` search answered in about **a second**. The same search with
  abstracts (`core`) took **30 to 60 seconds**, and so did fetching an article's full text.
  The fix was a product decision more than a technical one: search now defaults to the fast
  form, abstracts are opt-in with a longer timeout, and the tool description tells the model
  about the trade-off.
- A PMCID with no full text did not always return 404. Sometimes it came back as an **HTML
  500 page** after half a minute. The error message now says that this can mean "no
  open-access full text" and points the model at the `is_open_access` flag.
- The first open-access hit for my test query was a **one-paragraph correction notice** with
  no sections at all. Real data contains odd records, and a test that assumes every article
  has a body outline will fail for reasons unrelated to the code.

I also changed what the live test treats as a failure. An upstream outage (502, 503, a timeout)
now skips the test with the reason, while a change in response shape still fails it. A live
test that goes red whenever someone else's service is busy soon stops being read.

## 5. Boring infrastructure keeps agents polite

- **Rate limits.** NCBI allows 3 requests per second without a key and 10 with one. A
  process-wide limiter hands out evenly spaced slots and switches rate automatically when
  `NCBI_API_KEY` is set.
- **Retries.** HTTP 429 and 5xx are retried at most twice, honouring `Retry-After`. Everything
  else fails fast.
- **An opt-in cache.** Agents repeat lookups, within a session and across sessions. Setting
  `BIOMED_MCP_CACHE_DIR` turns on an on-disk cache in front of every source. It stores only
  clean `200 OK` responses, never errors, and not even PubMed's error bodies that arrive with
  HTTP 200. Credentials are kept out of the cache key, files are written atomically, and
  expired or corrupt entries are simply refetched.
- **Privacy by default.** Trial records come back without investigator contact details. XML is
  parsed with `defusedxml`. Error messages never echo request URLs, so API keys sent as query
  parameters do not end up in transcripts.

## 6. Test offline, check online

The suite runs fully offline (175 tests, HTTP mocked with `respx`) on Python 3.11 to 3.13 in
CI. Fixtures are trimmed real responses where licences allow, and synthetic records otherwise.
A separate weekly workflow runs against the real APIs. The offline tests show that the code does
what I meant. The live run shows whether the world still matches what I meant.

## What's next

ChEMBL and RCSB PDB tools, pagination for every search tool, a Streamable HTTP transport for
shared deployments, and an eval harness to measure whether an agent with these tools gives
better-grounded answers than one without them. That last item connects to a sibling project,
[llm-eval-lab](https://github.com/tuigoku1212/llm-eval-lab).

If you build tools for agents, my one-line takeaway is this: **design the error messages and the
output budget as carefully as the happy path**. That is where an agent decides whether to
trust your tool.

*biomed-mcp is a research and engineering tool, not medical advice. Its outputs are excerpts of
public databases and must be checked against the primary source.*
