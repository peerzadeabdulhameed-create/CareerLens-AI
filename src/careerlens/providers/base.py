"""Base job provider protocol, canonical vacancy schema, and India location/salary helpers."""

from __future__ import annotations

import hashlib
import html
import json
import re
from typing import Any, Literal, Protocol
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field

ProviderName = Literal["adzuna", "jooble", "remotive", "jobsforce"]

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")

_CITY_CANONICAL_AND_STATE: dict[str, tuple[str, str]] = {
    "bengaluru": ("Bengaluru", "Karnataka"),
    "bangalore": ("Bengaluru", "Karnataka"),
    "hyderabad": ("Hyderabad", "Telangana"),
    "pune": ("Pune", "Maharashtra"),
    "mumbai": ("Mumbai", "Maharashtra"),
    "navi mumbai": ("Mumbai", "Maharashtra"),
    "thane": ("Mumbai", "Maharashtra"),
    "chennai": ("Chennai", "Tamil Nadu"),
    "delhi": ("Delhi NCR", "Delhi"),
    "new delhi": ("Delhi NCR", "Delhi"),
    "delhi ncr": ("Delhi NCR", "Delhi"),
    "ncr": ("Delhi NCR", "Delhi"),
    "noida": ("Noida", "Uttar Pradesh"),
    "greater noida": ("Noida", "Uttar Pradesh"),
    "gurugram": ("Gurugram", "Haryana"),
    "gurgaon": ("Gurugram", "Haryana"),
    "kolkata": ("Kolkata", "West Bengal"),
    "ahmedabad": ("Ahmedabad", "Gujarat"),
    "kochi": ("Kochi", "Kerala"),
    "cochin": ("Kochi", "Kerala"),
    "thiruvananthapuram": ("Thiruvananthapuram", "Kerala"),
    "trivandrum": ("Thiruvananthapuram", "Kerala"),
    "chandigarh": ("Chandigarh", "Chandigarh"),
    "jaipur": ("Jaipur", "Rajasthan"),
    "indore": ("Indore", "Madhya Pradesh"),
    "coimbatore": ("Coimbatore", "Tamil Nadu"),
}


class ProviderError(Exception):
    """Base error raised by external job provider adapters."""


class ProviderNotConfiguredError(ProviderError):
    """Raised when required provider credentials are absent."""


class ProviderRateLimitError(ProviderError):
    """Raised when upstream API responds with HTTP 429 rate limit."""


class ProviderTimeoutError(ProviderError):
    """Raised when an upstream API request times out."""


class ProviderResponseError(ProviderError):
    """Raised on upstream HTTP error, malformed JSON, or auth failure."""


class JobSearchQuery(BaseModel):
    """Normalized job search parameters scoped to Indian IT roles."""

    model_config = ConfigDict(frozen=True)

    keywords: str = ""
    location: str = ""
    category: str | None = None
    page: int = Field(default=1, ge=1, le=50)
    results_per_page: int = Field(default=20, ge=1, le=50)
    remote_only: bool = False


class NormalizedVacancy(BaseModel):
    """Canonical external job vacancy matching SQLite job_vacancies schema."""

    model_config = ConfigDict(frozen=True)

    provider_name: ProviderName
    external_job_id: str
    dedup_hash: str
    title: str
    company_name: str
    location_raw: str
    city: str | None = None
    state: str | None = None
    country: str = "India"
    is_remote: bool = False
    category_tag: str | None = None
    description_snippet: str
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    salary_is_predicted: int | None = None
    salary_verified: bool = False
    contract_type: str | None = None
    posted_at: str | None = None
    redirect_url: str
    raw_payload_hash: str


class ProviderSearchResponse(BaseModel):
    """Structured response returned by any BaseJobProvider implementation."""

    model_config = ConfigDict(frozen=True)

    provider_name: ProviderName
    total_available: int | None = None
    page: int
    vacancies: tuple[NormalizedVacancy, ...]
    attribution_text: str
    attribution_url: str
    http_status: int
    latency_ms: int


class BaseJobProvider(Protocol):
    """Interface implemented by all verified job vacancy providers."""

    provider_name: ProviderName

    def is_configured(self) -> bool:
        """Return True if required provider credentials/settings are present."""
        ...

    def search(self, query: JobSearchQuery) -> ProviderSearchResponse:
        """Query the provider and return normalized Indian IT job vacancies."""
        ...


def strip_html_snippet(raw_text: str | None, *, max_len: int = 450) -> str:
    """Strip HTML tags and normalize whitespace for safe snippet display."""
    if not raw_text:
        return "No description snippet provided by upstream listing."
    unescaped = html.unescape(str(raw_text))
    no_tags = _HTML_TAG_RE.sub(" ", unescaped)
    cleaned = _WHITESPACE_RE.sub(" ", no_tags).strip()
    if not cleaned:
        return "No description snippet provided by upstream listing."
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 3].rstrip() + "..."


def is_valid_http_url(url: str | None) -> bool:
    """Validate that outbound apply/redirect links are http or https URLs."""
    if not url or not isinstance(url, str):
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def extract_indian_city_and_state(location_raw: str | None) -> tuple[str | None, str | None]:
    """Normalize major Indian IT city names and map to state names."""
    if not location_raw:
        return None, None
    lower = _WHITESPACE_RE.sub(" ", location_raw.lower()).strip()
    # Check longest aliases first (e.g. "new delhi" before "delhi", "navi mumbai" before "mumbai")
    for alias in sorted(_CITY_CANONICAL_AND_STATE.keys(), key=len, reverse=True):
        if re.search(rf"\b{re.escape(alias)}\b", lower):
            return _CITY_CANONICAL_AND_STATE[alias]
    return None, None


def compute_vacancy_dedup_hash(title: str, company_name: str, location_key: str) -> str:
    """Compute cross-provider deduplication hash from normalized title, company, and city."""
    norm = "|".join(
        [
            _WHITESPACE_RE.sub(" ", title.strip().casefold()),
            _WHITESPACE_RE.sub(" ", company_name.strip().casefold()),
            _WHITESPACE_RE.sub(" ", location_key.strip().casefold()),
        ]
    )
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def compute_payload_hash(raw_payload: dict[str, Any]) -> str:
    """Compute deterministic SHA-256 hash of upstream vacancy payload."""
    encoded = json.dumps(raw_payload, sort_keys=True, ensure_ascii=False, default=str).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()
