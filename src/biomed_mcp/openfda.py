"""openFDA drug-label tool backed by the ``/drug/label.json`` endpoint.

API docs: https://open.fda.gov/apis/drug/label/

An optional ``OPENFDA_API_KEY`` raises the anonymous rate limits (240 requests/minute and 1,000
per day per IP at the time of writing).
"""

import os
import re
from typing import Annotated, Any

from pydantic import BaseModel, Field, StringConstraints, validate_call

from biomed_mcp import _http
from biomed_mcp._text import clean, truncate
from biomed_mcp.errors import InvalidInputError, NotFoundError, UpstreamError

SOURCE = "openFDA"
LABEL_ENDPOINT = "https://api.fda.gov/drug/label.json"
DAILYMED_URL = "https://dailymed.nlm.nih.gov/dailymed/lookup.cfm?setid={set_id}"
TIMEOUT_SECONDS = 15.0
CANDIDATES = 10
MAX_OTHER_PRODUCTS = 5
DISCLAIMER = (
    "openFDA label data can be outdated or incomplete and must not be used for clinical "
    "decisions. Verify against the current official label (see url)."
)

_DRUG_NAME = re.compile(r"^\w[\w .,'()/+&-]*$")
# Some SPL documents carry placeholder text before the section body.
_PLACEHOLDER = re.compile(r"^(?:N/A\s+)+")
# Leading headings such as "1 INDICATIONS AND USAGE" or "5 WARNINGS AND PRECAUTIONS".
_HEADINGS = {
    key: re.compile(rf"^(?:\d+(?:\.\d+)*\s+)?{pattern}\s*:?\s*")
    for key, pattern in {
        "indications_and_usage": r"INDICATIONS\s*(?:AND|&)\s*USAGE",
        "dosage_and_administration": r"DOSAGE\s*(?:AND|&)\s*ADMINISTRATION",
        "contraindications": r"CONTRAINDICATIONS",
        "warnings_and_cautions": r"WARNINGS\s*(?:AND|&)\s*PRECAUTIONS",
        "warnings": r"WARNINGS",
    }.items()
}


class LabelSections(BaseModel):
    boxed_warning: str | None
    indications_and_usage: str | None
    dosage_and_administration: str | None
    contraindications: str | None
    warnings: str | None = Field(
        description="'Warnings and Precautions' (current label format) or 'Warnings' (older)."
    )


class DrugLabel(BaseModel):
    """Result of :func:`get_drug_label`."""

    source: str = SOURCE
    query: str
    brand_names: list[str]
    generic_names: list[str]
    manufacturer: str | None
    product_type: str | None
    routes: list[str]
    pharmacologic_classes: list[str]
    effective_date: str | None = Field(description="Label version date (YYYY-MM-DD).")
    set_id: str | None = Field(description="SPL set ID; stable across label versions.")
    sections: LabelSections
    total_matches: int = Field(description="Labels matching the name (products and labelers).")
    other_products: list[str] = Field(description="A few other matching labels, for context.")
    url: str = Field(description="DailyMed page for this label, to cite.")
    data_last_updated: str | None
    disclaimer: str = DISCLAIMER


@validate_call
async def get_drug_label(
    drug_name: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=2, max_length=100),
        Field(description="Brand or generic name, e.g. 'metformin', 'Keytruda', 'adalimumab'."),
    ],
    max_section_chars: Annotated[
        int,
        Field(ge=200, le=10000, description="Truncate each label section to this many characters."),
    ] = 1500,
) -> DrugLabel:
    """Get FDA prescribing-label sections for a drug from openFDA.

    Looks the name up across brand, generic and active-substance names and picks the best label
    (exact name match, single-ingredient products and the most recent version are preferred).
    Returns boxed warning, indications and usage, dosage and administration, contraindications
    and warnings, each truncated to `max_section_chars`, plus manufacturer, pharmacologic class
    and a DailyMed URL to cite. Labels are regulatory text, not treatment advice.
    """
    if not _DRUG_NAME.match(drug_name):
        raise InvalidInputError(
            SOURCE,
            "Drug names may contain letters, digits, spaces and . , ' ( ) / + & - only, "
            "e.g. 'metformin' or 'Keytruda'.",
        )

    fields = ("brand_name", "generic_name", "substance_name")
    params: dict[str, str | int] = {
        "search": " OR ".join(f'openfda.{field}:"{drug_name}"' for field in fields),
        "limit": CANDIDATES,
    }
    api_key = os.environ.get("OPENFDA_API_KEY", "").strip()
    if api_key:
        params["api_key"] = api_key

    not_found = (
        f"No FDA drug label matches '{drug_name}'. Check the spelling or try the generic name "
        "(openFDA covers US-marketed products only)."
    )
    async with _http.new_client(TIMEOUT_SECONDS) as client:
        response = await _http.get(
            client, LABEL_ENDPOINT, source=SOURCE, params=params, not_found=not_found
        )
    data = _http.json_body(response, SOURCE)
    if not isinstance(data, dict):
        raise UpstreamError(SOURCE, "Unexpected label response format.")
    labels = [r for r in data.get("results") or [] if isinstance(r, dict)]
    if not labels:
        raise NotFoundError(SOURCE, not_found)

    best = max(labels, key=lambda label: _rank(label, drug_name.lower()))
    meta = data.get("meta") or {}
    return _to_model(
        best,
        query=drug_name,
        limit=max_section_chars,
        total=(meta.get("results") or {}).get("total", len(labels)),
        others=[label for label in labels if label is not best],
        last_updated=meta.get("last_updated"),
    )


# --- Ranking & parsing -------------------------------------------------------------------------


def _rank(label: dict[str, Any], name: str) -> tuple[bool, bool, bool, bool, str]:
    """Sort key: exact name > name prefix > single ingredient > has indications > newest."""
    openfda = label.get("openfda") or {}
    names = [n.lower() for n in openfda.get("brand_name", []) + openfda.get("generic_name", [])]
    return (
        name in names,
        any(n.startswith(name) for n in names),
        len(openfda.get("substance_name") or []) == 1,
        bool(label.get("indications_and_usage")),
        str(label.get("effective_time", "")),
    )


def _to_model(
    label: dict[str, Any],
    *,
    query: str,
    limit: int,
    total: int,
    others: list[dict[str, Any]],
    last_updated: str | None,
) -> DrugLabel:
    openfda = label.get("openfda") or {}
    set_id = label.get("set_id")
    manufacturers = openfda.get("manufacturer_name") or []
    product_types = openfda.get("product_type") or []
    return DrugLabel(
        query=query,
        brand_names=_unique(openfda.get("brand_name")),
        generic_names=_unique(openfda.get("generic_name")),
        manufacturer=manufacturers[0] if manufacturers else None,
        product_type=product_types[0] if product_types else None,
        routes=_unique(openfda.get("route")),
        pharmacologic_classes=_unique(openfda.get("pharm_class_epc")),
        effective_date=_iso_date(label.get("effective_time")),
        set_id=set_id,
        sections=LabelSections(
            boxed_warning=_section(label, "boxed_warning", limit=limit),
            indications_and_usage=_section(label, "indications_and_usage", limit=limit),
            dosage_and_administration=_section(label, "dosage_and_administration", limit=limit),
            contraindications=_section(label, "contraindications", limit=limit),
            warnings=_section(label, "warnings_and_cautions", "warnings", limit=limit),
        ),
        total_matches=total,
        other_products=_describe_others(others),
        url=DAILYMED_URL.format(set_id=set_id) if set_id else "https://dailymed.nlm.nih.gov/",
        data_last_updated=last_updated,
    )


def _section(label: dict[str, Any], *keys: str, limit: int) -> str | None:
    """First non-empty section among ``keys``, heading removed and truncated."""
    for key in keys:
        values = label.get(key)
        if not values:
            continue
        text = clean(" ".join(v for v in values if isinstance(v, str)))
        if text:
            text = _PLACEHOLDER.sub("", text)
        if text and key in _HEADINGS:
            text = _HEADINGS[key].sub("", text, count=1) or text
        if text:
            return truncate(text, limit)
    return None


def _describe_others(labels: list[dict[str, Any]]) -> list[str]:
    seen: list[str] = []
    for label in labels:
        openfda = label.get("openfda") or {}
        brand = ", ".join(openfda.get("brand_name") or []) or "unnamed product"
        maker = ", ".join(openfda.get("manufacturer_name") or []) or "unknown labeler"
        description = f"{brand} ({maker})"
        if description not in seen:
            seen.append(description)
    return seen[:MAX_OTHER_PRODUCTS]


def _unique(values: list[str] | None) -> list[str]:
    return list(dict.fromkeys(values or []))


def _iso_date(value: Any) -> str | None:
    text = str(value or "")
    return f"{text[:4]}-{text[4:6]}-{text[6:8]}" if re.fullmatch(r"\d{8}", text) else None
