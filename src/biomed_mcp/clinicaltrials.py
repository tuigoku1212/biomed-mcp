"""ClinicalTrials.gov tools backed by the registry's v2 REST API.

API docs: https://clinicaltrials.gov/data-api/api
"""

import re
from typing import Annotated, Any, Literal
from urllib.parse import urlencode

from pydantic import BaseModel, BeforeValidator, Field, validate_call

from biomed_mcp import _http
from biomed_mcp._text import clean, clean_lines, truncate
from biomed_mcp.errors import InvalidInputError, UpstreamError

SOURCE = "ClinicalTrials.gov"
API_BASE = "https://clinicaltrials.gov/api/v2/studies"
STUDY_URL = "https://clinicaltrials.gov/study/{nct_id}"
TIMEOUT_SECONDS = 20.0
MAX_SUMMARY_CHARS = 1500
MAX_ELIGIBILITY_CHARS = 3000
MAX_OUTCOMES = 10
MAX_LOCATIONS = 10

# Only the modules needed for summaries; full records can be very large.
_SEARCH_FIELDS = ",".join(
    [
        "protocolSection.identificationModule",
        "protocolSection.statusModule",
        "protocolSection.sponsorCollaboratorsModule",
        "protocolSection.conditionsModule",
        "protocolSection.designModule",
        "protocolSection.armsInterventionsModule.interventions",
    ]
)
_NCT_ID = re.compile(r"^NCT\d{8}$")

TrialStatus = Literal[
    "RECRUITING",
    "NOT_YET_RECRUITING",
    "ENROLLING_BY_INVITATION",
    "ACTIVE_NOT_RECRUITING",
    "COMPLETED",
    "SUSPENDED",
    "TERMINATED",
    "WITHDRAWN",
    "UNKNOWN",
    "AVAILABLE",
    "NO_LONGER_AVAILABLE",
    "TEMPORARILY_NOT_AVAILABLE",
    "APPROVED_FOR_MARKETING",
    "WITHHELD",
]


def _normalize_status(value: Any) -> Any:
    """Accept 'recruiting' or 'not yet recruiting' as well as the API's enum spelling."""
    if isinstance(value, str):
        return re.sub(r"[\s-]+", "_", value.strip()).upper()
    return value


_Status = Annotated[TrialStatus, BeforeValidator(_normalize_status)]


class TrialSummary(BaseModel):
    """One registered study, summarised."""

    nct_id: str
    title: str
    status: str | None
    phases: list[str]
    study_type: str | None
    conditions: list[str]
    interventions: list[str] = Field(description="'TYPE: name' strings, e.g. 'DRUG: Metformin'.")
    sponsor: str | None
    enrollment: int | None
    start_date: str | None
    primary_completion_date: str | None
    url: str = Field(description="Registry page to cite.")


class TrialSearchResult(BaseModel):
    """Result of :func:`search_clinical_trials`."""

    source: str = SOURCE
    condition: str | None
    intervention: str | None
    term: str | None
    statuses: list[str]
    total_count: int | None = Field(description="Total matching studies in the registry.")
    returned: int
    results: list[TrialSummary]
    search_url: str = Field(description="The same search on the ClinicalTrials.gov website.")


class Eligibility(BaseModel):
    criteria: str | None
    sex: str | None
    minimum_age: str | None
    maximum_age: str | None
    healthy_volunteers: bool | None


class Outcome(BaseModel):
    measure: str
    time_frame: str | None


class Site(BaseModel):
    facility: str | None
    city: str | None
    country: str | None
    status: str | None


class TrialDetail(TrialSummary):
    """Result of :func:`get_clinical_trial`."""

    source: str = SOURCE
    official_title: str | None
    acronym: str | None
    brief_summary: str | None
    allocation: str | None
    intervention_model: str | None
    primary_purpose: str | None
    masking: str | None
    completion_date: str | None
    last_updated: str | None
    has_results: bool
    collaborators: list[str]
    eligibility: Eligibility
    primary_outcomes: list[Outcome]
    secondary_outcomes: list[Outcome]
    location_count: int
    countries: list[str]
    locations: list[Site] = Field(
        description=f"Up to {MAX_LOCATIONS} sites. Contact details are deliberately omitted."
    )


@validate_call
async def search_clinical_trials(
    condition: Annotated[
        str | None,
        Field(max_length=300, description="Disease or condition, e.g. 'multiple myeloma'."),
    ] = None,
    intervention: Annotated[
        str | None,
        Field(max_length=300, description="Drug, biologic, device or procedure, e.g. 'CAR-T'."),
    ] = None,
    status: Annotated[
        _Status | list[_Status] | None,
        Field(description="Recruitment status filter: one value or a list."),
    ] = None,
    max_results: Annotated[int, Field(ge=1, le=50, description="Studies to return (1-50).")] = 10,
    term: Annotated[
        str | None,
        Field(max_length=300, description="Optional extra free-text terms (sponsor, city, ...)."),
    ] = None,
) -> TrialSearchResult:
    """Search ClinicalTrials.gov for registered clinical studies.

    Filter by condition, intervention and recruitment status (e.g. RECRUITING). At least one of
    `condition`, `intervention` or `term` is required. Returns compact summaries: NCT ID, title,
    status, phases, conditions, interventions, lead sponsor, enrollment and key dates, each with a
    registry URL to cite. Call `get_clinical_trial` for eligibility criteria, outcomes and sites.
    """
    condition, intervention, term = clean(condition), clean(intervention), clean(term)
    if not (condition or intervention or term):
        raise InvalidInputError(SOURCE, "Provide at least one of condition, intervention or term.")
    statuses = _as_status_list(status)

    params: dict[str, Any] = {
        "format": "json",
        "pageSize": max_results,
        "countTotal": "true",
        "fields": _SEARCH_FIELDS,
    }
    if condition:
        params["query.cond"] = condition
    if intervention:
        params["query.intr"] = intervention
    if term:
        params["query.term"] = term
    if statuses:
        params["filter.overallStatus"] = ",".join(statuses)

    async with _http.new_client(TIMEOUT_SECONDS) as client:
        response = await _http.get(client, API_BASE, source=SOURCE, params=params)
    data = _http.json_body(response, SOURCE)
    if not isinstance(data, dict) or not isinstance(data.get("studies", []), list):
        raise UpstreamError(SOURCE, "Unexpected search response format.")

    trials = [_summary(s) for s in data.get("studies", []) if isinstance(s, dict)]
    web_params = {"cond": condition, "intr": intervention, "term": term}
    return TrialSearchResult(
        condition=condition,
        intervention=intervention,
        term=term,
        statuses=statuses,
        total_count=data.get("totalCount"),
        returned=len(trials),
        results=trials,
        search_url="https://clinicaltrials.gov/search?"
        + urlencode({k: v for k, v in web_params.items() if v}),
    )


@validate_call
async def get_clinical_trial(
    nct_id: Annotated[str, Field(description="ClinicalTrials.gov identifier, e.g. 'NCT06120881'.")],
) -> TrialDetail:
    """Get the key details of one ClinicalTrials.gov study by its NCT ID.

    Returns the summary fields plus official title, brief summary, design (allocation, masking,
    purpose), eligibility criteria, primary and secondary outcomes, collaborators, results
    availability and up to 10 study sites with countries. Long text is truncated; the registry
    URL has the complete record.
    """
    normalized = nct_id.strip().upper()
    if not _NCT_ID.match(normalized):
        raise InvalidInputError(
            SOURCE,
            f"'{nct_id}' is not a valid NCT ID. Expected 'NCT' + 8 digits, e.g. NCT06120881.",
        )

    async with _http.new_client(TIMEOUT_SECONDS) as client:
        response = await _http.get(
            client,
            f"{API_BASE}/{normalized}",
            source=SOURCE,
            params={"format": "json"},
            not_found=f"No study found with NCT ID {normalized}.",
        )
    study = _http.json_body(response, SOURCE)
    if not isinstance(study, dict) or "protocolSection" not in study:
        raise UpstreamError(SOURCE, "Unexpected study response format.")
    return _detail(study)


# --- Parsing -----------------------------------------------------------------------------------


def _summary(study: dict[str, Any]) -> TrialSummary:
    return TrialSummary(**_summary_fields(study))


def _summary_fields(study: dict[str, Any]) -> dict[str, Any]:
    p = study.get("protocolSection") or {}
    ident = p.get("identificationModule") or {}
    status = p.get("statusModule") or {}
    design = p.get("designModule") or {}
    nct_id = ident.get("nctId", "")
    return {
        "nct_id": nct_id,
        "title": clean(ident.get("briefTitle")) or clean(ident.get("officialTitle")) or nct_id,
        "status": status.get("overallStatus"),
        "phases": list(design.get("phases") or []),
        "study_type": design.get("studyType"),
        "conditions": list((p.get("conditionsModule") or {}).get("conditions") or []),
        "interventions": [
            f"{i.get('type', 'OTHER')}: {i['name']}"
            for i in (p.get("armsInterventionsModule") or {}).get("interventions") or []
            if i.get("name")
        ],
        "sponsor": ((p.get("sponsorCollaboratorsModule") or {}).get("leadSponsor") or {}).get(
            "name"
        ),
        "enrollment": (design.get("enrollmentInfo") or {}).get("count"),
        "start_date": _date(status, "startDateStruct"),
        "primary_completion_date": _date(status, "primaryCompletionDateStruct"),
        "url": STUDY_URL.format(nct_id=nct_id),
    }


def _detail(study: dict[str, Any]) -> TrialDetail:
    p = study.get("protocolSection") or {}
    ident = p.get("identificationModule") or {}
    status = p.get("statusModule") or {}
    design_info = (p.get("designModule") or {}).get("designInfo") or {}
    eligibility = p.get("eligibilityModule") or {}
    outcomes = p.get("outcomesModule") or {}
    sponsors = p.get("sponsorCollaboratorsModule") or {}
    locations = (p.get("contactsLocationsModule") or {}).get("locations") or []

    countries = list(dict.fromkeys(loc["country"] for loc in locations if loc.get("country")))
    return TrialDetail(
        **_summary_fields(study),
        official_title=clean(ident.get("officialTitle")),
        acronym=ident.get("acronym"),
        brief_summary=truncate(
            clean((p.get("descriptionModule") or {}).get("briefSummary")), MAX_SUMMARY_CHARS
        ),
        allocation=design_info.get("allocation"),
        intervention_model=design_info.get("interventionModel"),
        primary_purpose=design_info.get("primaryPurpose"),
        masking=(design_info.get("maskingInfo") or {}).get("masking"),
        completion_date=_date(status, "completionDateStruct"),
        last_updated=_date(status, "lastUpdatePostDateStruct"),
        has_results=bool(study.get("hasResults")),
        collaborators=[c["name"] for c in sponsors.get("collaborators") or [] if c.get("name")],
        eligibility=Eligibility(
            criteria=truncate(
                clean_lines(eligibility.get("eligibilityCriteria")), MAX_ELIGIBILITY_CHARS
            ),
            sex=eligibility.get("sex"),
            minimum_age=eligibility.get("minimumAge"),
            maximum_age=eligibility.get("maximumAge"),
            healthy_volunteers=eligibility.get("healthyVolunteers"),
        ),
        primary_outcomes=_outcomes(outcomes.get("primaryOutcomes")),
        secondary_outcomes=_outcomes(outcomes.get("secondaryOutcomes")),
        location_count=len(locations),
        countries=countries,
        locations=[
            Site(
                facility=loc.get("facility"),
                city=loc.get("city"),
                country=loc.get("country"),
                status=loc.get("status"),
            )
            for loc in locations[:MAX_LOCATIONS]
        ],
    )


def _outcomes(items: list[dict[str, Any]] | None) -> list[Outcome]:
    return [
        Outcome(measure=clean(o["measure"]) or "", time_frame=clean(o.get("timeFrame")))
        for o in (items or [])[:MAX_OUTCOMES]
        if o.get("measure")
    ]


def _date(module: dict[str, Any], key: str) -> str | None:
    return (module.get(key) or {}).get("date")


def _as_status_list(status: str | list[str] | None) -> list[str]:
    if status is None:
        return []
    values = [status] if isinstance(status, str) else status
    return list(dict.fromkeys(values))
