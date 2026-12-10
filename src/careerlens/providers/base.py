"""Base job provider protocol, canonical vacancy schema, and India location/salary helpers."""

from __future__ import annotations

import hashlib
import html
import json
import re
from typing import Any, Literal, Protocol
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field

ProviderName = Literal[
    "adzuna",
    "jooble",
    "remotive",
    "jobsforce",
    "greenhouse",
    "lever",
    "ashby",
    "unstop",
    "company_feeds",
]
WorkMode = Literal["remote", "hybrid", "onsite", "unspecified"]
EmploymentType = Literal["internship", "full-time", "part-time", "contract", "unspecified"]
VacancyExperienceTier = Literal["internship", "fresher", "junior", "mid", "senior", "unspecified"]
VacancyAvailabilityStatus = Literal["active", "expired", "unverified", "withdrawn"]
CompensationStatus = Literal[
    "confirmed_paid",
    "paid_undisclosed",
    "unpaid",
    "not_disclosed",
    "performance_based",
    "fee_required",
]
CompensationType = Literal["fixed", "range", "performance", "unpaid", "unknown"]
SafetyStatus = Literal[
    "verified_official",
    "no_fee_unverified_portal",
    "pending_admin_review",
    "blocked_fee_required",
]
FeeStatus = Literal["confirmed_no_fee", "unknown", "fee_required"]

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")

_CITY_CANONICAL_AND_STATE: dict[str, tuple[str, str]] = {
    "bengaluru": ("Bengaluru", "Karnataka"),
    "bangalore": ("Bengaluru", "Karnataka"),
    "blr": ("Bengaluru", "Karnataka"),
    "hyderabad": ("Hyderabad", "Telangana"),
    "secunderabad": ("Hyderabad", "Telangana"),
    "hyd": ("Hyderabad", "Telangana"),
    "pune": ("Pune", "Maharashtra"),
    "pimpri": ("Pune", "Maharashtra"),
    "chinchwad": ("Pune", "Maharashtra"),
    "mumbai": ("Mumbai", "Maharashtra"),
    "navi mumbai": ("Mumbai", "Maharashtra"),
    "thane": ("Mumbai", "Maharashtra"),
    "bombay": ("Mumbai", "Maharashtra"),
    "chennai": ("Chennai", "Tamil Nadu"),
    "madras": ("Chennai", "Tamil Nadu"),
    "delhi": ("Delhi NCR", "Delhi"),
    "new delhi": ("Delhi NCR", "Delhi"),
    "delhi ncr": ("Delhi NCR", "Delhi"),
    "ncr": ("Delhi NCR", "Delhi"),
    "noida": ("Noida", "Uttar Pradesh"),
    "greater noida": ("Noida", "Uttar Pradesh"),
    "gurugram": ("Gurugram", "Haryana"),
    "gurgaon": ("Gurugram", "Haryana"),
    "kolkata": ("Kolkata", "West Bengal"),
    "calcutta": ("Kolkata", "West Bengal"),
    "ahmedabad": ("Ahmedabad", "Gujarat"),
    "gandhinagar": ("Ahmedabad", "Gujarat"),
    "gift city": ("Ahmedabad", "Gujarat"),
    "kochi": ("Kochi", "Kerala"),
    "cochin": ("Kochi", "Kerala"),
    "ernakulam": ("Kochi", "Kerala"),
    "thiruvananthapuram": ("Thiruvananthapuram", "Kerala"),
    "trivandrum": ("Thiruvananthapuram", "Kerala"),
    "coimbatore": ("Coimbatore", "Tamil Nadu"),
    "mysuru": ("Mysuru", "Karnataka"),
    "mysore": ("Mysuru", "Karnataka"),
    "mangaluru": ("Mangaluru", "Karnataka"),
    "mangalore": ("Mangaluru", "Karnataka"),
    "bhubaneswar": ("Bhubaneswar", "Odisha"),
    "visakhapatnam": ("Visakhapatnam", "Andhra Pradesh"),
    "vizag": ("Visakhapatnam", "Andhra Pradesh"),
    "jaipur": ("Jaipur", "Rajasthan"),
    "indore": ("Indore", "Madhya Pradesh"),
    "chandigarh": ("Chandigarh", "Chandigarh"),
    "mohali": ("Chandigarh", "Punjab"),
    "panchkula": ("Chandigarh", "Haryana"),
    "nagpur": ("Nagpur", "Maharashtra"),
    "vadodara": ("Vadodara", "Gujarat"),
    "baroda": ("Vadodara", "Gujarat"),
    "surat": ("Surat", "Gujarat"),
    "lucknow": ("Lucknow", "Uttar Pradesh"),
    "bhopal": ("Bhopal", "Madhya Pradesh"),
    "patna": ("Patna", "Bihar"),
    "guwahati": ("Guwahati", "Assam"),
    "ranchi": ("Ranchi", "Jharkhand"),
    "raipur": ("Raipur", "Chhattisgarh"),
    "dehradun": ("Dehradun", "Uttarakhand"),
    "nashik": ("Nashik", "Maharashtra"),
    "madurai": ("Madurai", "Tamil Nadu"),
    "vijayawada": ("Vijayawada", "Andhra Pradesh"),
    "tiruchirappalli": ("Tiruchirappalli", "Tamil Nadu"),
    "trichy": ("Tiruchirappalli", "Tamil Nadu"),
}

_INDIA_COUNTRY_MARKERS: tuple[str, ...] = (
    "india",
    "ind",
    "karnataka",
    "telangana",
    "maharashtra",
    "tamil nadu",
    "uttar pradesh",
    "haryana",
    "west bengal",
    "gujarat",
    "kerala",
    "odisha",
    "andhra pradesh",
    "rajasthan",
    "madhya pradesh",
    "punjab",
)

_IT_POSITIVE_KEYWORDS: tuple[str, ...] = (
    "software",
    "developer",
    "engineer",
    "engineering",
    "architect",
    "frontend",
    "front-end",
    "backend",
    "back-end",
    "full stack",
    "fullstack",
    "python",
    "java",
    "javascript",
    "typescript",
    "react",
    "angular",
    "node",
    "golang",
    "rust",
    "kotlin",
    "swift",
    "flutter",
    "devops",
    "sre",
    "site reliability",
    "cloud",
    "aws",
    "azure",
    "gcp",
    "kubernetes",
    "docker",
    "terraform",
    "platform",
    "data analyst",
    "data scientist",
    "data engineer",
    "analytics engineer",
    "machine learning",
    "artificial intelligence",
    "deep learning",
    "nlp",
    "llm",
    "genai",
    "mlops",
    "cyber",
    "security",
    "secops",
    "appsec",
    "soc analyst",
    "infosec",
    "network",
    "database",
    "dba",
    "sql",
    "qa ",
    "sdet",
    "quality assurance",
    "automation test",
    "test engineer",
    "ui/ux",
    "ux designer",
    "ui designer",
    "product designer",
    "web developer",
    "mobile developer",
    "android",
    "ios",
    "it support",
    "systems administrator",
    "sysadmin",
    "sap",
    "servicenow",
    "salesforce",
    "embedded",
    "firmware",
    "robotics",
    "solutions engineer",
    "technical support engineer",
    "data warehousing",
    "business intelligence",
    "power bi",
    "tableau",
)

_NON_IT_TITLE_EXCLUSIONS: tuple[str, ...] = (
    "account executive",
    "sales executive",
    "sales development",
    "business development",
    "area collection",
    "area collections",
    "lending collections",
    "collection manager",
    "collections manager",
    "transportation representative",
    "delivery station",
    "fulfillment associate",
    "order fulfillment",
    "ehs specialist",
    "candidate experience",
    "recruiter",
    "talent acquisition",
    "payroll",
    "internal audit",
    "ap & expenses",
    "accounts payable",
    "accounting",
    "chartered accountant",
    "legal",
    "counsel",
    "finance",
    "tax",
    "procurement",
    "supply chain",
    "logistics",
    "warehouse",
    "category manager",
    "merchandising",
    "marketing specialist",
    "brand marketing",
    "growth marketing",
    "field marketing",
    "emergency response manager",
    "customer support specialist",
    "data entry",
    "hr partner",
    "people partner",
    "office coordinator",
)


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
    # Rich additive metadata for Phase 15 Live India IT Job Intelligence
    apply_url: str = ""
    work_mode: WorkMode = "unspecified"
    employment_type: EmploymentType = "unspecified"
    experience_tier: VacancyExperienceTier = "unspecified"
    experience_min_years: float | None = None
    experience_max_years: float | None = None
    education_req: str | None = None
    required_skills: tuple[str, ...] = ()
    preferred_skills: tuple[str, ...] = ()
    valid_through: str | None = None
    last_verified_at: str | None = None
    availability_status: VacancyAvailabilityStatus = "active"
    city_aliases: tuple[str, ...] = ()
    company_domain: str | None = None
    # Research-grade Paid Internship Stipend, Eligibility & Safety metadata
    compensation_status: CompensationStatus = "not_disclosed"
    compensation_type: CompensationType = "unknown"
    compensation_raw_text: str = ""
    compensation_source: str = ""
    stipend_monthly_inr: float | None = None
    eligible_degrees: tuple[str, ...] = ()
    eligible_branches: tuple[str, ...] = ()
    eligible_grad_years: tuple[int, ...] = ()
    current_academic_year: str | None = None
    min_cgpa: float | None = None
    university_nomination_required: bool | None = None
    duration_text: str | None = None
    start_date_text: str | None = None
    application_deadline: str | None = None
    safety_status: SafetyStatus = "no_fee_unverified_portal"
    safety_flags: tuple[str, ...] = ()
    fee_status: FeeStatus = "unknown"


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
    city, state, _ = extract_all_indian_cities_and_states(location_raw)
    return city, state


def extract_all_indian_cities_and_states(
    location_raw: str | None,
) -> tuple[str | None, str | None, tuple[str, ...]]:
    """Return primary (city, state) in appearance order and all recognized Indian cities."""
    if not location_raw:
        return None, None, ()
    lower = _WHITESPACE_RE.sub(" ", location_raw.lower()).strip()
    hits: list[tuple[int, str, str]] = []
    occupied_spans: list[tuple[int, int]] = []
    # Check longest aliases first so "navi mumbai" claims its span before "mumbai",
    # then sort final hits by appearance position so the primary city stays first.
    for alias in sorted(_CITY_CANONICAL_AND_STATE.keys(), key=len, reverse=True):
        for match in re.finditer(rf"\b{re.escape(alias)}\b", lower):
            s, e = match.start(), match.end()
            if any(not (e <= os or s >= oe) for os, oe in occupied_spans):
                continue
            occupied_spans.append((s, e))
            canon_city, canon_state = _CITY_CANONICAL_AND_STATE[alias]
            hits.append((s, canon_city, canon_state))

    hits.sort(key=lambda item: item[0])
    matched_cities: list[str] = []
    primary_state: str | None = None
    for _, canon_city, canon_state in hits:
        if canon_city not in matched_cities:
            matched_cities.append(canon_city)
        if primary_state is None:
            primary_state = canon_state
    return (
        matched_cities[0] if matched_cities else None,
        primary_state,
        tuple(matched_cities),
    )


def is_india_or_remote_location(location_raw: str | None) -> bool:
    """Return True when a location explicitly maps to India, an Indian hub, or India-eligible remote."""
    if not location_raw:
        return False
    lower = _WHITESPACE_RE.sub(" ", location_raw.lower()).strip()
    city, _, _ = extract_all_indian_cities_and_states(lower)
    if city is not None:
        return True
    if any(re.search(rf"\b{re.escape(m)}\b", lower) for m in _INDIA_COUNTRY_MARKERS):
        return True
    if "remote" in lower and any(
        m in lower for m in ("india", "worldwide", "anywhere", "global", "apac", "asia")
    ):
        return True
    return False


def is_genuine_it_vacancy(
    title: str,
    *,
    category_tag: str | None = None,
    department: str | None = None,
    description: str = "",
) -> bool:
    """Return True only when listing title/department/summary indicates genuine IT/Tech work."""
    title_low = " ".join(title.lower().split())
    dept_low = " ".join((department or "").lower().split())
    cat_low = " ".join((category_tag or "").lower().split())
    hay_head = f"{title_low} {dept_low}"

    # Always reject explicitly non-IT business/sales/admin roles unless paired with hard tech keywords
    has_exclusion = any(exc in hay_head for exc in _NON_IT_TITLE_EXCLUSIONS)
    has_strong_tech_role = any(
        w in hay_head
        for w in ("software", "developer", "engineer", "architect", "analyst", "scientist", "devops", "sre", "programmer", "intern")
    )
    has_title_it = any(kw in hay_head for kw in _IT_POSITIVE_KEYWORDS)
    if has_exclusion and not has_strong_tech_role:
        return False
    if has_title_it:
        return True
    if any(
        k in f"{dept_low} {cat_low}"
        for k in ("engineering", "technology", "software", "data", "security", "devops", "cloud", "product design", "qa", "quality")
    ):
        return True
    desc_low = " ".join(description[:600].lower().split())
    it_hits = sum(1 for kw in _IT_POSITIVE_KEYWORDS if kw in desc_low)
    return it_hits >= 2


def normalize_work_mode(
    location_raw: str,
    *,
    explicit_mode: str | None = None,
    title: str = "",
    description: str = "",
) -> WorkMode:
    """Classify remote, hybrid, or onsite work mode cleanly without fabricating unknown status."""
    exp_low = (explicit_mode or "").strip().lower()
    if exp_low in {"remote", "hybrid", "onsite"}:
        return exp_low  # type: ignore[return-value]
    if "on-site" in exp_low or "in-office" in exp_low:
        return "onsite"
    combined = f"{location_raw} {title} {description[:500]}".lower()
    if re.search(r"\bremote\b|\bwork from home\b|\bwfh\b", combined):
        if "hybrid" in combined:
            return "hybrid"
        return "remote"
    if re.search(r"\bhybrid\b", combined):
        return "hybrid"
    if re.search(r"\bon-?site\b|\bin[- ]office\b", combined):
        return "onsite"
    city, _, _ = extract_all_indian_cities_and_states(location_raw)
    if city is not None:
        return "onsite"
    return "unspecified"


_INTERN_WORD_RE = re.compile(
    r"\b(intern|interns|internship|internships|apprentice|apprenticeship|trainee|co[- ]?op)\b",
    re.IGNORECASE,
)
_FALSE_SENIOR_INTERN_RE = re.compile(
    r"\b(internal audit|internal controls|internal systems|international|vice president|director|staff|principal)\b",
    re.IGNORECASE,
)


def normalize_employment_type(
    *,
    contract_raw: str | None = None,
    title: str = "",
    description: str = "",
) -> EmploymentType:
    """Normalize internship, full-time, part-time, or contract employment type safely."""
    combined = f"{contract_raw or ''} {title}".lower()
    if _INTERN_WORD_RE.search(combined) and not (
        _FALSE_SENIOR_INTERN_RE.search(title)
        and not re.search(r"\b(summer intern|winter intern|software.*intern|student intern)\b", title, re.I)
    ):
        return "internship"
    if any(t in combined for t in ("part-time", "part time")):
        return "part-time"
    if any(t in combined for t in ("contract", "contractor", "freelance", "fixed-term")):
        return "contract"
    if any(t in combined for t in ("full-time", "full time", "permanent", "regular")):
        return "full-time"
    desc_head = description[:350].lower()
    if _INTERN_WORD_RE.search(desc_head) and not _FALSE_SENIOR_INTERN_RE.search(title):
        return "internship"
    if "full-time" in desc_head or "full time" in desc_head:
        return "full-time"
    return "unspecified"


_EXP_RANGE_RE = re.compile(
    r"\b(\d+(?:\.\d+)?)\s*(?:-|to|–|—)\s*(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)
_EXP_MIN_RE = re.compile(
    r"\b(?:minimum\s+|at\s+least\s+)?(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)
_EDU_RE = re.compile(
    r"\b(b\.?\s?tech|b\.?\s?e\.?|bca|mca|m\.?\s?tech|m\.?\s?sc|b\.?\s?sc|bachelor'?s|master'?s|ph\.?d|computer science degree)\b",
    re.IGNORECASE,
)


def extract_experience_and_education(
    title: str,
    description: str = "",
    *,
    explicit_exp: dict[str, Any] | None = None,
    employment_type: EmploymentType = "unspecified",
) -> tuple[VacancyExperienceTier, float | None, float | None, str | None]:
    """Extract conservative experience tier, numeric years if explicitly stated, and education."""
    min_yrs: float | None = None
    max_yrs: float | None = None

    if isinstance(explicit_exp, dict):
        if explicit_exp.get("min_years") is not None:
            min_yrs = float(explicit_exp["min_years"])
        if explicit_exp.get("max_years") is not None:
            max_yrs = float(explicit_exp["max_years"])

    if min_yrs is None:
        m_range = _EXP_RANGE_RE.search(f"{title} {description}")
        if m_range:
            min_yrs = float(m_range.group(1))
            max_yrs = float(m_range.group(2))
        else:
            m_min = _EXP_MIN_RE.search(f"{title} {description}")
            if m_min:
                min_yrs = float(m_min.group(1))

    hay = f"{title} {description[:600]}".lower()
    title_low = title.lower()
    edu_match = _EDU_RE.search(description)
    education_req = edu_match.group(0).strip() if edu_match else None

    tier: VacancyExperienceTier = "unspecified"
    if employment_type == "internship" or (
        _INTERN_WORD_RE.search(title_low)
        and not _FALSE_SENIOR_INTERN_RE.search(title_low)
    ):
        tier = "internship"
    elif isinstance(explicit_exp, dict) and explicit_exp.get("fresher_friendly") and (min_yrs or 0) <= 1:
        tier = "fresher"
    elif any(t in title_low for t in ("fresher", "entry level", "entry-level", "graduate", "new grad")):
        tier = "fresher"
    elif any(t in title_low for t in ("senior", "sr.", "staff", "principal", "lead", "architect", "manager", "director")):
        tier = "senior"
    elif min_yrs is not None:
        if min_yrs >= 5:
            tier = "senior"
        elif min_yrs >= 2:
            tier = "mid"
        elif min_yrs >= 1:
            tier = "junior"
        else:
            tier = "fresher"
    elif any(t in title_low for t in ("junior", "jr.", "associate")):
        tier = "junior"
    elif "fresher" in hay or "0-1 year" in hay or "0-2 year" in hay:
        tier = "fresher"

    return tier, min_yrs, max_yrs, education_req


def compute_vacancy_dedup_hash(
    title: str | None, company_name: str | None, location_key: str | None
) -> str:
    """Compute cross-provider deduplication hash from normalized title, company, and city."""
    norm = "|".join(
        [
            _WHITESPACE_RE.sub(" ", (title or "").strip().casefold()),
            _WHITESPACE_RE.sub(" ", (company_name or "").strip().casefold()),
            _WHITESPACE_RE.sub(" ", (location_key or "").strip().casefold()),
        ]
    )
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def compute_payload_hash(raw_payload: dict[str, Any]) -> str:
    """Compute deterministic SHA-256 hash of upstream vacancy payload."""
    encoded = json.dumps(raw_payload, sort_keys=True, ensure_ascii=False, default=str).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()
