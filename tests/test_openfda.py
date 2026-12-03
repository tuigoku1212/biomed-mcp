import pytest

from biomed_mcp.errors import InvalidInputError, NotFoundError
from biomed_mcp.openfda import DISCLAIMER, get_drug_label
from tests.conftest import load_json

URL = "https://api.fda.gov/drug/label.json"


async def test_picks_best_label_and_cleans_sections(respx_mock):
    route = respx_mock.get(URL).respond(json=load_json("openfda_label.json"))

    label = await get_drug_label("Metformin Hydrochloride", max_section_chars=300)

    params = route.calls.last.request.url.params
    assert params["search"] == (
        'openfda.brand_name:"Metformin Hydrochloride" OR '
        'openfda.generic_name:"Metformin Hydrochloride" OR '
        'openfda.substance_name:"Metformin Hydrochloride"'
    )
    assert params["limit"] == "10"
    assert "api_key" not in params

    # Exact-name, single-ingredient labels beat the combination product; newest version wins.
    assert label.manufacturer == "PD-Rx Pharmaceuticals, Inc."
    assert label.generic_names == ["METFORMIN HYDROCHLORIDE"]
    assert label.effective_date == "2026-11-09"
    assert label.routes == ["ORAL"]
    assert label.product_type == "HUMAN PRESCRIPTION DRUG"
    assert label.url == f"https://dailymed.nlm.nih.gov/dailymed/lookup.cfm?setid={label.set_id}"

    sections = label.sections
    assert sections.boxed_warning.startswith("WARNING: LACTIC ACIDOSIS")
    assert sections.indications_and_usage.startswith("Metformin hydrochloride tablets are")
    assert sections.dosage_and_administration.startswith("Adult Dosage")
    assert sections.contraindications.startswith("Metformin hydrochloride tablets are")
    assert not sections.warnings.startswith("5 WARNINGS")  # numbered heading removed
    for text in sections.model_dump().values():
        assert len(text) <= 300 + len(" … [truncated, 9,999 more characters]")
    assert "[truncated" in sections.boxed_warning

    assert label.total_matches == 3
    assert "Glipizide and Metformin Hydrochloride (REMEDYREPACK INC.)" in label.other_products
    assert label.data_last_updated == "2026-12-02"
    assert label.disclaimer == DISCLAIMER


async def test_falls_back_to_legacy_warnings_section(respx_mock):
    data = load_json("openfda_label.json")
    data["results"] = data["results"][:1]  # older-format label: "warnings", no boxed warning
    respx_mock.get(URL).respond(json=data)

    label = await get_drug_label("glipizide and metformin hydrochloride")

    assert label.sections.boxed_warning is None
    assert label.sections.warnings.startswith("SPECIAL WARNING ON INCREASED RISK")
    assert label.sections.indications_and_usage.startswith("Glipizide and metformin")


async def test_sends_api_key_when_configured(respx_mock, monkeypatch):
    monkeypatch.setenv("OPENFDA_API_KEY", "test-key")
    route = respx_mock.get(URL).respond(json=load_json("openfda_label.json"))

    await get_drug_label("metformin")

    assert route.calls.last.request.url.params["api_key"] == "test-key"


async def test_unknown_drug_is_not_found(respx_mock):
    respx_mock.get(URL).respond(
        404, json={"error": {"code": "NOT_FOUND", "message": "No matches found!"}}
    )

    with pytest.raises(NotFoundError, match="No FDA drug label matches 'zzqqxx'"):
        await get_drug_label("zzqqxx")


@pytest.mark.parametrize("bad", ['metformin" OR x', "brand_name:x", "back\\slash", "-dash"])
async def test_rejects_query_syntax_in_names(bad):
    with pytest.raises(InvalidInputError, match="Drug names may contain"):
        await get_drug_label(bad)
