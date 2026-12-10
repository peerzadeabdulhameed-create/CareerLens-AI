"""Stipend extraction, student eligibility parsing, and internship safety verification."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from careerlens.providers.base import (
    FeeStatus,
    NormalizedVacancy,
    SafetyStatus,
)

IT_INTERNSHIP_DOMAINS: tuple[str, ...] = (
    "Software Engineering",
    "Backend Development",
    "Frontend Development",
    "Full Stack Development",
    "Python Development",
    "Java Development",
    "Artificial Intelligence",
    "Generative AI",
    "Machine Learning",
    "Data Science",
    "Data Analytics",
    "Cybersecurity",
    "Cloud Computing",
    "DevOps",
    "Mobile Development",
    "Software Testing",
    "UI/UX",
    "Computer Networking",
    "Embedded Software",
    "Research and Development",
)

DOMAIN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "Software Engineering": ("software engineer", "sde", "software dev", "swe", "engineering intern"),
    "Backend Development": ("backend", "back-end", "api", "microservices", "server-side", "node", "django", "fastapi"),
    "Frontend Development": ("frontend", "front-end", "react", "angular", "vue", "next.js", "typescript"),
    "Full Stack Development": ("full stack", "fullstack", "full-stack", "mern", "mean"),
    "Python Development": ("python", "django", "flask", "fastapi"),
    "Java Development": ("java", "spring", "spring boot", "jvm"),
    "Artificial Intelligence": ("artificial intelligence", "ai ", " ai", "computer vision", "nlp"),
    "Generative AI": ("generative ai", "genai", "gen ai", "llm", "rag", "langchain", "prompt"),
    "Machine Learning": ("machine learning", "ml ", " ml", "deep learning", "pytorch", "tensorflow"),
    "Data Science": ("data scien", "predictive model", "statistical", "scikit"),
    "Data Analytics": ("data analy", "power bi", "tableau", "business intelligence", "sql", "excel"),
    "Cybersecurity": ("cyber", "security", "infosec", "penetration", "soc ", "vulnerability"),
    "Cloud Computing": ("cloud", "aws", "azure", "gcp", "solutions architect"),
    "DevOps": ("devops", "sre", "kubernetes", "docker", "ci/cd", "terraform", "linux"),
    "Mobile Development": ("android", "ios", "flutter", "react native", "kotlin", "swift", "mobile"),
    "Software Testing": ("testing", "qa", "quality assurance", "sdet", "automation test", "selenium", "pytest"),
    "UI/UX": ("ui/ux", "ui ux", "ux design", "ui design", "figma", "product design", "wireframe"),
    "Computer Networking": ("network", "tcp/ip", "routing", "cisco", "switching", "5g"),
    "Embedded Software": ("embedded", "firmware", "rtos", "vlsi", "c/c++", "microcontroller", "iot"),
    "Research and Development": ("research", "r&d", "applied scientist", "research intern"),
}

_OFFICIAL_ATS_DOMAINS: frozenset[str] = frozenset(
    {
        "boards.greenhouse.io",
        "job-boards.greenhouse.io",
        "jobs.lever.co",
        "jobs.ashbyhq.com",
        "amazon.jobs",
        "www.amazon.jobs",
        "careers.oracle.com",
        "eeho.fa.us2.oraclecloud.com",
        "careers.amd.com",
        "jobs.smartrecruiters.com",
        "careers.smartrecruiters.com",
        "salesforce.wd12.myworkdayjobs.com",
        "adobe.wd5.myworkdayjobs.com",
        "nvidia.wd5.myworkdayjobs.com",
        "careers.microsoft.com",
        "www.google.com",
        "careers.google.com",
        "jobs.apple.com",
        "jobs.nvidia.com",
        "jobs.cisco.com",
        "careers.salesforce.com",
        "jobs.intel.com",
        "jobs.sap.com",
        "www.ibm.com",
        "www.tcs.com",
        "www.infosys.com",
        "careers.wipro.com",
        "www.zoho.com",
        "razorpay.com",
        "groww.in",
    }
)

_ANNUAL_MARKER_RE = re.compile(
    r"\b(lpa|per\s+annum|p\.a\.|annum|annual|yearly|/year|/yr|ctc)\b",
    re.IGNORECASE,
)
_MONTHLY_MARKER_RE = re.compile(
    r"(/\s*month|/\s*mo\b|per\s+month|p\.m\.|monthly|\bstipend\b)",
    re.IGNORECASE,
)
_INR_RANGE_MONTHLY_RE = re.compile(
    r"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)\s*(k)?\s*(?:-|to|–|—)\s*(?:₹|rs\.?|inr)?\s*([\d,]+(?:\.\d+)?)\s*(k)?\s*(?:/\s*month|/\s*mo\b|per\s+month|p\.m\.|monthly)",
    re.IGNORECASE,
)
_INR_SINGLE_MONTHLY_RE = re.compile(
    r"(?:stipend[^.\n]{0,30}?)?(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)\s*(k)?\s*(?:/\s*month|/\s*mo\b|per\s+month|p\.m\.|monthly)",
    re.IGNORECASE,
)
_STIPEND_LABEL_RE = re.compile(
    r"stipend\s*[:\-–]?\s*(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)\s*(k)?(?:\s*(?:-|to|–)\s*(?:₹|rs\.?|inr)?\s*([\d,]+(?:\.\d+)?)\s*(k)?)?",
    re.IGNORECASE,
)
_PERF_STIPEND_RE = re.compile(
    r"\b(performance[- ]based\s+stipend|commission[- ]based|stipend\s+based\s+on\s+performance|incentive[- ]only)\b",
    re.IGNORECASE,
)
_UNPAID_STIPEND_RE = re.compile(
    r"\b(?:unpaid\s+(?:\w+\s+)?internship|unpaid\s+role|unpaid\s+position|no\s+stipend|without\s+stipend|zero\s+stipend|volunteer\s+internship)\b",
    re.IGNORECASE,
)
_PAID_UNDISCLOSED_RE = re.compile(
    r"\b(paid\s+internship|competitive\s+stipend|stipend\s+provided|attractive\s+stipend|fixed\s+stipend)\b",
    re.IGNORECASE,
)
_STUDENT_FEE_RE = re.compile(
    r"\b(registration\s+fee|application\s+fee|training\s+fee|certificate\s+fee|"
    r"placement\s+fee|security\s+deposit|caution\s+deposit|pay\s+₹|fee\s+of\s+₹|"
    r"fees\s+required|paid\s+training\s+program|pay\s+for\s+training)\b",
    re.IGNORECASE,
)
_NO_FEE_RE = re.compile(
    r"\b(no\s+fee|free\s+to\s+apply|zero\s+registration\s+fee|no\s+charges)\b",
    re.IGNORECASE,
)
_SUSPICIOUS_RE = re.compile(
    r"(whatsapp\s+(?:only|number|on|\+?\d)|telegram\s*@|"
    r"@(?:gmail|yahoo|hotmail|outlook)\.com|"
    r"earn\s+(?:rs\.?|₹)?\s*1?\d{5}\s+(?:per\s+week|daily)|"
    r"pay\s+after\s+placement\s+bond)",
    re.IGNORECASE,
)

_BATCH_YEAR_RE = re.compile(r"\b(202[5-9]|203[0-5])\b")
_CGPA_RE = re.compile(r"(?:cgpa|gpa)\s*(?:>=|≥|of|above|min(?:imum)?)?\s*(\d(?:\.\d{1,2})?)", re.I)
_DURATION_RE = re.compile(r"\b(\d{1,2}(?:\s*[-–to]+\s*\d{1,2})?\s+(?:months?|weeks?))\b", re.I)
_NOMINATION_RE = re.compile(
    r"\b(university\s+nomination|college\s+nomination|tpo\s+endorsement|noc\s+required)\b",
    re.I,
)


def _parse_num_token(raw_num: str, k_suffix: str | None) -> float | None:
    try:
        val = float(str(raw_num).replace(",", ""))
        if k_suffix and k_suffix.lower() == "k":
            val *= 1000.0
        return round(val, 2)
    except ValueError:
        return None


def _parse_ashby_compensation(comp: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(comp, dict) or not comp:
        return {}
    raw_summary = str(
        comp.get("scrapeableCompensationSalarySummary")
        or comp.get("compensationTierSummary")
        or ""
    ).strip()
    if not raw_summary:
        tiers = comp.get("compensationTiers") or []
        if isinstance(tiers, list) and tiers:
            raw_summary = str(tiers[0].get("tierSummary") or "").strip()
    if not raw_summary:
        return {}

    is_inr = bool(re.search(r"(?:₹|inr|rs\.?)", raw_summary, re.I))
    is_monthly = bool(_MONTHLY_MARKER_RE.search(raw_summary))
    is_annual = bool(_ANNUAL_MARKER_RE.search(raw_summary))
    nums = [
        _parse_num_token(m[0], m[1])
        for m in re.findall(r"([\d,]+(?:\.\d+)?)\s*(k)?", raw_summary, re.I)
    ]
    nums_clean = [n for n in nums if n is not None and n >= 1000]
    s_min = nums_clean[0] if nums_clean else None
    s_max = nums_clean[1] if len(nums_clean) > 1 else s_min

    # Also check structured summaryComponents when present (Ashby includeCompensation=true)
    if s_min is None or (not is_monthly and not is_annual):
        for sc in comp.get("summaryComponents") or []:
            if not isinstance(sc, dict):
                continue
            cur = str(sc.get("currencyCode") or "").upper()
            interval = str(sc.get("interval") or "").upper()
            c_min = sc.get("minValue")
            c_max = sc.get("maxValue")
            if isinstance(c_min, (int, float)) and c_min > 0:
                if interval == "MONTHLY":
                    is_monthly = True
                    is_inr = (cur == "INR") or is_inr
                    s_min = float(c_min)
                    s_max = float(c_max) if isinstance(c_max, (int, float)) else s_min
                    break

    # Refuse interpreting annual salaries as monthly stipends
    if is_annual and not is_monthly:
        return {
            "compensation_status": "not_disclosed",
            "compensation_type": "unknown",
            "compensation_raw_text": raw_summary,
            "compensation_source": "Ashby includeCompensation API (annual range omitted from monthly stipend)",
            "stipend_monthly_inr": None,
            "salary_min": s_min,
            "salary_max": s_max,
            "salary_currency": "INR" if is_inr else ("USD" if "$" in raw_summary else None),
            "salary_period": "annual",
            "salary_verified": bool(s_min and is_inr),
        }

    if s_min is not None and is_monthly:
        return {
            "compensation_status": "confirmed_paid",
            "compensation_type": "range" if (s_max and s_max != s_min) else "fixed",
            "compensation_raw_text": raw_summary,
            "compensation_source": "Ashby Public Posting API (includeCompensation=true)",
            "stipend_monthly_inr": s_min if is_inr and s_min < 250000 else None,
            "salary_min": s_min,
            "salary_max": s_max,
            "salary_currency": "INR" if is_inr else ("USD" if "$" in raw_summary else None),
            "salary_period": "monthly",
            "salary_verified": True,
        }

    return {
        "compensation_status": "paid_undisclosed",
        "compensation_type": "unknown",
        "compensation_raw_text": raw_summary,
        "compensation_source": "Ashby Public Posting API (includeCompensation=true)",
        "stipend_monthly_inr": None,
        "salary_min": None,
        "salary_max": None,
        "salary_currency": None,
        "salary_period": None,
        "salary_verified": False,
    }


def extract_stipend_metadata(
    title: str,
    description_text: str = "",
    *,
    structured_comp: dict[str, Any] | None = None,
    source_name: str = "",
    has_student_fee: bool = False,
) -> dict[str, Any]:
    """Extract verified monthly stipend metadata cleanly without fabricating or conflating CTC."""
    hay = f"{title}\n{description_text}"

    if has_student_fee or _STUDENT_FEE_RE.search(hay):
        return {
            "compensation_status": "fee_required",
            "compensation_type": "unknown",
            "compensation_raw_text": "Student fee / deposit phrase detected",
            "compensation_source": source_name or "Posting text check",
            "stipend_monthly_inr": None,
            "salary_min": None,
            "salary_max": None,
            "salary_currency": None,
            "salary_period": None,
            "salary_verified": False,
        }

    # 1. Structured provider compensation (Unstop jobDetail or Ashby includeCompensation)
    if isinstance(structured_comp, dict) and structured_comp:
        if "compensationTierSummary" in structured_comp or "scrapeableCompensationSalarySummary" in structured_comp or "compensationTiers" in structured_comp:
            ashby_parsed = _parse_ashby_compensation(structured_comp)
            if ashby_parsed:
                return ashby_parsed

        paid_flag = str(structured_comp.get("paid_unpaid") or "").strip().lower()
        pay_in = str(structured_comp.get("pay_in") or "").strip().lower()
        not_disclosed = bool(structured_comp.get("not_disclosed"))
        raw_cur = str(structured_comp.get("currency") or "").strip().lower()
        currency = "INR" if ("rupee" in raw_cur or raw_cur in {"inr", "rs", "₹"}) else (raw_cur.upper() if raw_cur else None)
        s_min_raw = structured_comp.get("min_salary")
        s_max_raw = structured_comp.get("max_salary")

        if paid_flag == "unpaid":
            return {
                "compensation_status": "unpaid",
                "compensation_type": "unpaid",
                "compensation_raw_text": "Unpaid (stated by employer)",
                "compensation_source": source_name or "Structured API",
                "stipend_monthly_inr": None,
                "salary_min": None,
                "salary_max": None,
                "salary_currency": None,
                "salary_period": None,
                "salary_verified": False,
            }

        if not not_disclosed and s_min_raw is not None:
            try:
                v_min = float(s_min_raw)
                v_max = float(s_max_raw) if s_max_raw is not None else v_min
                if v_min > 0:
                    # Strictly verify monthly period vs annual
                    if pay_in in {"monthly", "month", ""} and v_min < 250000:
                        raw_txt = (
                            f"₹{int(v_min):,} - ₹{int(v_max):,}/month"
                            if v_max > v_min
                            else f"₹{int(v_min):,}/month"
                        )
                        return {
                            "compensation_status": "confirmed_paid",
                            "compensation_type": "range" if v_max > v_min else "fixed",
                            "compensation_raw_text": raw_txt if currency == "INR" else f"{currency or ''} {v_min:,.0f}/month".strip(),
                            "compensation_source": source_name or "Structured API",
                            "stipend_monthly_inr": v_min if currency == "INR" else None,
                            "salary_min": v_min,
                            "salary_max": v_max,
                            "salary_currency": currency or "INR",
                            "salary_period": "monthly",
                            "salary_verified": True,
                        }
            except (TypeError, ValueError):
                pass

        if paid_flag == "paid":
            return {
                "compensation_status": "paid_undisclosed",
                "compensation_type": "unknown",
                "compensation_raw_text": "Paid (amount undisclosed by employer)",
                "compensation_source": source_name or "Structured API",
                "stipend_monthly_inr": None,
                "salary_min": None,
                "salary_max": None,
                "salary_currency": None,
                "salary_period": None,
                "salary_verified": False,
            }

    # 2. Textual explicit stipend extraction (strictly avoiding annual CTC/LPA conflation)
    if _PERF_STIPEND_RE.search(hay):
        return {
            "compensation_status": "performance_based",
            "compensation_type": "performance",
            "compensation_raw_text": "Performance-based / incentive stipend",
            "compensation_source": source_name or "Posting description",
            "stipend_monthly_inr": None,
            "salary_min": None,
            "salary_max": None,
            "salary_currency": "INR",
            "salary_period": "monthly",
            "salary_verified": False,
        }

    if _UNPAID_STIPEND_RE.search(hay):
        return {
            "compensation_status": "unpaid",
            "compensation_type": "unpaid",
            "compensation_raw_text": "Unpaid (stated in description)",
            "compensation_source": source_name or "Posting description",
            "stipend_monthly_inr": None,
            "salary_min": None,
            "salary_max": None,
            "salary_currency": None,
            "salary_period": None,
            "salary_verified": False,
        }

    m_range = _INR_RANGE_MONTHLY_RE.search(hay)
    if m_range:
        v1 = _parse_num_token(m_range.group(1), m_range.group(2))
        v2 = _parse_num_token(m_range.group(3), m_range.group(4))
        if v1 and v2 and 1000 <= v1 <= v2 <= 250000:
            return {
                "compensation_status": "confirmed_paid",
                "compensation_type": "range" if v2 > v1 else "fixed",
                "compensation_raw_text": m_range.group(0).strip(),
                "compensation_source": source_name or "Posting description",
                "stipend_monthly_inr": v1,
                "salary_min": v1,
                "salary_max": v2,
                "salary_currency": "INR",
                "salary_period": "monthly",
                "salary_verified": True,
            }

    for pat in (_INR_SINGLE_MONTHLY_RE, _STIPEND_LABEL_RE):
        m_single = pat.search(hay)
        if m_single:
            snippet_ctx = hay[max(0, m_single.start() - 25) : min(len(hay), m_single.end() + 25)]
            if _ANNUAL_MARKER_RE.search(snippet_ctx) and not _MONTHLY_MARKER_RE.search(snippet_ctx):
                continue
            v1 = _parse_num_token(m_single.group(1), m_single.group(2))
            v2 = (
                _parse_num_token(m_single.group(3), m_single.group(4))
                if pat is _STIPEND_LABEL_RE and m_single.group(3)
                else v1
            )
            if v1 and 1000 <= v1 <= 250000:
                v_high = v2 if (v2 and v2 >= v1 and v2 <= 250000) else v1
                return {
                    "compensation_status": "confirmed_paid",
                    "compensation_type": "range" if v_high > v1 else "fixed",
                    "compensation_raw_text": m_single.group(0).strip(),
                    "compensation_source": source_name or "Posting description",
                    "stipend_monthly_inr": v1,
                    "salary_min": v1,
                    "salary_max": v_high,
                    "salary_currency": "INR",
                    "salary_period": "monthly",
                    "salary_verified": True,
                }

    if _PAID_UNDISCLOSED_RE.search(hay):
        return {
            "compensation_status": "paid_undisclosed",
            "compensation_type": "unknown",
            "compensation_raw_text": "Paid internship (amount undisclosed)",
            "compensation_source": source_name or "Posting description",
            "stipend_monthly_inr": None,
            "salary_min": None,
            "salary_max": None,
            "salary_currency": None,
            "salary_period": None,
            "salary_verified": False,
        }

    return {
        "compensation_status": "not_disclosed",
        "compensation_type": "unknown",
        "compensation_raw_text": "Stipend not disclosed",
        "compensation_source": source_name or "Posting text",
        "stipend_monthly_inr": None,
        "salary_min": None,
        "salary_max": None,
        "salary_currency": None,
        "salary_period": None,
        "salary_verified": False,
    }


def extract_student_eligibility(
    title: str,
    description_text: str = "",
    *,
    structured_elig: dict[str, Any] | str | None = None,
    end_date: str | None = None,
    start_date: str | None = None,
) -> dict[str, Any]:
    """Extract degree, branch, graduation batch, CGPA, nomination, duration, and deadlines."""
    degrees: list[str] = []
    branches: list[str] = []
    grad_years: list[int] = []
    academic_year: str | None = None
    min_cgpa: float | None = None
    nomination: bool | None = None

    # 1. Structured JSON (e.g., Unstop regnRequirements.eligibility)
    parsed_json: dict[str, Any] = {}
    if isinstance(structured_elig, str) and structured_elig.strip():
        try:
            obj = json.loads(structured_elig)
            if isinstance(obj, dict):
                parsed_json = obj
        except json.JSONDecodeError:
            parsed_json = {}
    elif isinstance(structured_elig, dict):
        parsed_json = structured_elig

    _course_map = {
        "btech": "B.Tech",
        "be": "B.E.",
        "mtech": "M.Tech",
        "bca": "BCA",
        "mca": "MCA",
        "mca1": "MCA",
        "bsc": "B.Sc",
        "msc": "M.Sc",
    }
    if parsed_json:
        for yr in parsed_json.get("studentPassoutYearsSelected") or []:
            if isinstance(yr, int) or (isinstance(yr, str) and yr.isdigit()):
                grad_years.append(int(yr))
        eng = parsed_json.get("engineering")
        if isinstance(eng, list):
            for entry in eng:
                if isinstance(entry, dict):
                    c = str(entry.get("course") or "").lower()
                    if c in _course_map and _course_map[c] not in degrees:
                        degrees.append(_course_map[c])
                    for p_yr in entry.get("passoutYear") or []:
                        if isinstance(p_yr, int) or (isinstance(p_yr, str) and str(p_yr).isdigit()):
                            grad_years.append(int(p_yr))
                elif entry == "allCourses" and "Engineering (All)" not in degrees:
                    degrees.append("Engineering (All)")

        min_marks = parsed_json.get("minMarks") or {}
        if isinstance(min_marks, dict):
            raw_cg = min_marks.get("high_school_cgpa")
            if isinstance(raw_cg, (int, float)) and raw_cg > 0:
                min_cgpa = float(raw_cg)

    # 2. Textual extraction
    hay = f"{title}\n{description_text}"
    for label, rx in (
        ("B.Tech", r"\bb\.?\s?tech\b"),
        ("B.E.", r"\bb\.?\s?e\.?\b"),
        ("M.Tech", r"\bm\.?\s?tech\b"),
        ("BCA", r"\bbca\b"),
        ("MCA", r"\bmca\b"),
        ("B.Sc CS", r"\bb\.?\s?sc\b"),
        ("M.Sc CS", r"\bm\.?\s?sc\b"),
        ("Ph.D", r"\bph\.?\s?d\b"),
    ):
        if re.search(rx, hay, re.I) and label not in degrees:
            degrees.append(label)

    for br, rx in (
        ("Computer Science / CSE", r"\b(computer\s+science|cse|cs)\b"),
        ("Information Technology", r"\b(information\s+technology|it\s+branch)\b"),
        ("AI & Data Science", r"\b(artificial\s+intelligence|data\s+science|ai\s*&\s*ds)\b"),
        ("Electronics / ECE", r"\b(ece|electronics\s+and\s+communication)\b"),
    ):
        if re.search(rx, hay, re.I) and br not in branches:
            branches.append(br)

    for m_yr in _BATCH_YEAR_RE.findall(hay):
        # Context guard: only capture years mentioned alongside batch/graduating/class/passout/summer/winter
        ctx_rx = rf"(?:batch|class\s+of|graduat|passout|passing\s+out|pursuing|summer|winter|intern)[^.\n]{{0,32}}\b{m_yr}\b|\b{m_yr}\b[^.\n]{{0,24}}(?:batch|graduat|passout|intern)"
        if re.search(ctx_rx, hay, re.I):
            grad_years.append(int(m_yr))

    if re.search(r"\b(pre[- ]?final\s+year|3rd\s+year|third\s+year)\b", hay, re.I):
        academic_year = "Pre-final Year"
    elif re.search(r"\b(final\s+year|4th\s+year|fourth\s+year)\b", hay, re.I):
        academic_year = "Final Year"
    elif re.search(r"\b(2nd\s+year|second\s+year)\b", hay, re.I):
        academic_year = "2nd Year+"

    if min_cgpa is None:
        m_cg = _CGPA_RE.search(hay)
        if m_cg:
            val = float(m_cg.group(1))
            if 4.0 <= val <= 10.0:
                min_cgpa = val

    if _NOMINATION_RE.search(hay):
        nomination = True

    dur_m = _DURATION_RE.search(hay)
    duration_text = dur_m.group(1).strip() if dur_m else None
    deadline_clean = str(end_date)[:10] if end_date else None
    if not deadline_clean:
        dl_m = re.search(
            r"(?:apply\s+(?:before|by)|deadline|last\s+date)[:\s-]*(\d{4}-\d{2}-\d{2})",
            hay,
            re.I,
        )
        if dl_m:
            deadline_clean = dl_m.group(1)
    start_clean = str(start_date)[:10] if start_date else None

    return {
        "eligible_degrees": tuple(dict.fromkeys(degrees)),
        "eligible_branches": tuple(dict.fromkeys(branches)),
        "eligible_grad_years": tuple(sorted(set(grad_years))),
        "current_academic_year": academic_year,
        "min_cgpa": min_cgpa,
        "university_nomination_required": nomination,
        "duration_text": duration_text,
        "start_date_text": start_clean,
        "application_deadline": deadline_clean,
    }


def evaluate_internship_safety(
    *,
    company_name: str,
    apply_url: str,
    redirect_url: str,
    description_text: str,
    provider_name: str,
    explicit_is_paid_fee: bool | None = None,
    reg_fee_amount: float | None = None,
    valid_through: str | None = None,
) -> tuple[SafetyStatus, FeeStatus, tuple[str, ...]]:
    """Evaluate fee requirements, official domain evidence, and suspicious signals responsibly."""
    flags: list[str] = []
    hay = f"{company_name}\n{description_text}"

    # 1. Explicit fee detection
    fee_detected = bool(
        explicit_is_paid_fee
        or (reg_fee_amount is not None and reg_fee_amount > 0)
        or _STUDENT_FEE_RE.search(hay)
    )
    if fee_detected:
        flags.append("student_fee_required_detected")
        return "blocked_fee_required", "fee_required", tuple(flags)

    # 2. Suspicious recruitment indicators -> hold for admin review
    if _SUSPICIOUS_RE.search(hay):
        flags.append("suspicious_recruitment_contact_or_claim")
        return "pending_admin_review", "unknown", tuple(flags)

    target_url = apply_url or redirect_url
    parsed = urlparse(target_url)
    host = parsed.netloc.lower()
    if parsed.scheme != "https":
        flags.append("non_https_application_url")

    # Expiry check
    if valid_through:
        try:
            exp_dt = datetime.fromisoformat(str(valid_through)[:10]).replace(tzinfo=UTC)
            if exp_dt.date() < datetime.now(UTC).date():
                flags.append("deadline_passed")
        except ValueError:
            pass

    # 3. Domain & official portal verification
    is_official_host = (
        host in _OFFICIAL_ATS_DOMAINS
        or host.endswith((".gov.in", ".nic.in", ".ac.in", ".edu"))
        or provider_name in {"greenhouse", "lever", "ashby", "company_feeds"}
    )
    if is_official_host:
        flags.append("official_source_or_ats_domain")
        fee_st: FeeStatus = "confirmed_no_fee" if (explicit_is_paid_fee is False or _NO_FEE_RE.search(hay)) else "unknown"
        if fee_st == "unknown":
            flags.append("fee_status_not_explicitly_stated")
        return "verified_official", fee_st, tuple(flags)

    if explicit_is_paid_fee is False or (reg_fee_amount is not None and reg_fee_amount == 0) or _NO_FEE_RE.search(hay):
        flags.append("portal_listed_no_registration_fee")
        return "no_fee_unverified_portal", "confirmed_no_fee", tuple(flags)

    flags.append("fee_status_unconfirmed")
    return "no_fee_unverified_portal", "unknown", tuple(flags)


def check_student_eligibility(
    vac: NormalizedVacancy,
    *,
    grad_year: int | None = None,
    degree: str = "",
    cgpa: float | None = None,
) -> tuple[bool, tuple[str, ...]]:
    """Enforce hard student eligibility rules independently from skill match score."""
    reasons: list[str] = []
    if grad_year is not None and vac.eligible_grad_years:
        if grad_year not in vac.eligible_grad_years:
            yrs_str = ", ".join(str(y) for y in vac.eligible_grad_years)
            reasons.append(f"Batch mismatch: posting requires {yrs_str} graduating batch (selected: {grad_year}).")

    if cgpa is not None and vac.min_cgpa is not None and cgpa < vac.min_cgpa:
        reasons.append(f"CGPA mismatch: posting requires >= {vac.min_cgpa:.1f} CGPA.")

    deg_clean = degree.strip().casefold()
    if deg_clean and deg_clean not in {"any", "all"} and vac.eligible_degrees:
        if not any(
            deg_clean in d.casefold() or d.casefold() in deg_clean or "all" in d.casefold()
            for d in vac.eligible_degrees
        ):
            reasons.append(
                f"Degree mismatch: requires {', '.join(vac.eligible_degrees)} (selected: {degree})."
            )

    return len(reasons) == 0, tuple(reasons)


def matches_internship_domain(vac: NormalizedVacancy, domain_filter: str) -> bool:
    """Filter a vacancy accurately across all 20 India IT internship specializations."""
    if not domain_filter or domain_filter == "All":
        return True
    keywords = DOMAIN_KEYWORDS.get(domain_filter)
    if not keywords:
        return True
    hay = f" {vac.title} {vac.description_snippet} {' '.join(vac.required_skills)} ".lower()
    return any(kw in hay for kw in keywords)


def enrich_vacancy_internship_fields(
    vac: NormalizedVacancy,
    *,
    structured_comp: dict[str, Any] | None = None,
    structured_elig: dict[str, Any] | str | None = None,
    explicit_is_paid_fee: bool | None = None,
    reg_fee_amount: float | None = None,
    end_date: str | None = None,
    start_date: str | None = None,
    source_name: str = "",
) -> NormalizedVacancy:
    """Attach verified stipend, student eligibility, and safety fields cleanly to a NormalizedVacancy."""
    comp = extract_stipend_metadata(
        vac.title,
        vac.description_snippet,
        structured_comp=structured_comp,
        source_name=source_name or vac.provider_name,
        has_student_fee=bool(explicit_is_paid_fee or (reg_fee_amount and reg_fee_amount > 0)),
    )
    elig = extract_student_eligibility(
        vac.title,
        vac.description_snippet,
        structured_elig=structured_elig,
        end_date=end_date or vac.valid_through,
        start_date=start_date,
    )
    safety_status, fee_status, safety_flags = evaluate_internship_safety(
        company_name=vac.company_name,
        apply_url=vac.apply_url,
        redirect_url=vac.redirect_url,
        description_text=vac.description_snippet,
        provider_name=vac.provider_name,
        explicit_is_paid_fee=explicit_is_paid_fee,
        reg_fee_amount=reg_fee_amount,
        valid_through=elig["application_deadline"] or vac.valid_through,
    )

    updates: dict[str, Any] = {
        "compensation_status": comp["compensation_status"],
        "compensation_type": comp["compensation_type"],
        "compensation_raw_text": comp["compensation_raw_text"],
        "compensation_source": comp["compensation_source"],
        "stipend_monthly_inr": comp["stipend_monthly_inr"],
        "eligible_degrees": elig["eligible_degrees"],
        "eligible_branches": elig["eligible_branches"],
        "eligible_grad_years": elig["eligible_grad_years"],
        "current_academic_year": elig["current_academic_year"],
        "min_cgpa": elig["min_cgpa"],
        "university_nomination_required": elig["university_nomination_required"],
        "duration_text": elig["duration_text"],
        "start_date_text": elig["start_date_text"],
        "application_deadline": elig["application_deadline"],
        "safety_status": safety_status,
        "safety_flags": safety_flags,
        "fee_status": fee_status,
    }
    # Fill missing salary fields cleanly only when newly verified
    if vac.salary_min is None and comp["salary_min"] is not None:
        updates["salary_min"] = comp["salary_min"]
        updates["salary_max"] = comp["salary_max"]
        updates["salary_currency"] = comp["salary_currency"]
        updates["salary_period"] = comp["salary_period"]
        updates["salary_verified"] = comp["salary_verified"]
        updates["salary_is_predicted"] = 0 if comp["salary_verified"] else None
    elif (
        vac.salary_verified
        and vac.salary_currency == "INR"
        and vac.salary_period == "monthly"
        and vac.salary_min is not None
        and updates["stipend_monthly_inr"] is None
    ):
        updates["stipend_monthly_inr"] = float(vac.salary_min)
        updates["compensation_status"] = "confirmed_paid"
        updates["compensation_type"] = (
            "range" if (vac.salary_max and vac.salary_max > vac.salary_min) else "fixed"
        )
        updates["compensation_raw_text"] = (
            f"INR {vac.salary_min:,.0f} - {vac.salary_max:,.0f}/month"
            if vac.salary_max and vac.salary_max > vac.salary_min
            else f"INR {vac.salary_min:,.0f}/month"
        )

    return vac.model_copy(update=updates)
