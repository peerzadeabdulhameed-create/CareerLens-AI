"""Zero-auth official company career feed adapters (Amazon, AWS, Oracle, AMD, Freshworks, Adobe, Swiggy)."""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import quote

import httpx

from careerlens.config import AppSettings
from careerlens.providers.base import (
    JobSearchQuery,
    NormalizedVacancy,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderSearchResponse,
    ProviderTimeoutError,
    compute_payload_hash,
    compute_vacancy_dedup_hash,
    extract_all_indian_cities_and_states,
    extract_experience_and_education,
    is_genuine_it_vacancy,
    is_india_or_remote_location,
    is_valid_http_url,
    normalize_employment_type,
    normalize_work_mode,
    strip_html_snippet,
)
from careerlens.providers.internship_intelligence import enrich_vacancy_internship_fields
from careerlens.providers.job_matcher import extract_vacancy_skill_requirements

AMAZON_SEARCH_URL = "https://www.amazon.jobs/en/search.json"
AMD_JOBS_URL = "https://careers.amd.com/api/jobs"
ORACLE_REQ_URL = (
    "https://eeho.fa.us2.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
)
ADOBE_WORKDAY_URL = (
    "https://adobe.wd5.myworkdayjobs.com/wday/cxs/adobe/external_experienced/jobs"
)
SMARTRECRUITERS_URL = "https://api.smartrecruiters.com/v1/companies/{company_id}/postings"

_FEED_COMPANY_SLUGS: tuple[str, ...] = (
    "amazon",
    "aws",
    "oracle",
    "amd",
    "freshworks",
    "swiggy",
    "adobe",
)

# Default operational subset during general auto searches to keep latency low
_DEFAULT_AUTO_SLUGS: tuple[str, ...] = (
    "amazon",
    "aws",
    "oracle",
    "amd",
    "freshworks",
)

_COMPANY_STOP_WORDS = {
    "amazon",
    "aws",
    "web",
    "services",
    "oracle",
    "amd",
    "freshworks",
    "adobe",
    "swiggy",
    "in",
    "at",
    "for",
    "and",
    "the",
    "india",
    "jobs",
    "job",
    "vacancies",
    "openings",
    "opportunities",
    "careers",
    "engineer",
    "developer",
}

_REQUEST_HEADERS = {
    "User-Agent": "CareerLens-India-IT-Career-Platform/1.0 (+https://careerlens.local)",
    "Accept": "application/json",
}

_CORE_TECH_SKILLS: tuple[str, ...] = (
    "Python",
    "Java",
    "C++",
    "C#",
    "Go",
    "Rust",
    "JavaScript",
    "TypeScript",
    "React",
    "Angular",
    "Node.js",
    "Next.js",
    "HTML",
    "CSS",
    "SQL",
    "PostgreSQL",
    "MySQL",
    "MongoDB",
    "Redis",
    "DynamoDB",
    "AWS",
    "Azure",
    "GCP",
    "Docker",
    "Kubernetes",
    "Terraform",
    "Linux",
    "Git",
    "CI/CD",
    "FastAPI",
    "Django",
    "Spring Boot",
    "Microservices",
    "REST API",
    "GraphQL",
    "Machine Learning",
    "Deep Learning",
    "PyTorch",
    "TensorFlow",
    "Spark",
    "Kafka",
    "Data Structures",
    "Algorithms",
    "Cybersecurity",
    "Networking",
    "Distributed Systems",
    "CUDA",
    "Verilog",
    "Compiler",
)


def _strip_company_query_terms(keywords: str) -> tuple[str, list[str]]:
    """Strip company names and generic filler words into clean matching tokens."""
    raw = " ".join(keywords.lower().split())
    if not raw:
        return "", []
    cleaned_words = [
        tok
        for tok in re.findall(r"[a-z0-9+#.]+", raw)
        if tok not in {"amazon", "aws", "oracle", "amd", "freshworks", "adobe", "swiggy", "india"}
    ]
    filter_tokens = [
        tok
        for tok in re.findall(r"[a-z0-9+#.]+", raw)
        if len(tok) >= 2 and tok not in _COMPANY_STOP_WORDS
    ]
    if not filter_tokens:
        filter_tokens = [
            tok
            for tok in re.findall(r"[a-z0-9+#.]+", raw)
            if len(tok) >= 2
            and tok
            not in {
                "amazon",
                "aws",
                "oracle",
                "amd",
                "freshworks",
                "adobe",
                "swiggy",
                "in",
                "at",
                "for",
                "and",
                "the",
                "india",
                "jobs",
                "job",
                "vacancies",
                "openings",
                "opportunities",
                "careers",
            }
        ]
    return " ".join(cleaned_words).strip(), filter_tokens


def _matches_city_and_keywords(
    *,
    title: str,
    description_full: str,
    location_raw: str,
    city_aliases: list[str],
    is_remote: bool,
    filter_city: str | None,
    remote_only: bool,
    kw_tokens: list[str],
) -> bool:
    if remote_only and not is_remote:
        return False
    if filter_city:
        alias_low = {c.casefold() for c in city_aliases}
        if filter_city not in alias_low and filter_city not in location_raw.casefold():
            if not (is_remote and filter_city == "remote"):
                return False
    if kw_tokens:
        hay = f"{title} {description_full}".lower()
        if not any(re.search(rf"\b{re.escape(tok)}\b", hay) for tok in kw_tokens):
            return False
    return True


def _build_vacancy(
    *,
    external_job_id: str,
    dedup_hash: str,
    title: str,
    company_name: str,
    company_domain: str,
    location_raw: str,
    full_description: str,
    preferred_text: str,
    posted_at: str | None,
    redirect_url: str,
    apply_url: str,
    category_tag: str | None,
    raw_item: dict[str, Any],
    force_remote: bool = False,
    explicit_employment_type: str | None = None,
    explicit_work_mode: str | None = None,
) -> NormalizedVacancy | None:
    if not title or not is_valid_http_url(redirect_url):
        return None
    if not is_genuine_it_vacancy(title, description=full_description, category_tag=category_tag):
        return None
    if not (force_remote or is_india_or_remote_location(location_raw)):
        return None

    city, state, aliases = extract_all_indian_cities_and_states(location_raw)
    if city is None and ("india" in location_raw.lower() or force_remote):
        city = "Remote (India)" if force_remote else "India (Pan-India)"

    work_mode = (
        explicit_work_mode
        if explicit_work_mode in {"remote", "hybrid", "onsite"}
        else normalize_work_mode(location_raw, title=title, description=full_description)
    )
    is_remote = force_remote or work_mode == "remote" or "remote" in location_raw.lower()
    emp_type = (
        explicit_employment_type
        if explicit_employment_type in {"internship", "full-time", "part-time", "contract"}
        else normalize_employment_type(title=title, description=full_description)
    )
    exp_tier, min_yrs, max_yrs, edu_req = extract_experience_and_education(
        title=title,
        description=full_description,
        employment_type=emp_type,
    )
    skill_doc = (
        f"{full_description}\nPreferred Qualifications:\n{preferred_text}"
        if preferred_text.strip()
        else full_description
    )
    req_skills, pref_skills = extract_vacancy_skill_requirements(
        title,
        skill_doc,
        _CORE_TECH_SKILLS,
    )

    clean_apply = apply_url if is_valid_http_url(apply_url) else redirect_url
    return enrich_vacancy_internship_fields(
        NormalizedVacancy(
            provider_name="company_feeds",
            external_job_id=external_job_id[:120],
            dedup_hash=dedup_hash,
            title=title[:180],
            company_name=company_name[:120],
            location_raw=(location_raw or "India")[:160],
            city=city,
            state=state,
            country="India",
            is_remote=is_remote,
            category_tag=category_tag,
            description_snippet=strip_html_snippet(full_description),
            salary_min=None,
            salary_max=None,
            salary_currency=None,
            salary_period=None,
            salary_is_predicted=None,
            salary_verified=False,
            contract_type=emp_type if emp_type != "unspecified" else None,
            posted_at=posted_at,
            redirect_url=redirect_url,
            apply_url=clean_apply,
            raw_payload_hash=compute_payload_hash(raw_item),
            work_mode=work_mode,
            employment_type=emp_type,
            experience_tier=exp_tier,
            experience_min_years=min_yrs,
            experience_max_years=max_yrs,
            education_req=edu_req,
            required_skills=req_skills,
            preferred_skills=pref_skills,
            city_aliases=tuple(aliases),
            company_domain=company_domain,
        ),
        source_name="Official Employer Career Feed",
    )


class OfficialCompanyFeedsProvider:
    """Queries direct official zero-auth JSON endpoints for major tech companies."""

    provider_name = "company_feeds"

    def __init__(
        self,
        settings: AppSettings,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport

    def is_configured(self) -> bool:
        """Direct official public endpoints require no API keys."""
        return True

    def _select_target_slugs(
        self,
        query: JobSearchQuery,
        company_slugs: tuple[str, ...] | None,
    ) -> tuple[str, ...]:
        if company_slugs:
            return tuple(s for s in company_slugs if s in _FEED_COMPANY_SLUGS)

        kw_low = f" {query.keywords.lower()} "
        explicit: list[str] = []
        if "aws" in kw_low or "amazon web services" in kw_low:
            explicit.append("aws")
        if "amazon" in kw_low and "amazon web services" not in kw_low:
            explicit.append("amazon")
        for slug in ("oracle", "amd", "freshworks", "swiggy", "adobe"):
            if re.search(rf"\b{re.escape(slug)}\b", kw_low):
                explicit.append(slug)
        if explicit:
            return tuple(dict.fromkeys(explicit))
        return _DEFAULT_AUTO_SLUGS

    def _fetch_amazon_family(
        self,
        client: httpx.Client,
        *,
        slug: str,
        cleaned_kw: str,
        kw_tokens: list[str],
        filter_city: str | None,
        remote_only: bool,
    ) -> tuple[list[NormalizedVacancy], int, Exception | None]:
        params: list[tuple[str, str]] = [
            ("offset", "0"),
            ("result_limit", "25"),
            ("sort", "recent"),
            ("normalized_country_code[]", "IND"),
        ]
        if slug == "aws":
            params.append(("business_category[]", "amazon-web-services"))
        if cleaned_kw:
            params.append(("base_query", cleaned_kw))

        resp = client.get(AMAZON_SEARCH_URL, params=params)
        if resp.status_code == 429:
            return [], 429, ProviderRateLimitError("Amazon Jobs endpoint rate-limited.")
        if resp.status_code >= 400:
            return [], resp.status_code, ProviderResponseError(f"Amazon Jobs HTTP {resp.status_code}.")

        payload = resp.json()
        raw_jobs = payload.get("jobs") or []
        if not isinstance(raw_jobs, list):
            return [], resp.status_code, None

        out: list[NormalizedVacancy] = []
        for item in raw_jobs:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            job_path = str(item.get("job_path") or "").strip()
            if not title or not job_path:
                continue
            raw_id = str(item.get("id_icims") or item.get("id") or "")
            if not raw_id:
                continue

            biz_cat = str(item.get("business_category") or "").lower()
            comp_raw = str(item.get("company_name") or "").lower()
            is_aws = (
                "aws" in biz_cat
                or "amazon-web-services" in biz_cat
                or "amazon web services" in comp_raw
                or bool(re.search(r"\baws\b", f"{comp_raw} {title.lower()}"))
            )
            if slug == "aws" and not is_aws:
                continue
            company_label = "Amazon Web Services (AWS)" if is_aws else "Amazon"

            loc_raw = str(
                item.get("normalized_location") or item.get("location") or "India"
            ).strip()
            desc = str(item.get("description") or "")
            basic_q = str(item.get("basic_qualifications") or "")
            pref_q = str(item.get("preferred_qualifications") or "")
            full_desc = f"{desc}\n{basic_q}".strip()

            is_intern = bool(item.get("is_intern")) or bool(item.get("university_job"))
            emp_override = "internship" if item.get("is_intern") else None

            city_n, _, aliases = extract_all_indian_cities_and_states(loc_raw)
            if not _matches_city_and_keywords(
                title=title,
                description_full=f"{full_desc} {pref_q} {item.get('job_category', '')}",
                location_raw=loc_raw,
                city_aliases=aliases,
                is_remote=("remote" in loc_raw.lower()),
                filter_city=filter_city,
                remote_only=remote_only,
                kw_tokens=kw_tokens,
            ):
                continue

            redirect_url = (
                f"https://www.amazon.jobs{job_path}"
                if job_path.startswith("/")
                else job_path
            )
            apply_url = str(item.get("url_next_step") or redirect_url)
            # Shared canonical external_job_id + dedup_hash across Amazon & AWS prevents double counting
            dedup_hash = compute_vacancy_dedup_hash(title, "amazon-jobs", city_n or loc_raw or "India")
            vac = _build_vacancy(
                external_job_id=f"amazon_{raw_id}",
                dedup_hash=dedup_hash,
                title=title,
                company_name=company_label,
                company_domain="amazon.jobs",
                location_raw=loc_raw,
                full_description=full_desc or str(item.get("description_short") or ""),
                preferred_text=pref_q,
                posted_at=str(item.get("posted_date") or "")[:32] or None,
                redirect_url=redirect_url,
                apply_url=apply_url,
                category_tag=str(item.get("job_category") or ("Cloud & Infrastructure" if is_aws else "Software Engineering")),
                raw_item=item,
                explicit_employment_type=emp_override or ("internship" if is_intern and "intern" in title.lower() else None),
            )
            if vac is not None:
                out.append(vac)
        return out, resp.status_code, None

    def _fetch_amd(
        self,
        client: httpx.Client,
        *,
        cleaned_kw: str,
        kw_tokens: list[str],
        filter_city: str | None,
        remote_only: bool,
    ) -> tuple[list[NormalizedVacancy], int, Exception | None]:
        params: dict[str, Any] = {"location": "India", "limit": 25, "page": 1}
        if cleaned_kw:
            params["keywords"] = cleaned_kw
        resp = client.get(AMD_JOBS_URL, params=params)
        if resp.status_code == 429:
            return [], 429, ProviderRateLimitError("AMD Careers rate-limited.")
        if resp.status_code >= 400:
            return [], resp.status_code, ProviderResponseError(f"AMD Careers HTTP {resp.status_code}.")

        raw_jobs = resp.json().get("jobs") or []
        out: list[NormalizedVacancy] = []
        for entry in raw_jobs:
            item = entry.get("data", entry) if isinstance(entry, dict) else {}
            if not isinstance(item, dict):
                continue
            slug = str(item.get("slug") or item.get("req_id") or "").strip()
            title = str(item.get("title") or "").strip()
            if not slug or not title:
                continue

            city_raw = str(item.get("city") or "").strip()
            state_raw = str(item.get("state") or "").strip()
            loc_name = str(item.get("location_name") or "").strip()
            country_raw = str(item.get("country") or "India").strip()
            loc_raw = ", ".join(p for p in (city_raw or loc_name, state_raw, country_raw) if p)

            full_desc = f"{item.get('description') or ''} {item.get('qualifications') or ''}".strip()
            _, _, aliases = extract_all_indian_cities_and_states(loc_raw)
            if not _matches_city_and_keywords(
                title=title,
                description_full=full_desc,
                location_raw=loc_raw,
                city_aliases=aliases,
                is_remote=("remote" in loc_raw.lower() or "home office" in loc_raw.lower()),
                filter_city=filter_city,
                remote_only=remote_only,
                kw_tokens=kw_tokens,
            ):
                continue

            canon_url = str(item.get("canonical_url") or "").strip()
            portal_url = canon_url if is_valid_http_url(canon_url) else f"https://careers.amd.com/careers-home/jobs/{slug}"
            apply_url = str(item.get("apply_url") or portal_url)
            city_n, _, _ = extract_all_indian_cities_and_states(loc_raw)
            dedup_hash = compute_vacancy_dedup_hash(title, "AMD", city_n or loc_raw or "India")

            raw_emp = str(item.get("employment_type") or "").lower()
            emp_override = "internship" if "intern" in raw_emp else ("full-time" if "full" in raw_emp else None)
            vac = _build_vacancy(
                external_job_id=f"amd_{slug}",
                dedup_hash=dedup_hash,
                title=title,
                company_name="AMD",
                company_domain="careers.amd.com",
                location_raw=loc_raw,
                full_description=full_desc,
                preferred_text="",
                posted_at=str(item.get("posted_date") or "")[:10] or None,
                redirect_url=portal_url,
                apply_url=apply_url,
                category_tag=str((item.get("categories") or [{}])[0].get("name") or "Software & Systems Engineering")
                if isinstance(item.get("categories"), list) and item.get("categories")
                else "Software & Systems Engineering",
                raw_item=item,
                explicit_employment_type=emp_override,
            )
            if vac is not None:
                out.append(vac)
        return out, resp.status_code, None

    def _fetch_oracle(
        self,
        client: httpx.Client,
        *,
        cleaned_kw: str,
        kw_tokens: list[str],
        filter_city: str | None,
        remote_only: bool,
    ) -> tuple[list[NormalizedVacancy], int, Exception | None]:
        search_kw = f"India {cleaned_kw}".strip() if cleaned_kw else "India"
        encoded_kw = quote(search_kw.replace(",", " ").replace(";", " "))
        # Oracle Cloud HCM requires literal ';' and ',' inside finder= parameter
        req_url = (
            f"{ORACLE_REQ_URL}?onlyData=true&expand=requisitionList.secondaryLocations"
            f"&finder=findReqs;siteNumber=CX_45001,limit=25,keyword={encoded_kw}"
        )
        resp = client.get(req_url)
        if resp.status_code == 429:
            return [], 429, ProviderRateLimitError("Oracle Recruiting endpoint rate-limited.")
        if resp.status_code >= 400:
            return [], resp.status_code, ProviderResponseError(f"Oracle Recruiting HTTP {resp.status_code}.")

        items = resp.json().get("items") or []
        reqs = (items[0].get("requisitionList") or []) if items and isinstance(items[0], dict) else []
        out: list[NormalizedVacancy] = []
        for req in reqs:
            if not isinstance(req, dict):
                continue
            req_id = str(req.get("Id") or "").strip()
            title = str(req.get("Title") or "").strip()
            if not req_id or not title:
                continue
            loc_raw = str(req.get("PrimaryLocation") or "").strip()
            if not loc_raw and req.get("PrimaryLocationCountry") == "IN":
                loc_raw = "India"
            short_d = str(req.get("ShortDescriptionStr") or "")
            resp_d = str(req.get("ExternalResponsibilitiesStr") or "")
            qual_d = str(req.get("ExternalQualificationsStr") or "")
            full_desc = f"{short_d}\n{resp_d}\n{qual_d}".strip()

            wp_code = str(req.get("WorkplaceTypeCode") or "").lower()
            is_rem = "remote" in wp_code or "remote" in loc_raw.lower()
            _, _, aliases = extract_all_indian_cities_and_states(loc_raw)
            if not _matches_city_and_keywords(
                title=title,
                description_full=full_desc,
                location_raw=loc_raw,
                city_aliases=aliases,
                is_remote=is_rem,
                filter_city=filter_city,
                remote_only=remote_only,
                kw_tokens=kw_tokens,
            ):
                continue

            portal_url = f"https://careers.oracle.com/jobs/#en/sites/jobsearch/job/{req_id}"
            city_n, _, _ = extract_all_indian_cities_and_states(loc_raw)
            dedup_hash = compute_vacancy_dedup_hash(title, "Oracle", city_n or loc_raw or "India")
            vac = _build_vacancy(
                external_job_id=f"oracle_{req_id}",
                dedup_hash=dedup_hash,
                title=title,
                company_name="Oracle",
                company_domain="careers.oracle.com",
                location_raw=loc_raw,
                full_description=full_desc,
                preferred_text=qual_d,
                posted_at=str(req.get("PostedDate") or "")[:10] or None,
                redirect_url=portal_url,
                apply_url=portal_url,
                category_tag=str(req.get("JobFamily") or req.get("JobFunction") or "Cloud & Software Engineering"),
                raw_item=req,
                force_remote=is_rem,
                explicit_work_mode="hybrid" if "hybrid" in wp_code else ("remote" if is_rem else None),
            )
            if vac is not None:
                out.append(vac)
        return out, resp.status_code, None

    def _fetch_smartrecruiters(
        self,
        client: httpx.Client,
        *,
        slug: str,
        sr_company_id: str,
        display_name: str,
        company_domain: str,
        cleaned_kw: str,
        kw_tokens: list[str],
        filter_city: str | None,
        remote_only: bool,
    ) -> tuple[list[NormalizedVacancy], int, Exception | None]:
        params: dict[str, Any] = {"country": "in", "limit": 30}
        if cleaned_kw:
            params["q"] = cleaned_kw
        resp = client.get(SMARTRECRUITERS_URL.format(company_id=sr_company_id), params=params)
        if resp.status_code == 429:
            return [], 429, ProviderRateLimitError(f"SmartRecruiters rate-limited for {display_name}.")
        if resp.status_code >= 400:
            return [], resp.status_code, ProviderResponseError(f"SmartRecruiters HTTP {resp.status_code} for {display_name}.")

        content = resp.json().get("content") or []
        out: list[NormalizedVacancy] = []
        for item in content:
            if not isinstance(item, dict):
                continue
            pid = str(item.get("id") or "").strip()
            title = str(item.get("name") or "").strip()
            if not pid or not title:
                continue
            loc_obj = item.get("location") or {}
            loc_raw = str(
                loc_obj.get("fullLocation")
                or ", ".join(p for p in (loc_obj.get("city"), loc_obj.get("country")) if p)
                or "India"
            ).strip()
            is_rem = bool(loc_obj.get("remote"))
            is_hyb = bool(loc_obj.get("hybrid"))

            exp_label = str(((item.get("experienceLevel") or {}).get("label")) or "")
            emp_label = str(((item.get("typeOfEmployment") or {}).get("label")) or "")
            dept_label = str(((item.get("department") or {}).get("label")) or "")
            desc_summary = " · ".join(p for p in (dept_label, emp_label, exp_label, loc_raw) if p)

            _, _, aliases = extract_all_indian_cities_and_states(loc_raw)
            if not _matches_city_and_keywords(
                title=title,
                description_full=desc_summary,
                location_raw=loc_raw,
                city_aliases=aliases,
                is_remote=is_rem,
                filter_city=filter_city,
                remote_only=remote_only,
                kw_tokens=kw_tokens,
            ):
                continue

            portal_url = f"https://jobs.smartrecruiters.com/{sr_company_id}/{pid}"
            city_n, _, _ = extract_all_indian_cities_and_states(loc_raw)
            dedup_hash = compute_vacancy_dedup_hash(title, display_name, city_n or loc_raw or "India")

            emp_low = emp_label.lower()
            emp_override = (
                "internship"
                if "intern" in emp_low or "intern" in exp_label.lower()
                else ("full-time" if "full" in emp_low or "permanent" in emp_low else None)
            )
            wm_override = "remote" if is_rem else ("hybrid" if is_hyb else None)
            vac = _build_vacancy(
                external_job_id=f"{slug}_{pid}",
                dedup_hash=dedup_hash,
                title=title,
                company_name=display_name,
                company_domain=company_domain,
                location_raw=loc_raw,
                full_description=desc_summary,
                preferred_text="",
                posted_at=str(item.get("releasedDate") or "")[:10] or None,
                redirect_url=portal_url,
                apply_url=portal_url,
                category_tag=dept_label or "Software & SaaS Engineering",
                raw_item=item,
                force_remote=is_rem,
                explicit_employment_type=emp_override,
                explicit_work_mode=wm_override,
            )
            if vac is not None:
                out.append(vac)
        return out, resp.status_code, None

    def _fetch_adobe_workday(
        self,
        client: httpx.Client,
        *,
        cleaned_kw: str,
        kw_tokens: list[str],
        filter_city: str | None,
        remote_only: bool,
    ) -> tuple[list[NormalizedVacancy], int, Exception | None]:
        body = {
            "appliedFacets": {},
            "limit": 20,
            "offset": 0,
            "searchText": f"India {cleaned_kw}".strip() if cleaned_kw else "India",
        }
        resp = client.post(ADOBE_WORKDAY_URL, json=body)
        if resp.status_code == 429:
            return [], 429, ProviderRateLimitError("Adobe Workday rate limit reached.")
        if resp.status_code >= 400:
            return [], resp.status_code, ProviderResponseError(f"Adobe Workday HTTP {resp.status_code}.")

        postings = resp.json().get("jobPostings") or []
        out: list[NormalizedVacancy] = []
        for post in postings:
            if not isinstance(post, dict):
                continue
            title = str(post.get("title") or "").strip()
            ext_path = str(post.get("externalPath") or "").strip()
            loc_raw = str(post.get("locationsText") or "").strip()
            if not title or not ext_path:
                continue
            if not is_india_or_remote_location(loc_raw):
                continue

            req_num = str((post.get("bulletFields") or [""])[0] or ext_path).strip()
            is_rem = "remote" in loc_raw.lower()
            _, _, aliases = extract_all_indian_cities_and_states(loc_raw)
            if not _matches_city_and_keywords(
                title=title,
                description_full=f"{title} {loc_raw}",
                location_raw=loc_raw,
                city_aliases=aliases,
                is_remote=is_rem,
                filter_city=filter_city,
                remote_only=remote_only,
                kw_tokens=kw_tokens,
            ):
                continue

            portal_url = f"https://adobe.wd5.myworkdayjobs.com/en-US/external_experienced{ext_path}"
            city_n, _, _ = extract_all_indian_cities_and_states(loc_raw)
            dedup_hash = compute_vacancy_dedup_hash(title, "Adobe", city_n or loc_raw or "India")
            vac = _build_vacancy(
                external_job_id=f"adobe_{req_num}"[:120],
                dedup_hash=dedup_hash,
                title=title,
                company_name="Adobe",
                company_domain="careers.adobe.com",
                location_raw=loc_raw,
                full_description=f"{title} · {loc_raw} · {post.get('postedOn') or ''}".strip(),
                preferred_text="",
                posted_at=str(post.get("postedOn") or "")[:32] or None,
                redirect_url=portal_url,
                apply_url=portal_url,
                category_tag="Software & Cloud Engineering",
                raw_item=post,
                force_remote=is_rem,
            )
            if vac is not None:
                out.append(vac)
        return out, resp.status_code, None

    def _run_sub_feed(
        self,
        slug: str,
        *,
        cleaned_kw: str,
        kw_tokens: list[str],
        filter_city: str | None,
        remote_only: bool,
        client: httpx.Client | None = None,
    ) -> tuple[list[NormalizedVacancy], int, Exception | None]:
        timeout = min(float(self._settings.http_timeout_seconds), 8.0)

        def _exec(c: httpx.Client) -> tuple[list[NormalizedVacancy], int, Exception | None]:
            try:
                if slug in {"amazon", "aws"}:
                    return self._fetch_amazon_family(
                        c,
                        slug=slug,
                        cleaned_kw=cleaned_kw,
                        kw_tokens=kw_tokens,
                        filter_city=filter_city,
                        remote_only=remote_only,
                    )
                if slug == "amd":
                    return self._fetch_amd(
                        c,
                        cleaned_kw=cleaned_kw,
                        kw_tokens=kw_tokens,
                        filter_city=filter_city,
                        remote_only=remote_only,
                    )
                if slug == "oracle":
                    return self._fetch_oracle(
                        c,
                        cleaned_kw=cleaned_kw,
                        kw_tokens=kw_tokens,
                        filter_city=filter_city,
                        remote_only=remote_only,
                    )
                if slug == "freshworks":
                    return self._fetch_smartrecruiters(
                        c,
                        slug="freshworks",
                        sr_company_id="Freshworks",
                        display_name="Freshworks",
                        company_domain="freshworks.com",
                        cleaned_kw=cleaned_kw,
                        kw_tokens=kw_tokens,
                        filter_city=filter_city,
                        remote_only=remote_only,
                    )
                if slug == "swiggy":
                    return self._fetch_smartrecruiters(
                        c,
                        slug="swiggy",
                        sr_company_id="Swiggy",
                        display_name="Swiggy",
                        company_domain="careers.swiggy.com",
                        cleaned_kw=cleaned_kw,
                        kw_tokens=kw_tokens,
                        filter_city=filter_city,
                        remote_only=remote_only,
                    )
                if slug == "adobe":
                    return self._fetch_adobe_workday(
                        c,
                        cleaned_kw=cleaned_kw,
                        kw_tokens=kw_tokens,
                        filter_city=filter_city,
                        remote_only=remote_only,
                    )
                return [], 200, None
            except httpx.TimeoutException as exc:
                return [], 504, ProviderTimeoutError(f"Company feed '{slug}' timed out: {exc}")
            except httpx.HTTPError as exc:
                return [], 502, ProviderResponseError(f"Company feed '{slug}' network error: {exc}")

        if client is not None:
            return _exec(client)
        with httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers=_REQUEST_HEADERS,
            transport=self._transport,
            trust_env=False,
        ) as local_client:
            return _exec(local_client)

    def search(
        self,
        query: JobSearchQuery,
        *,
        company_slugs: tuple[str, ...] | None = None,
    ) -> ProviderSearchResponse:
        """Query selected verified company career JSON endpoints for India IT roles."""
        targets = self._select_target_slugs(query, company_slugs)
        cleaned_kw, kw_tokens = _strip_company_query_terms(query.keywords)

        loc_filter = query.location.strip().lower()
        filter_city: str | None = None
        if loc_filter and loc_filter not in {"all", "all india", "india", "remote"}:
            c_norm, _, _ = extract_all_indian_cities_and_states(loc_filter)
            filter_city = (c_norm or loc_filter).casefold()

        started = time.perf_counter()
        collected: list[NormalizedVacancy] = []
        any_ok = False
        last_status = 200
        last_exc: Exception | None = None

        if self._transport is not None or len(targets) <= 1:
            timeout = min(float(self._settings.http_timeout_seconds), 8.0)
            with httpx.Client(
                timeout=timeout,
                follow_redirects=True,
                headers=_REQUEST_HEADERS,
                transport=self._transport,
                trust_env=False,
            ) as client:
                for slug in targets:
                    vacs, code, exc = self._run_sub_feed(
                        slug,
                        cleaned_kw=cleaned_kw,
                        kw_tokens=kw_tokens,
                        filter_city=filter_city,
                        remote_only=query.remote_only,
                        client=client,
                    )
                    last_status = code
                    if exc is None:
                        any_ok = True
                        collected.extend(vacs)
                    else:
                        last_exc = exc
        else:
            with ThreadPoolExecutor(max_workers=min(5, len(targets))) as pool:
                futs = {
                    pool.submit(
                        self._run_sub_feed,
                        slug,
                        cleaned_kw=cleaned_kw,
                        kw_tokens=kw_tokens,
                        filter_city=filter_city,
                        remote_only=query.remote_only,
                    ): slug
                    for slug in targets
                }
                for fut in as_completed(futs):
                    vacs, code, exc = fut.result()
                    last_status = code
                    if exc is None:
                        any_ok = True
                        collected.extend(vacs)
                    else:
                        last_exc = exc

        if not any_ok and last_exc is not None:
            raise last_exc

        # Deduplicate across Amazon & AWS or overlapping queries by dedup_hash / external_job_id
        deduped: dict[str, NormalizedVacancy] = {}
        seen_ext: set[str] = set()
        for vac in collected:
            if vac.external_job_id in seen_ext or vac.dedup_hash in deduped:
                continue
            seen_ext.add(vac.external_job_id)
            deduped[vac.dedup_hash] = vac

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return ProviderSearchResponse(
            provider_name="company_feeds",
            total_available=len(deduped),
            page=query.page,
            vacancies=tuple(deduped.values()),
            attribution_text="Direct Official Tech Company Career Feeds (Amazon, AWS, Oracle, AMD, Freshworks, Adobe)",
            attribution_url="https://www.amazon.jobs/en/locations/india",
            http_status=last_status if any_ok else 200,
            latency_ms=elapsed_ms,
        )
