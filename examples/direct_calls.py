"""Call biomed-mcp's tool functions directly, without an MCP client.

Every tool is a plain async function that validates its arguments and returns a pydantic
model, so the code that serves an agent also works in scripts, notebooks and eval harnesses.

    uv run python examples/direct_calls.py

Needs network access. Set NCBI_EMAIL (and optionally NCBI_API_KEY) to identify yourself to NCBI,
and BIOMED_MCP_CACHE_DIR to make a second run answer from the on-disk cache.
"""

import asyncio

from biomed_mcp import clinicaltrials, europepmc, openfda, pubmed, uniprot
from biomed_mcp.errors import BiomedError


async def main() -> None:
    # 1. Literature: newest PubMed hits for a query, then one abstract.
    try:
        papers = await pubmed.search_pubmed(
            "BCMA CAR-T cytokine release syndrome", max_results=3, since_year=2022, sort="date"
        )
        print(f"PubMed: {papers.total_count} matches")
        for paper in papers.results:
            print(f"  PMID {paper.pmid} ({paper.pub_date}) {paper.title}\n    {paper.url}")
        if papers.results:
            abstract = await pubmed.get_pubmed_abstract(papers.results[0].pmid)
            print(f"  Abstract: {(abstract.abstract or '(none)')[:300]}...")
    except BiomedError as exc:  # e.g. NCBI rate limiting; the message says what to do
        print(f"PubMed unavailable: {exc}")

    # 2. Open-access full text: find an OA article in Europe PMC, read its outline, then only
    #    the methods, within a character budget.
    hits = await europepmc.search_europepmc(
        "BCMA CAR-T cytokine release syndrome", max_results=3, open_access_only=True
    )
    print(f"\nEurope PMC: {hits.total_count} open-access matches")
    pmcids = [hit.pmcid for hit in hits.results if hit.pmcid]
    if pmcids:
        article = await europepmc.get_europepmc_full_text(pmcids[0], max_chars=1500)
        print(f"  {article.title} ({article.journal}, {article.year})\n    {article.url}")
        print(f"  Outline: {'; '.join(article.outline[:8])}")
        try:
            methods = await europepmc.get_europepmc_full_text(
                pmcids[0], sections=["methods"], max_chars=1000
            )
            print(f"  Methods ({methods.total_chars:,} characters in full):\n{methods.text}")
        except BiomedError as exc:  # e.g. the article has no section titled "methods"
            print(f"  {exc}")

    # 3. Registered trials: recruiting CAR-T studies in multiple myeloma.
    trials = await clinicaltrials.search_clinical_trials(
        condition="multiple myeloma", intervention="CAR-T", status="RECRUITING", max_results=3
    )
    print(f"\nClinicalTrials.gov: {trials.total_count} recruiting studies")
    for trial in trials.results:
        phases = ", ".join(trial.phases) or "n/a"
        print(f"  {trial.nct_id} [{phases}] {trial.title}\n    {trial.url}")

    # 4. Proteins: a curated UniProt entry with a truncated sequence.
    egfr = await uniprot.get_protein("P00533", max_sequence_length=40)
    print(f"\nUniProt: {egfr.protein_name} ({egfr.gene}, {egfr.organism}), {egfr.length} aa")
    print(f"  Sequence: {egfr.sequence}... (truncated: {egfr.sequence_truncated})")
    print(f"  {egfr.url}")

    # 5. Drug labels: key sections of an FDA label, truncated for an LLM context window.
    label = await openfda.get_drug_label("metformin", max_section_chars=250)
    print(f"\nopenFDA: {', '.join(label.generic_names)} label ({label.effective_date})")
    print(f"  Indications: {label.sections.indications_and_usage}")
    print(f"  {label.url}")

    # Errors are typed and readable: exactly what an agent sees as a tool error.
    try:
        await clinicaltrials.get_clinical_trial("NCT123")
    except BiomedError as exc:
        print(f"\nExpected error: {exc}")

    # Results serialise to the same JSON that MCP clients receive as structured content.
    print("\n" + egfr.model_dump_json(indent=2, include={"accession", "gene", "length", "url"}))


if __name__ == "__main__":
    asyncio.run(main())
