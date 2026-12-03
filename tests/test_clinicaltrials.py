import pytest
from pydantic import ValidationError

from biomed_mcp.clinicaltrials import (
    MAX_ELIGIBILITY_CHARS,
    MAX_LOCATIONS,
    get_clinical_trial,
    search_clinical_trials,
)
from biomed_mcp.errors import InvalidInputError, NotFoundError
from tests.conftest import load_json

API = "https://clinicaltrials.gov/api/v2/studies"
STUDY = f"{API}/NCT06120881"


# --- search_clinical_trials --------------------------------------------------------------------


async def test_search_maps_arguments_and_parses_summaries(respx_mock):
    route = respx_mock.get(API).respond(json=load_json("clinicaltrials_search.json"))

    result = await search_clinical_trials(
        condition="type 2 diabetes",
        intervention="metformin",
        status=["recruiting", "not yet recruiting"],
        max_results=3,
    )

    params = route.calls.last.request.url.params
    assert params["query.cond"] == "type 2 diabetes"
    assert params["query.intr"] == "metformin"
    assert params["filter.overallStatus"] == "RECRUITING,NOT_YET_RECRUITING"
    assert params["pageSize"] == "3"
    assert params["countTotal"] == "true"
    assert "protocolSection.identificationModule" in params["fields"]
    assert "query.term" not in params

    assert result.source == "ClinicalTrials.gov"
    assert result.total_count == 74
    assert result.returned == 3
    assert result.statuses == ["RECRUITING", "NOT_YET_RECRUITING"]
    assert result.search_url.endswith("search?cond=type+2+diabetes&intr=metformin")

    first = result.results[0]
    assert first.nct_id == "NCT06120881"
    assert first.title == "Precision Dosing of Metformin in Youth With T2D"
    assert first.status == "RECRUITING"
    assert first.phases == ["EARLY_PHASE1"]
    assert first.study_type == "INTERVENTIONAL"
    assert first.conditions == ["Type 2 Diabetes"]
    assert first.interventions == ["DRUG: Metformin"]
    assert first.sponsor == "University of California, San Francisco"
    assert first.enrollment == 20
    assert first.start_date == "2024-04-25"
    assert first.url == "https://clinicaltrials.gov/study/NCT06120881"


async def test_search_accepts_a_single_status_and_free_text(respx_mock):
    route = respx_mock.get(API).respond(json={"totalCount": 0, "studies": []})

    result = await search_clinical_trials(term="pediatric", status="active not recruiting")

    params = route.calls.last.request.url.params
    assert params["query.term"] == "pediatric"
    assert params["filter.overallStatus"] == "ACTIVE_NOT_RECRUITING"
    assert result.results == []


async def test_search_requires_some_query():
    with pytest.raises(InvalidInputError, match="at least one of condition"):
        await search_clinical_trials(condition="  ", status="RECRUITING")


async def test_search_rejects_unknown_status():
    with pytest.raises(ValidationError):
        await search_clinical_trials(condition="asthma", status="OPEN")


async def test_search_surfaces_upstream_validation_message(respx_mock):
    respx_mock.get(API).respond(400, text="Invalid value in parameter `query.cond`")

    with pytest.raises(InvalidInputError, match=r"query\.cond"):
        await search_clinical_trials(condition="asthma")


# --- get_clinical_trial ------------------------------------------------------------------------


async def test_get_trial_returns_key_details_without_contacts(respx_mock):
    respx_mock.get(STUDY).respond(json=load_json("clinicaltrials_study.json"))

    trial = await get_clinical_trial(" nct06120881 ")

    assert trial.nct_id == "NCT06120881"
    assert trial.official_title.startswith("Pilot Study of Precision Dosing of Metformin")
    assert trial.acronym == "PRECISE_T2D"
    assert trial.brief_summary.startswith("The purpose of this study")
    assert (trial.allocation, trial.masking) == ("RANDOMIZED", "TRIPLE")
    assert trial.primary_purpose == "TREATMENT"
    assert trial.collaborators == [
        "National Institute of Diabetes and Digestive and Kidney Diseases (NIDDK)"
    ]
    assert trial.has_results is False
    assert trial.last_updated == "2025-12-23"

    eligibility = trial.eligibility
    assert eligibility.criteria.startswith("Inclusion Criteria:\n* Age 10-21 years")
    assert (eligibility.minimum_age, eligibility.maximum_age) == ("10 Years", "21 Years")
    assert eligibility.healthy_volunteers is True

    assert len(trial.primary_outcomes) == 2
    assert trial.primary_outcomes[0].time_frame == "Measured at 3 months"
    assert len(trial.secondary_outcomes) == 9
    assert trial.location_count == 2
    assert trial.countries == ["United States"]
    assert trial.locations[0].city == "Oakland"
    assert "@" not in trial.model_dump_json()  # no contact e-mails leak into tool output


async def test_get_trial_caps_locations_and_truncates_long_text(respx_mock):
    study = load_json("clinicaltrials_study.json")
    protocol = study["protocolSection"]
    protocol["contactsLocationsModule"]["locations"] *= 10
    protocol["eligibilityModule"]["eligibilityCriteria"] = "word " * 2000
    respx_mock.get(STUDY).respond(json=study)

    trial = await get_clinical_trial("NCT06120881")

    assert trial.location_count == 20
    assert len(trial.locations) == MAX_LOCATIONS
    assert "[truncated" in trial.eligibility.criteria
    assert len(trial.eligibility.criteria) < MAX_ELIGIBILITY_CHARS + 60


async def test_get_trial_not_found(respx_mock):
    respx_mock.get(f"{API}/NCT99999999").respond(404, text="NCT number NCT99999999 not found")

    with pytest.raises(NotFoundError, match="No study found with NCT ID NCT99999999"):
        await get_clinical_trial("NCT99999999")


@pytest.mark.parametrize("bad", ["NCT123", "06120881", "NCT0612088X", "NCT061208810"])
async def test_get_trial_rejects_invalid_ids(bad):
    with pytest.raises(InvalidInputError, match="not a valid NCT ID"):
        await get_clinical_trial(bad)
