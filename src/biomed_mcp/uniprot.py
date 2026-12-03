"""UniProt tools backed by the UniProtKB REST API.

API docs: https://www.uniprot.org/help/api
"""

import re
from typing import Annotated, Any
from urllib.parse import quote

from pydantic import BaseModel, Field, StringConstraints, validate_call

from biomed_mcp import _http
from biomed_mcp._text import clean, truncate
from biomed_mcp.errors import InvalidInputError, NotFoundError, UpstreamError

SOURCE = "UniProt"
API_BASE = "https://rest.uniprot.org/uniprotkb"
ENTRY_URL = "https://www.uniprot.org/uniprotkb/{accession}/entry"
FASTA_URL = "https://rest.uniprot.org/uniprotkb/{accession}.fasta"
TIMEOUT_SECONDS = 20.0
MAX_FUNCTION_CHARS = 2000
MAX_ALT_NAMES = 5

# Ask UniProt for just the fields we use; full entries can exceed 150 kB.
_SUMMARY_FIELDS = "accession,id,reviewed,protein_name,gene_names,organism_name,organism_id,length"
_ENTRY_FIELDS = f"{_SUMMARY_FIELDS},mass,sequence,cc_function"
# Official accession format: https://www.uniprot.org/help/accession_numbers
_ACCESSION = re.compile(
    r"^(?:[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2})$"
)


class ProteinSummary(BaseModel):
    """One UniProtKB entry, summarised."""

    accession: str
    entry_name: str | None = Field(description="Mnemonic UniProtKB ID, e.g. INS_HUMAN.")
    reviewed: bool = Field(description="True for manually curated Swiss-Prot entries.")
    protein_name: str | None
    gene: str | None
    organism: str | None
    taxon_id: int | None
    length: int | None = Field(description="Sequence length in amino acids.")
    url: str = Field(description="UniProt entry page to cite.")


class ProteinSearchResult(BaseModel):
    """Result of :func:`search_proteins`."""

    source: str = SOURCE
    query: str = Field(description="The exact UniProt query that was run.")
    total_count: int | None
    returned: int
    results: list[ProteinSummary]
    search_url: str = Field(description="The same search on the UniProt website.")


class ProteinRecord(ProteinSummary):
    """Result of :func:`get_protein`."""

    source: str = SOURCE
    alternative_names: list[str]
    gene_synonyms: list[str]
    mass_da: int | None = Field(description="Molecular mass in daltons.")
    function: str | None = Field(description="Curated function summary, with PubMed citations.")
    sequence: str | None = Field(description="Amino-acid sequence (one-letter codes).")
    sequence_truncated: bool
    fasta_url: str


@validate_call
async def search_proteins(
    query: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=500),
        Field(
            description="Protein name, gene or keyword, e.g. 'insulin receptor'. UniProt "
            "syntax works too: use 'gene:EGFR' to match a gene symbol exactly."
        ),
    ],
    organism: Annotated[
        str | None,
        Field(
            max_length=100,
            description="Scientific/common name or NCBI taxonomy ID, e.g. 'Homo sapiens', '9606'.",
        ),
    ] = None,
    reviewed_only: Annotated[
        bool, Field(description="Only manually reviewed Swiss-Prot entries (recommended).")
    ] = True,
    max_results: Annotated[int, Field(ge=1, le=50, description="Entries to return (1-50).")] = 10,
) -> ProteinSearchResult:
    """Search UniProtKB for proteins by name, gene, keyword or function.

    Returns accession, entry name, protein and gene names, organism and sequence length for each
    hit, with a UniProt URL to cite. Restricting to an organism (e.g. 'Homo sapiens') and to
    reviewed Swiss-Prot entries gives far cleaner results. Use `get_protein` with an accession
    for the function summary and sequence.
    """
    clauses = [f"({query})"]
    if organism and organism.strip():
        clauses.append(_organism_clause(organism.strip()))
    if reviewed_only:
        clauses.append("(reviewed:true)")
    full_query = " AND ".join(clauses)

    params = {"query": full_query, "fields": _SUMMARY_FIELDS, "format": "json", "size": max_results}
    async with _http.new_client(TIMEOUT_SECONDS) as client:
        response = await _http.get(client, f"{API_BASE}/search", source=SOURCE, params=params)
    data = _http.json_body(response, SOURCE)
    if not isinstance(data, dict) or not isinstance(data.get("results", []), list):
        raise UpstreamError(SOURCE, "Unexpected search response format.")

    proteins = [ProteinSummary(**_summary_fields(e)) for e in data.get("results", [])]
    total = response.headers.get("X-Total-Results", "")
    return ProteinSearchResult(
        query=full_query,
        total_count=int(total) if total.isdigit() else None,
        returned=len(proteins),
        results=proteins,
        search_url=f"https://www.uniprot.org/uniprotkb?query={quote(full_query)}",
    )


@validate_call
async def get_protein(
    accession: Annotated[
        str,
        StringConstraints(strip_whitespace=True, to_upper=True, min_length=1, max_length=20),
        Field(description="UniProtKB accession, e.g. 'P01308' (insulin) or 'P00533' (EGFR)."),
    ],
    include_sequence: Annotated[bool, Field(description="Include the amino-acid sequence.")] = True,
    max_sequence_length: Annotated[
        int,
        Field(ge=10, le=40000, description="Truncate longer sequences to this many residues."),
    ] = 1000,
) -> ProteinRecord:
    """Get one UniProtKB protein entry by accession: names, gene, organism, function, sequence.

    Returns the recommended and alternative protein names, gene name and synonyms, organism,
    length, mass, the curated function summary (with PubMed citations) and the sequence
    (truncated to `max_sequence_length`; check `sequence_truncated`). Find accessions with
    `search_proteins`.
    """
    if not _ACCESSION.match(accession):
        raise InvalidInputError(
            SOURCE,
            f"'{accession}' is not a UniProtKB accession (e.g. P01308, A0A0C5B5G6). "
            "Use search_proteins to look up a protein or gene name.",
        )

    async with _http.new_client(TIMEOUT_SECONDS) as client:
        response = await _http.get(
            client,
            f"{API_BASE}/{accession}",
            source=SOURCE,
            params={"format": "json", "fields": _ENTRY_FIELDS},
            not_found=f"No UniProtKB entry with accession {accession}.",
        )
    entry = _http.json_body(response, SOURCE)
    if not isinstance(entry, dict):
        raise UpstreamError(SOURCE, "Unexpected entry response format.")
    if entry.get("entryType") == "Inactive":
        raise NotFoundError(SOURCE, _inactive_message(accession, entry))

    description = entry.get("proteinDescription") or {}
    sequence = (entry.get("sequence") or {}).get("value") if include_sequence else None
    truncated = sequence is not None and len(sequence) > max_sequence_length
    return ProteinRecord(
        **_summary_fields(entry),
        alternative_names=[
            name
            for alt in description.get("alternativeNames") or []
            if (name := (alt.get("fullName") or {}).get("value"))
        ][:MAX_ALT_NAMES],
        gene_synonyms=_gene_synonyms(entry.get("genes")),
        mass_da=(entry.get("sequence") or {}).get("molWeight"),
        function=truncate(_function_text(entry.get("comments")), MAX_FUNCTION_CHARS),
        sequence=sequence[:max_sequence_length] if sequence and truncated else sequence,
        sequence_truncated=truncated,
        fasta_url=FASTA_URL.format(accession=entry.get("primaryAccession", accession)),
    )


# --- Parsing -----------------------------------------------------------------------------------


def _summary_fields(entry: dict[str, Any]) -> dict[str, Any]:
    accession = entry.get("primaryAccession", "")
    organism = entry.get("organism") or {}
    return {
        "accession": accession,
        "entry_name": entry.get("uniProtkbId"),
        "reviewed": str(entry.get("entryType", "")).startswith("UniProtKB reviewed"),
        "protein_name": _protein_name(entry.get("proteinDescription") or {}),
        "gene": _gene_name(entry.get("genes")),
        "organism": organism.get("scientificName"),
        "taxon_id": organism.get("taxonId"),
        "length": (entry.get("sequence") or {}).get("length"),
        "url": ENTRY_URL.format(accession=accession),
    }


def _protein_name(description: dict[str, Any]) -> str | None:
    recommended = (description.get("recommendedName") or {}).get("fullName") or {}
    if recommended.get("value"):
        return recommended["value"]
    for submitted in description.get("submissionNames") or []:  # unreviewed (TrEMBL) entries
        name = (submitted.get("fullName") or {}).get("value")
        if name:
            return name
    return None


def _gene_name(genes: list[dict[str, Any]] | None) -> str | None:
    if not genes:
        return None
    first = genes[0]
    if (first.get("geneName") or {}).get("value"):
        return first["geneName"]["value"]
    for key in ("orderedLocusNames", "orfNames"):
        for item in first.get(key) or []:
            if item.get("value"):
                return item["value"]
    return None


def _gene_synonyms(genes: list[dict[str, Any]] | None) -> list[str]:
    if not genes:
        return []
    return [s["value"] for s in genes[0].get("synonyms") or [] if s.get("value")]


def _function_text(comments: list[dict[str, Any]] | None) -> str | None:
    texts = [
        text["value"]
        for comment in comments or []
        if comment.get("commentType") == "FUNCTION"
        for text in comment.get("texts") or []
        if text.get("value")
    ]
    return clean(" ".join(texts))


def _inactive_message(accession: str, entry: dict[str, Any]) -> str:
    reason = entry.get("inactiveReason") or {}
    kind = str(reason.get("inactiveReasonType", "inactive")).lower()
    successors = reason.get("mergeDemergeTo") or []
    hint = f" See {', '.join(successors)}." if successors else ""
    return f"UniProtKB entry {accession} is no longer active ({kind}).{hint}"


def _organism_clause(organism: str) -> str:
    if organism.isdigit():
        return f"(organism_id:{organism})"
    if '"' in organism or "\\" in organism:
        raise InvalidInputError(SOURCE, "Organism names must not contain quotes or backslashes.")
    return f'(organism_name:"{organism}")'
