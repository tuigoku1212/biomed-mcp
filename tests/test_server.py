"""End-to-end tests through a real MCP client session (in memory, HTTP mocked)."""

import logging

from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

from biomed_mcp import __version__
from biomed_mcp.server import create_server, guarded, mcp
from tests.conftest import load_bytes, load_json

EXPECTED_TOOLS = {
    "search_pubmed",
    "get_pubmed_abstract",
    "search_europepmc",
    "get_europepmc_full_text",
    "verify_quote",
    "search_clinical_trials",
    "get_clinical_trial",
    "search_proteins",
    "get_protein",
    "get_drug_label",
}


async def test_registers_every_tool_as_read_only_with_schemas():
    tools = await mcp.list_tools()

    assert {tool.name for tool in tools} == EXPECTED_TOOLS
    for tool in tools:
        assert tool.title
        assert tool.annotations.readOnlyHint is True
        assert tool.annotations.destructiveHint is False
        assert tool.annotations.openWorldHint is True
        assert tool.description
        assert not tool.description.startswith(" ")
        assert tool.outputSchema is not None, tool.name


async def test_input_schemas_expose_validation_constraints():
    tools = {tool.name: tool for tool in await create_server().list_tools()}

    pubmed_props = tools["search_pubmed"].inputSchema["properties"]
    assert (pubmed_props["max_results"]["minimum"], pubmed_props["max_results"]["maximum"]) == (
        1,
        50,
    )
    assert "description" in pubmed_props["query"]
    assert tools["search_pubmed"].inputSchema["required"] == ["query"]

    status_schema = tools["search_clinical_trials"].inputSchema["properties"]["status"]
    assert "RECRUITING" in status_schema["anyOf"][0]["enum"]

    full_text_props = tools["get_europepmc_full_text"].inputSchema["properties"]
    assert full_text_props["sections"]["anyOf"][0]["type"] == "array"
    assert full_text_props["sections"]["anyOf"][0]["maxItems"] == 20
    assert (full_text_props["max_chars"]["minimum"], full_text_props["max_chars"]["maximum"]) == (
        1000,
        100000,
    )

    quote_schema = tools["verify_quote"].inputSchema
    assert quote_schema["required"] == ["pmid", "quote"]
    quote_props = quote_schema["properties"]
    assert (quote_props["quote"]["minLength"], quote_props["quote"]["maxLength"]) == (10, 1000)
    assert quote_props["include_full_text"]["default"] is True


async def test_tool_call_returns_structured_content(respx_mock):
    respx_mock.get("https://rest.uniprot.org/uniprotkb/P01308").respond(
        json=load_json("uniprot_entry.json")
    )

    async with create_connected_server_and_client_session(mcp) as client:
        result = await client.call_tool(
            "get_protein", {"accession": "P01308", "max_sequence_length": 30}
        )

    assert result.isError is False
    assert result.structuredContent["gene"] == "INS"
    assert result.structuredContent["sequence_truncated"] is True
    assert result.structuredContent["url"] == "https://www.uniprot.org/uniprotkb/P01308/entry"


async def test_full_text_tool_accepts_a_single_section_name(respx_mock):
    respx_mock.get(
        "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC9900011/fullTextXML"
    ).respond(content=load_bytes("europepmc_fulltext.xml"))

    async with create_connected_server_and_client_session(mcp) as client:
        result = await client.call_tool(
            "get_europepmc_full_text", {"pmcid": "PMC9900011", "sections": "discussion"}
        )

    assert result.isError is False
    assert "## 4 Discussion" in result.structuredContent["text"]
    assert "## 1 Introduction" not in result.structuredContent["text"]


async def test_domain_errors_are_returned_to_the_model():
    async with create_connected_server_and_client_session(mcp) as client:
        result = await client.call_tool("get_clinical_trial", {"nct_id": "trial-42"})

    assert result.isError is True
    assert "[ClinicalTrials.gov] 'trial-42' is not a valid NCT ID" in result.content[0].text


async def test_argument_validation_errors_are_returned_to_the_model():
    async with create_connected_server_and_client_session(mcp) as client:
        result = await client.call_tool("search_pubmed", {"query": "CRISPR", "max_results": 500})

    assert result.isError is True
    assert "less than or equal to 50" in result.content[0].text


async def test_unexpected_exceptions_become_clear_tool_errors():
    async def broken_tool() -> dict:
        """A tool with a bug."""
        raise KeyError("results")

    server = FastMCP("test")
    server.add_tool(guarded(broken_tool))

    async with create_connected_server_and_client_session(server) as client:
        result = await client.call_tool("broken_tool", {})

    assert result.isError is True
    assert "Internal error in broken_tool (KeyError)" in result.content[0].text


def test_server_reports_its_own_version_and_keeps_http_logs_quiet():
    assert mcp._mcp_server.version == __version__
    # httpx logs request URLs (which can include API keys) at INFO level.
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
