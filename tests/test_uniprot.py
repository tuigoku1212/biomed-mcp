import pytest

from biomed_mcp.errors import InvalidInputError, NotFoundError
from biomed_mcp.uniprot import get_protein, search_proteins
from tests.conftest import load_json

API = "https://rest.uniprot.org/uniprotkb"


# --- search_proteins ---------------------------------------------------------------------------


async def test_search_builds_query_and_reads_total(respx_mock):
    route = respx_mock.get(f"{API}/search").respond(
        json=load_json("uniprot_search.json"), headers={"X-Total-Results": "1144"}
    )

    result = await search_proteins("insulin", organism="human", max_results=3)

    params = route.calls.last.request.url.params
    assert params["query"] == '(insulin) AND (organism_name:"human") AND (reviewed:true)'
    assert params["size"] == "3"
    assert params["format"] == "json"
    assert params["fields"].startswith("accession,id,reviewed")

    assert result.source == "UniProt"
    assert result.total_count == 1144
    assert result.returned == 3
    assert result.search_url.startswith("https://www.uniprot.org/uniprotkb?query=%28insulin%29")

    insulin = result.results[0]
    assert insulin.accession == "P01308"
    assert insulin.entry_name == "INS_HUMAN"
    assert insulin.reviewed is True
    assert insulin.protein_name == "Insulin"
    assert insulin.gene == "INS"
    assert (insulin.organism, insulin.taxon_id) == ("Homo sapiens", 9606)
    assert insulin.length == 110
    assert insulin.url == "https://www.uniprot.org/uniprotkb/P01308/entry"
    assert [p.gene for p in result.results] == ["INS", "INSR", "IDE"]


async def test_search_by_taxon_id_including_unreviewed(respx_mock):
    route = respx_mock.get(f"{API}/search").respond(json={"results": []})

    result = await search_proteins("EGFR", organism="9606", reviewed_only=False)

    assert route.calls.last.request.url.params["query"] == "(EGFR) AND (organism_id:9606)"
    assert result.total_count is None
    assert result.results == []


async def test_search_rejects_quotes_in_organism():
    with pytest.raises(InvalidInputError, match="quotes"):
        await search_proteins("EGFR", organism='Homo "sapiens"')


async def test_search_surfaces_query_syntax_errors(respx_mock):
    respx_mock.get(f"{API}/search").respond(
        400, json={"url": f"{API}/search", "messages": ["query parameter has an invalid syntax"]}
    )

    with pytest.raises(InvalidInputError, match="invalid syntax"):
        await search_proteins("((((")


# --- get_protein -------------------------------------------------------------------------------


async def test_get_protein_parses_entry(respx_mock):
    route = respx_mock.get(f"{API}/P01308").respond(json=load_json("uniprot_entry.json"))

    protein = await get_protein(" p01308 ")

    fields = route.calls.last.request.url.params["fields"]
    assert "sequence" in fields
    assert "cc_function" in fields
    assert protein.accession == "P01308"
    assert protein.protein_name == "Insulin"
    assert protein.gene == "INS"
    assert protein.reviewed is True
    assert protein.mass_da == 11981
    assert protein.function.startswith("Hormone secreted by pancreatic islet beta cells")
    assert "PubMed:" in protein.function  # citations preserved for grounding
    assert protein.sequence.startswith("MALWMRLLPLL")
    assert len(protein.sequence) == protein.length == 110
    assert protein.sequence_truncated is False
    assert protein.fasta_url == "https://rest.uniprot.org/uniprotkb/P01308.fasta"


async def test_get_protein_truncates_or_omits_sequence(respx_mock):
    respx_mock.get(f"{API}/P01308").respond(json=load_json("uniprot_entry.json"))

    short = await get_protein("P01308", max_sequence_length=20)
    assert short.sequence == "MALWMRLLPLLALLALWGPD"
    assert short.sequence_truncated is True

    without = await get_protein("P01308", include_sequence=False)
    assert without.sequence is None
    assert without.sequence_truncated is False


async def test_get_protein_handles_unreviewed_entry_naming(respx_mock):
    entry = {
        "entryType": "UniProtKB unreviewed (TrEMBL)",
        "primaryAccession": "A0A0C5B5G6",
        "uniProtkbId": "A0A0C5B5G6_HUMAN",
        "organism": {"scientificName": "Homo sapiens", "taxonId": 9606},
        "proteinDescription": {"submissionNames": [{"fullName": {"value": "Example protein"}}]},
        "genes": [{"orfNames": [{"value": "ORF123"}]}],
        "sequence": {"value": "MKT", "length": 3, "molWeight": 350},
    }
    respx_mock.get(f"{API}/A0A0C5B5G6").respond(json=entry)

    protein = await get_protein("A0A0C5B5G6")

    assert protein.reviewed is False
    assert protein.protein_name == "Example protein"
    assert protein.gene == "ORF123"
    assert protein.function is None


async def test_get_protein_reports_inactive_entries(respx_mock):
    respx_mock.get(f"{API}/A0A001").respond(
        json={
            "entryType": "Inactive",
            "primaryAccession": "A0A001",
            "inactiveReason": {"inactiveReasonType": "MERGED", "mergeDemergeTo": ["P01308"]},
        }
    )

    with pytest.raises(NotFoundError, match=r"no longer active \(merged\)\. See P01308"):
        await get_protein("A0A001")


async def test_get_protein_not_found(respx_mock):
    respx_mock.get(f"{API}/Q00000").respond(404, json={"messages": ["Resource not found"]})

    with pytest.raises(NotFoundError, match="No UniProtKB entry with accession Q00000"):
        await get_protein("Q00000")


@pytest.mark.parametrize("bad", ["EGFR", "INS_HUMAN", "P0130", "P01308-2"])
async def test_get_protein_rejects_non_accessions(bad):
    with pytest.raises(InvalidInputError, match="search_proteins"):
        await get_protein(bad)
