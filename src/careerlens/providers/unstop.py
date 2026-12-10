"""Unstop Public API internship adapter (respecting robots.txt Allow: /api/public/*)."""

from __future__ import annotations

import re
import time
from typing import Any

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
    is_valid_http_url,
    normalize_work_mode,
    strip_html_snippet,
)
from careerlens.providers.companies import register_verified_employer_logo
from careerlens.providers.internship_intelligence import enrich_vacancy_internship_fields

UNSTOP_PUBLIC_SEARCH_URL = "https://unstop.com/api/public/opportunity/search-result"

_REQUEST_HEADERS = {
    "User-Agent": "CareerLens-India-IT-Internships/1.0 (+https://careerlens.local)",
    "Accept": "application/json",
}

_NON_IT_INTERNSHIP_EXCLUSIONS: tuple[str, ...] = (
    "campus ambassador",
    "telecaller",
    "telesales",
    "field sales",
    "human resources intern",
    "hr intern",
    "talent acquisition",
    "chartered accountant",
    "digital marketing intern",
    "social media intern",
    "content writer intern",
    "business development intern",
    "graphic design intern",
    "sales executive",
    "video editor",
)


def _extract_unstop_skills(item: dict[str, Any]) -> tuple[str, ...]:
    raw_skills = item.get("required_skills") or []
    names: list[str] = []
    seen: set[str] = set()
    for sk in raw_skills:
        if not isinstance(sk, dict):
            continue
        lbl = " ".join(str(sk.get("skill_name") or sk.get("skill") or "").split()).strip()
        if lbl and lbl.casefold() not in seen:
            seen.add(lbl.casefold())
            names.append(lbl)
    return tuple(names[:20])


class UnstopInternshipsProvider:
    """Queries Unstop's robots.txt-permitted /api/public/* internships feed."""

    provider_name = "unstop"

    def __init__(
        self,
        settings: AppSettings,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport

    def is_configured(self) -> bool:
        """Unstop public search endpoint requires zero authentication."""
        return True

    def search(self, query: JobSearchQuery) -> ProviderSearchResponse:
        """Fetch live open Indian IT internships with real stipends and batch eligibility."""
        raw_kw = " ".join(query.keywords.split()).strip()
        stripped_kw = " ".join(
            re.sub(r"\b(?:intern|internship|internships|paid|jobs?)\b", "", raw_kw, flags=re.I).split()
        )
        kw_clean = stripped_kw.lower()
        # Broaden generic keywords ("intern" / "internship") to "software" for relevant IT results
        if not kw_clean or kw_clean in {"it", "cs", "computer science"}:
            search_term = "software"
        else:
            search_term = stripped_kw

        per_page = max(10, min(int(query.results_per_page), 40))
        params: dict[str, Any] = {
            "opportunity": "internships",
            "per_page": per_page,
            "page": query.page,
            "oppstatus": "open",
            "searchTerm": search_term,
        }

        loc_filter = query.location.strip().lower()
        filter_city: str | None = None
        if loc_filter and loc_filter not in {"all", "all india", "india", "remote"}:
            c_norm, _, _ = extract_all_indian_cities_and_states(loc_filter)
            filter_city = (c_norm or loc_filter).casefold()

        started = time.perf_counter()
        timeout_s = min(float(self._settings.http_timeout_seconds), 8.0)
        try:
            with httpx.Client(
                headers=_REQUEST_HEADERS,
                timeout=timeout_s,
                transport=self._transport,
                trust_env=False,
            ) as client:
                resp = client.get(UNSTOP_PUBLIC_SEARCH_URL, params=params)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("Unstop public API timed out.") from exc
        except httpx.HTTPError as exc:
            raise ProviderResponseError(f"Unstop public API network error: {exc}") from exc

        if resp.status_code == 429:
            raise ProviderRateLimitError("Unstop API rate limit reached.")
        if resp.status_code >= 400:
            raise ProviderResponseError(f"Unstop public API HTTP {resp.status_code}.")

        payload = resp.json()
        data_wrap = payload.get("data") if isinstance(payload, dict) else {}
        items = data_wrap.get("data") if isinstance(data_wrap, dict) else []
        if not isinstance(items, list):
            items = []

        total_avail = int(data_wrap.get("total")) if isinstance(data_wrap, dict) and data_wrap.get("total") is not None else len(items)
        vacancies: list[NormalizedVacancy] = []

        for item in items:
            if not isinstance(item, dict):
                continue
            opp_id = str(item.get("id") or "")
            title = strip_html_snippet(str(item.get("title") or ""), max_len=160)
            org_obj = item.get("organisation") if isinstance(item.get("organisation"), dict) else {}
            org_name = strip_html_snippet(
                str(org_obj.get("name") or "Indian Employer"),
                max_len=100,
            )
            raw_org_logo = str(item.get("logoUrl2") or org_obj.get("logoUrl") or "").strip()
            if raw_org_logo:
                register_verified_employer_logo(org_name, raw_org_logo)
            seo_url = str(item.get("seo_url") or item.get("public_url") or "").strip()
            if seo_url and not seo_url.startswith("http"):
                seo_url = f"https://unstop.com/{seo_url.lstrip('/')}"
            if not opp_id or not title or not is_valid_http_url(seo_url):
                continue

            details = strip_html_snippet(str(item.get("details") or ""), max_len=1600)
            title_low = title.lower()
            if any(ex in title_low for ex in _NON_IT_INTERNSHIP_EXCLUSIONS):
                continue
            skills = _extract_unstop_skills(item)
            hay_it = f"{title} {details} {' '.join(skills)}"
            if not is_genuine_it_vacancy(title, description=hay_it):
                continue

            job_detail = item.get("jobDetail") if isinstance(item.get("jobDetail"), dict) else {}
            reg_req = item.get("regnRequirements") if isinstance(item.get("regnRequirements"), dict) else {}
            raw_locs = job_detail.get("locations") or item.get("locations") or []
            loc_strs = [str(x).strip() for x in raw_locs if str(x).strip()]
            work_type_raw = str(job_detail.get("type") or "").strip().lower()
            is_remote = work_type_raw in {"wfh", "remote"}
            location_raw = ", ".join(loc_strs) if loc_strs else ("Remote (India)" if is_remote else "India")

            city, state, aliases = extract_all_indian_cities_and_states(location_raw)
            if filter_city:
                city_hay = f"{city or ''} {location_raw} {' '.join(aliases)}".casefold()
                if filter_city not in city_hay and not (query.remote_only and is_remote):
                    continue
            if query.remote_only and not is_remote:
                continue

            mode_norm = normalize_work_mode(
                location_raw,
                explicit_mode="remote" if is_remote else ("hybrid" if work_type_raw == "hybrid" else ("onsite" if work_type_raw == "in_office" else "")),
                title=title,
                description=details,
            )
            min_exp = job_detail.get("min_experience")
            max_exp = job_detail.get("max_experience")
            exp_tier, exp_min, exp_max, edu_req = extract_experience_and_education(
                title,
                details,
                explicit_exp={
                    "min_years": min_exp,
                    "max_years": max_exp,
                    "fresher_friendly": True,
                },
                employment_type="internship",
            )

            end_dt = str(reg_req.get("end_regn_dt") or item.get("end_date") or "") or None
            start_dt = str(reg_req.get("start_regn_dt") or "") or None
            is_paid_fee = item.get("isPaid")
            raw_reg_fee = reg_req.get("reg_fee")
            try:
                reg_fee_amt = float(raw_reg_fee) if raw_reg_fee is not None else None
            except (TypeError, ValueError):
                reg_fee_amt = None

            base_vac = NormalizedVacancy(
                provider_name="unstop",
                external_job_id=f"unstop:{opp_id}",
                dedup_hash=compute_vacancy_dedup_hash(
                    title, org_name, city or location_raw
                ),
                title=title,
                company_name=org_name,
                location_raw=location_raw[:120],
                city=city,
                state=state,
                country="India",
                is_remote=is_remote,
                category_tag="IT Internship",
                description_snippet=details[:650] or title,
                contract_type="internship",
                posted_at=str(item.get("approved_date") or item.get("updated_at") or "")[:10] or None,
                redirect_url=seo_url,
                apply_url=seo_url,
                raw_payload_hash=compute_payload_hash(item),
                work_mode=mode_norm,
                employment_type="internship",
                experience_tier=exp_tier if exp_tier != "unspecified" else "internship",
                experience_min_years=exp_min,
                experience_max_years=exp_max,
                education_req=edu_req,
                required_skills=skills,
                valid_through=end_dt[:10] if end_dt else None,
                city_aliases=aliases,
                company_domain=None,
            )
            enriched = enrich_vacancy_internship_fields(
                base_vac,
                structured_comp=job_detail,
                structured_elig=reg_req.get("eligibility"),
                explicit_is_paid_fee=bool(is_paid_fee) if is_paid_fee is not None else None,
                reg_fee_amount=reg_fee_amt,
                end_date=end_dt,
                start_date=start_dt,
                source_name="Unstop Public Opportunity API (robots.txt Allow:/api/public/*)",
            )
            vacancies.append(enriched)

        latency_ms = int(round((time.perf_counter() - started) * 1000))
        return ProviderSearchResponse(
            provider_name="unstop",
            total_available=total_avail,
            page=query.page,
            vacancies=tuple(vacancies[: query.results_per_page]),
            attribution_text="Live India Student Internships via Unstop Public API",
            attribution_url="https://unstop.com/internships",
            http_status=resp.status_code,
            latency_ms=latency_ms,
        )
