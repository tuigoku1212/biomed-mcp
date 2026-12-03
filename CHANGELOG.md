# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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

[Unreleased]: https://github.com/tuigoku1212/biomed-mcp/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/tuigoku1212/biomed-mcp/releases/tag/v0.1.0
