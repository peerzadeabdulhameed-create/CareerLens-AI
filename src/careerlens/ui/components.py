"""HTML-escaped dark-navy UI components, KPI cards, and safe vacancy/recommendation renderers."""

from __future__ import annotations

import base64
import html
import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import streamlit as st
import streamlit.components.v1 as components

from careerlens.providers.base import NormalizedVacancy, is_valid_http_url
from careerlens.providers.companies import build_company_logo_badge

_ALLOWED_TONES: frozenset[str] = frozenset({"default", "cyan", "emerald", "amber"})


@dataclass(frozen=True, slots=True)
class KpiCardSpec:
    """Descriptor for one responsive KPI card."""

    label: str
    value: str
    note: str = ""
    tone: str = "default"
    icon: str = ""


_KPI_ICON_SVGS: dict[str, tuple[str, str]] = {
    "target": (
        "",
        '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/>'
        '<circle cx="12" cy="12" r="1.5" fill="currentColor"/></svg>',
    ),
    "layers": (
        "",
        '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><path d="M12 2L2 7l10 5 10-5-10-5z"/>'
        '<path d="M2 12l10 5 10-5"/><path d="M2 17l10 5 10-5"/></svg>',
    ),
    "briefcase": (
        "",
        '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><rect x="3" y="7" width="18" height="13" rx="2.5"/>'
        '<path d="M8 7V5a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>',
    ),
    "grad": (
        "tone-blue",
        '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><path d="M22 10l-10-5-10 5 10 5 10-5z"/>'
        '<path d="M6 12.5v4c0 2 2.7 3.5 6 3.5s6-1.5 6-3.5v-4"/></svg>',
    ),
    "users": (
        "",
        '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/>'
        '<circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/>'
        '<path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>',
    ),
    "clock": (
        "tone-amber",
        '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><circle cx="12" cy="12" r="9"/>'
        '<path d="M12 7v5l3 2"/></svg>',
    ),
    "activity": (
        "tone-blue",
        '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><path d="M22 12h-4l-3 9L9 3l-3 9H2"/></svg>',
    ),
    "shield": (
        "tone-emerald",
        '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>'
        '<path d="M9 12l2 2 4-4"/></svg>',
    ),
}


def esc(value: object) -> str:
    """Escape dynamic text safely before embedding in Streamlit HTML."""
    return html.escape("" if value is None else str(value), quote=True)


@st.cache_data(show_spinner=False)
def _read_css_cached(path_str: str, mtime_ns: int, size_bytes: int) -> str:
    """Cache static stylesheet text, keyed by path, mtime, and file size."""
    del mtime_ns, size_bytes
    return Path(path_str).read_text(encoding="utf-8")


def inject_global_styles(css_path: Path) -> None:
    """Load and inject modular stylesheet safely into the current Streamlit page."""
    if not css_path.is_file():
        return
    stat = css_path.stat()
    css_text = _read_css_cached(str(css_path.resolve()), stat.st_mtime_ns, stat.st_size)
    st.markdown(f"<style>\n{css_text}\n</style>", unsafe_allow_html=True)


def inject_unauthenticated_viewport_css() -> None:
    """Hide guest sidebar, padding, and Streamlit chrome for edge-to-edge auth experience."""
    st.markdown(
        """
        <style>
        [data-testid="stSidebar"],
        [data-testid="stSidebarCollapsedControl"],
        [data-testid="stToolbar"],
        [data-testid="stDecoration"],
        [data-testid="stStatusWidget"],
        [data-testid="stSkeleton"],
        #MainMenu,
        footer,
        header[data-testid="stHeader"] {
            display: none !important;
        }
        [data-testid="stAppViewContainer"] {
            background: #EAE4FE !important;
        }
        section.stMain,
        [data-testid="stMain"],
        [data-testid="stMainBlockContainer"],
        .block-container {
            max-width: 100vw !important;
            width: 100vw !important;
            padding: 0 !important;
            margin: 0 !important;
        }
        [data-testid="stVerticalBlock"],
        [data-testid="stElementContainer"] {
            gap: 0 !important;
            padding: 0 !important;
            margin: 0 !important;
        }
        [data-testid="stCustomComponentV1"],
        [data-testid="stCustomComponentV1"] iframe,
        iframe[title*="careerlens_auth"] {
            width: 100vw !important;
            max-width: 100vw !important;
            min-height: 100vh !important;
            border: none !important;
            display: block !important;
            margin: 0 !important;
            padding: 0 !important;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


@st.cache_data(show_spinner=False)
def load_asset_data_uri(asset_path_str: str) -> str | None:
    """Read a binary image asset safely into a base64 data URI for inline rendering."""
    path = Path(asset_path_str)
    if not path.is_file():
        return None
    suffix = path.suffix.lower().lstrip(".") or "png"
    mime = "jpeg" if suffix in {"jpg", "jpeg"} else suffix
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:image/{mime};base64,{encoded}"


def build_hero_html(title: str, subtitle: str, badge_text: str | None = None) -> str:
    """Build accessible dark-navy hero banner HTML with full escaping."""
    badge_html = (
        f'<div class="cl-hero-badge">{esc(badge_text)}</div>'
        if badge_text and badge_text.strip()
        else ""
    )
    return (
        '<section class="cl-hero" aria-label="Page summary">'
        f"{badge_html}"
        f'<h1 class="cl-hero-title">{esc(title)}</h1>'
        f'<p class="cl-hero-subtitle">{esc(subtitle)}</p>'
        "</section>"
    )


def build_kpi_grid_html(cards: Sequence[KpiCardSpec]) -> str:
    """Build responsive CSS grid of KPI cards with optional icon chips and tabular numerals."""
    blocks: list[str] = ['<div class="cl-kpi-grid">']
    for idx, card in enumerate(cards):
        tone = card.tone if card.tone in _ALLOWED_TONES else "default"
        tone_cls = "" if tone == "default" else f" tone-{tone}"
        note_html = f'<div class="cl-kpi-note">{esc(card.note)}</div>' if card.note else ""
        icon_html = ""
        if card.icon and card.icon in _KPI_ICON_SVGS:
            chip_cls, svg_markup = _KPI_ICON_SVGS[card.icon]
            cls_attr = f"cl-kpi-icon-chip {chip_cls}".strip()
            icon_html = f'<div class="{cls_attr}" aria-hidden="true">{svg_markup}</div>'
        delay_ms = min(idx * 60, 360)
        blocks.append(
            f'<div class="cl-kpi-card" style="animation-delay:{delay_ms}ms;">'
            f"{icon_html}"
            '<div class="cl-kpi-body">'
            f'<div class="cl-kpi-label">{esc(card.label)}</div>'
            f'<div class="cl-kpi-value{tone_cls}">{esc(card.value)}</div>'
            f"{note_html}"
            "</div></div>"
        )
    blocks.append("</div>")
    return "".join(blocks)


def build_circular_progress_svg(
    score_pct: float,
    status_label: str,
    subtitle: str = "",
) -> str:
    """Render animated circular SVG progress indicator connected to real readiness."""
    clamped = max(0.0, min(100.0, float(score_pct)))
    circumference = 314.16
    offset = circumference * (1.0 - (clamped / 100.0))
    sub_html = (
        f'<div class="cl-kpi-note" style="text-align:center;">{esc(subtitle)}</div>'
        if subtitle
        else ""
    )
    return (
        '<div class="cl-ring-wrap">'
        '<svg class="cl-ring-svg" viewBox="0 0 120 120" role="img" '
        f'aria-label="Career readiness {clamped:.0f} percent">'
        "<defs>"
        '<linearGradient id="clRingGrad" x1="0%" y1="0%" x2="100%" y2="100%">'
        '<stop offset="0%" stop-color="#9333EA"/>'
        '<stop offset="100%" stop-color="#4F25CD"/>'
        "</linearGradient>"
        "</defs>"
        '<circle cx="60" cy="60" r="50" fill="none" stroke="#EDE9FE" stroke-width="11"/>'
        f'<circle class="cl-ring-progress" cx="60" cy="60" r="50" fill="none" '
        f'stroke="url(#clRingGrad)" stroke-width="11" stroke-linecap="round" '
        f'stroke-dasharray="{circumference:.2f}" stroke-dashoffset="{offset:.2f}" '
        'transform="rotate(-90 60 60)"/>'
        f'<text x="60" y="57" text-anchor="middle" fill="#17143D" font-size="22" '
        f'font-weight="800">{clamped:.0f}%</text>'
        f'<text x="60" y="75" text-anchor="middle" fill="#64748B" font-size="9.5" '
        f'font-weight="600">{esc(status_label)}</text>'
        "</svg>"
        f"{sub_html}"
        "</div>"
    )


def build_skill_bar_list_html(items: Sequence[tuple[str, float]]) -> str:
    """Build horizontal animated lavender-purple skill coverage bars."""
    if not items:
        return (
            '<div class="cl-kpi-note">'
            "Upload a resume or add assessed skills to display category coverage bars."
            "</div>"
        )
    parts: list[str] = ['<div style="padding-top:0.25rem;">']
    for idx, (label, pct) in enumerate(items[:5]):
        clamped = max(0.0, min(100.0, float(pct)))
        delay = idx * 80
        parts.append(
            '<div class="cl-skill-row">'
            '<div class="cl-skill-row-head">'
            f"<span>{esc(label)}</span>"
            f'<span style="color:#4F25CD;">{clamped:.0f}%</span>'
            "</div>"
            '<div class="cl-progress-track">'
            f'<div class="cl-progress-fill" style="width:{clamped:.1f}%;'
            f'animation-delay:{delay}ms;"></div>'
            "</div></div>"
        )
    parts.append("</div>")
    return "".join(parts)


def build_top_matches_list_html(recs: Sequence[dict[str, Any]]) -> str:
    """Render compact Top Career Matches card list matching the SaaS reference."""
    if not recs:
        return (
            '<div class="cl-kpi-note">'
            "No career matches yet. Click Analyze Resume to generate ranked matches."
            "</div>"
        )
    rows: list[str] = []
    for rec in recs[:3]:
        title = esc(rec.get("occupation_title") or "IT Role")
        score = float(rec.get("overall_match_score") or 0.0)
        rows.append(
            '<div class="cl-match-row">'
            f'<span style="font-size:0.86rem;font-weight:700;color:#17143D;">{title}</span>'
            f'<span class="cl-badge cl-badge-cyan">{score:.0f}%</span>'
            "</div>"
        )
    return "".join(rows)


def build_recommendation_card_html(rec: dict[str, Any], rank: int) -> str:
    """Render an explainable occupation recommendation card with strict non-hiring framing."""
    title = esc(rec.get("occupation_title") or "IT Role")
    category = esc(rec.get("category_name") or "Software Development")
    domain = esc(rec.get("career_domain") or "")
    role_origin = str(rec.get("role_origin") or "official_occupation")
    origin_label = (
        "CareerLens Specialization"
        if role_origin == "careerlens_specialization"
        else "Official Occupation"
    )
    origin_cls = (
        "cl-badge-indigo"
        if role_origin == "careerlens_specialization"
        else "cl-badge-ref"
    )
    score = float(rec.get("overall_match_score") or 0.0)
    ess_cov = float(rec.get("essential_coverage") or 0.0) * 100.0
    opt_cov = float(rec.get("optional_coverage") or 0.0) * 100.0
    tfidf = float(rec.get("tfidf_similarity") or 0.0) * 100.0

    matched = rec.get("matched_skills") or []
    missing_ess = rec.get("missing_essential_skills") or []
    missing_preview = ", ".join(esc(item) for item in list(missing_ess)[:4])
    extra_missing = max(0, len(missing_ess) - 4)
    if missing_ess:
        gap_text = (
            f"Priority gaps ({len(missing_ess)} essential): {missing_preview}"
            + (f" (+{extra_missing} more)" if extra_missing > 0 else "")
        )
    else:
        gap_text = "No missing essential skills detected for this target profile."

    domain_badge = (
        f'<span class="cl-badge cl-badge-ref">{domain}</span> '
        if domain and domain != category
        else ""
    )

    return (
        '<article class="cl-card">'
        '<div class="cl-card-header">'
        f'<h3 class="cl-card-title">#{int(rank)} &middot; {title}</h3>'
        f'<span class="cl-score-pill">{score:.1f}% Alignment</span>'
        "</div>"
        f'<span class="cl-badge cl-badge-cyan">{category}</span> '
        f"{domain_badge}"
        f'<span class="cl-badge {origin_cls}">{origin_label}</span> '
        f'<span class="cl-badge cl-badge-ref">{len(matched)} matched skills</span>'
        '<div class="cl-subscore-row">'
        f"<span>Essential Coverage: <strong>{ess_cov:.0f}%</strong></span>"
        f"<span>Optional Coverage: <strong>{opt_cov:.0f}%</strong></span>"
        f"<span>Text Overlap: <strong>{tfidf:.0f}%</strong></span>"
        "</div>"
        f'<div class="cl-kpi-note">{gap_text}</div>'
        '<div class="cl-disclaimer">'
        "Alignment score summarizes resume skill overlap and description similarity &mdash; "
        "not a hiring probability."
        "</div>"
        "</article>"
    )


def format_internship_compensation_badge(vacancy: NormalizedVacancy) -> tuple[str, str]:
    """Return `(label, badge_css_class)` summarizing stipend status without fabricated values."""
    status = getattr(vacancy, "compensation_status", "not_disclosed") or "not_disclosed"
    monthly_inr = getattr(vacancy, "stipend_monthly_inr", None)
    comp_raw = str(getattr(vacancy, "compensation_raw_text", "") or "").strip()
    if status == "confirmed_paid":
        if monthly_inr and monthly_inr > 0:
            return f"Paid · INR {monthly_inr:,.0f}/mo", "cl-badge-emerald"
        if comp_raw:
            return f"Paid · {comp_raw[:42]}", "cl-badge-emerald"
        return "Confirmed Paid Stipend", "cl-badge-emerald"
    if status == "paid_undisclosed":
        return "Paid Stipend (Undisclosed)", "cl-badge-emerald"
    if status == "performance_based":
        return "Performance-Based Stipend", "cl-badge-amber"
    if status == "unpaid":
        return "Unpaid Internship", "cl-badge-ref"
    if status == "fee_required":
        return "Fee / Deposit Flagged", "cl-badge-amber"
    return "Stipend Not Disclosed", "cl-badge-ref"


def _build_internship_badges_html(vacancy: NormalizedVacancy) -> str:
    """Render stipend, batch/degree eligibility, duration, deadline, and safety verification chips."""
    is_intern = (
        getattr(vacancy, "employment_type", "") == "internship"
        or getattr(vacancy, "experience_tier", "") == "internship"
        or (getattr(vacancy, "compensation_status", "not_disclosed") != "not_disclosed")
    )
    parts: list[str] = []
    if is_intern:
        comp_lbl, comp_cls = format_internship_compensation_badge(vacancy)
        parts.append(f'<span class="cl-badge {comp_cls}">{esc(comp_lbl)}</span>')

        grad_years = getattr(vacancy, "eligible_grad_years", ()) or ()
        if grad_years:
            yrs = "/".join(str(y) for y in grad_years[:4])
            parts.append(f'<span class="cl-badge cl-badge-indigo">Batch {esc(yrs)}</span>')
        degs = getattr(vacancy, "eligible_degrees", ()) or ()
        if degs:
            parts.append(f'<span class="cl-badge cl-badge-ref">{esc(", ".join(degs[:3]))}</span>')
        min_cgpa = getattr(vacancy, "min_cgpa", None)
        if min_cgpa is not None:
            parts.append(f'<span class="cl-badge cl-badge-ref">CGPA &ge; {min_cgpa:.1f}</span>')
        duration_text = getattr(vacancy, "duration_text", None)
        if duration_text:
            parts.append(f'<span class="cl-badge cl-badge-ref">{esc(duration_text)}</span>')
        deadline = getattr(vacancy, "application_deadline", None)
        if deadline:
            parts.append(f'<span class="cl-badge cl-badge-ref">Apply by {esc(str(deadline)[:10])}</span>')

        safety = getattr(vacancy, "safety_status", "no_fee_unverified_portal")
        fee_st = getattr(vacancy, "fee_status", "unknown")
        if safety == "verified_official":
            parts.append('<span class="cl-badge cl-badge-emerald">Verified Official Source</span>')
        elif safety == "no_fee_unverified_portal":
            lbl = "Portal Listed · No Fee Reported" if fee_st == "confirmed_no_fee" else "Official/Portal · Fee Unknown"
            parts.append(f'<span class="cl-badge cl-badge-cyan">{esc(lbl)}</span>')
        elif safety in {"pending_admin_review", "blocked_fee_required"}:
            parts.append('<span class="cl-badge cl-badge-amber">Flagged for Safety Review</span>')

    if not parts:
        return ""
    return '<div style="display:flex;flex-wrap:wrap;gap:0.35rem;margin:0.35rem 0;">' + "".join(parts) + "</div>"


def format_verified_salary(vacancy: NormalizedVacancy) -> str:
    """Return INR salary range strictly when verified; suppress predicted/unverified figures."""
    if not vacancy.salary_verified or vacancy.salary_currency != "INR":
        return "Salary not verified / omitted"
    lo = vacancy.salary_min
    hi = vacancy.salary_max
    period = vacancy.salary_period or "annual"
    if lo is not None and hi is not None:
        return f"INR {lo:,.0f} - {hi:,.0f} ({period}, verified)"
    if lo is not None:
        return f"From INR {lo:,.0f} ({period}, verified)"
    if hi is not None:
        return f"Up to INR {hi:,.0f} ({period}, verified)"
    return "Salary not verified / omitted"


def build_vacancy_card_html(
    vacancy: NormalizedVacancy,
    *,
    matched_skills: Sequence[str] = (),
    missing_skills: Sequence[str] = (),
    freshness_label: str | None = None,
    match_score: float | None = None,
    eligibility_status: str | None = None,
) -> str:
    """Render an external job vacancy card with provenance, skill match, eligibility & apply links."""
    city_label = vacancy.city or vacancy.location_raw or "India"
    work_mode_disp = (
        "Remote"
        if vacancy.is_remote or vacancy.work_mode == "remote"
        else ("Hybrid" if vacancy.work_mode == "hybrid" else ("On-site" if vacancy.work_mode == "onsite" else "On-site / Hybrid"))
    )
    remote_cls = "cl-badge-emerald" if work_mode_disp == "Remote" else "cl-badge-ref"
    remote_badge = f'<span class="cl-badge {remote_cls}">{work_mode_disp}</span>'

    provider_badge = (
        f'<span class="cl-badge cl-badge-cyan">{esc(vacancy.provider_name.title())}</span>'
    )
    emp_badge = (
        f' <span class="cl-badge cl-badge-indigo">{esc(vacancy.employment_type.title())}</span>'
        if vacancy.employment_type and vacancy.employment_type != "unspecified"
        else ""
    )
    exp_label = ""
    if vacancy.experience_tier and vacancy.experience_tier != "unspecified":
        if not (
            vacancy.experience_tier == "internship"
            and vacancy.employment_type == "internship"
        ):
            exp_label = vacancy.experience_tier.title()
            if vacancy.experience_min_years is not None:
                exp_label += f" ({vacancy.experience_min_years:g}+ yrs)"
    elif vacancy.experience_min_years is not None:
        exp_label = f"{vacancy.experience_min_years:g}+ yrs exp"
    exp_badge = f' <span class="cl-badge cl-badge-ref">{esc(exp_label)}</span>' if exp_label else ""

    score_pill = (
        f' <span class="cl-score-pill">{float(match_score):.1f}% Job Match</span>'
        if match_score is not None
        else ""
    )
    elig_badge = ""
    if eligibility_status:
        if eligibility_status == "Meets published requirements":
            elig_cls = "cl-badge-emerald"
        elif eligibility_status == "Some requirements missing":
            elig_cls = "cl-badge-amber"
        else:
            elig_cls = "cl-badge-ref"
        elig_badge = f' <span class="cl-badge {elig_cls}">{esc(eligibility_status)}</span>'

    freshness_badge = (
        f' <span class="cl-badge cl-badge-ref">{esc(freshness_label)}</span>'
        if freshness_label
        else ""
    )
    internship_meta_html = _build_internship_badges_html(vacancy)
    salary_text = esc(format_verified_salary(vacancy))
    posted_part = f" &middot; Posted: {esc(vacancy.posted_at[:10])}" if vacancy.posted_at else ""
    snippet = esc((vacancy.description_snippet or "")[:240])
    if len(vacancy.description_snippet or "") > 240:
        snippet += "..."

    overlap_html = ""
    if vacancy.required_skills:
        req_pills = " ".join(
            f'<span class="cl-badge cl-badge-ref" style="margin-right:4px;">{esc(s)}</span>'
            for s in list(vacancy.required_skills)[:6]
        )
        overlap_html += f'<div style="margin-top:0.45rem;">Required skills: {req_pills}</div>'
    if matched_skills:
        pills = " ".join(
            f'<span class="cl-badge cl-badge-emerald" style="margin-right:4px;">{esc(s)}</span>'
            for s in list(matched_skills)[:6]
        )
        overlap_html += f'<div style="margin-top:0.35rem;">Your matched skills: {pills}</div>'
    if missing_skills:
        miss_pills = " ".join(
            f'<span class="cl-badge cl-badge-amber" style="margin-right:4px;">{esc(s)}</span>'
            for s in list(missing_skills)[:5]
        )
        overlap_html += (
            f'<div style="margin-top:0.35rem;">Missing skills: {miss_pills}</div>'
        )

    apply_target = (
        vacancy.apply_url
        if is_valid_http_url(getattr(vacancy, "apply_url", ""))
        else vacancy.redirect_url
    )
    apply_html = (
        f'<a class="cl-vacancy-link" href="{esc(apply_target)}" '
        'target="_blank" rel="noopener noreferrer"><strong>Apply Now &nearr;</strong></a>'
        if is_valid_http_url(apply_target)
        else '<span class="cl-disclaimer">External link unavailable</span>'
    )
    source_html = (
        f' &middot; <a class="cl-vacancy-link" href="{esc(vacancy.redirect_url)}" '
        'target="_blank" rel="noopener noreferrer">Original Posting</a>'
        if is_valid_http_url(vacancy.redirect_url) and apply_target != vacancy.redirect_url
        else ""
    )
    verified_note = (
        f' &middot; Checked: {esc(vacancy.last_verified_at[:16].replace("T", " "))} UTC'
        if vacancy.last_verified_at
        else ""
    )

    logo_html = build_company_logo_badge(vacancy.company_name, size_px=48)
    return (
        '<article class="cl-vacancy-card">'
        '<div class="cl-card-header">'
        '<div style="display:flex;align-items:center;gap:0.75rem;min-width:0;flex:1 1 260px;">'
        f"{logo_html}"
        '<div style="min-width:0;">'
        f'<h4 class="cl-card-title" style="margin:0;">{esc(vacancy.title)}</h4>'
        f'<div class="cl-vacancy-meta" style="margin-top:0.15rem;">{esc(vacancy.company_name)} &middot; {esc(city_label)} '
        f"&middot; {salary_text}{posted_part}</div>"
        "</div></div>"
        f"<div>{score_pill} {provider_badge} {remote_badge}{emp_badge}{exp_badge}{freshness_badge}</div></div>"
        f"{internship_meta_html}"
        f"{f'<div style=\"margin-bottom:0.35rem;\">{elig_badge}</div>' if elig_badge else ''}"
        f'<div class="cl-kpi-note">{snippet}</div>'
        f"{overlap_html}"
        f'<div style="margin-top:0.5rem;">{apply_html}{source_html}'
        f'<span class="cl-disclaimer">{verified_note}</span></div>'
        "</article>"
    )


def build_reference_dataset_badge_html(
    dataset: dict[str, Any] | None,
    counts: dict[str, int],
) -> str:
    """Render clear attribution badge distinguishing Reference Taxonomy from live job feeds."""
    if not dataset:
        return (
            '<div class="cl-disclaimer">'
            '<span class="cl-badge cl-badge-amber">No active taxonomy dataset</span> '
            "Run dataset ingestion to activate reference India IT roles."
            "</div>"
        )
    name = esc(dataset.get("dataset_name"))
    ver = esc(dataset.get("version_tag"))
    lic = esc(dataset.get("license_name"))
    occ_n = int(counts.get("occupations", 0))
    skill_n = int(counts.get("skills", 0))
    cat_n = int(counts.get("categories", 0))
    return (
        '<div class="cl-card" style="padding:0.8rem 1rem;">'
        '<span class="cl-badge cl-badge-ref">Reference Taxonomy (Not Job Listings)</span> '
        f'<strong style="margin-left:0.4rem;">{name} ({ver})</strong>'
        f'<div class="cl-disclaimer">{occ_n} active India IT occupations &middot; '
        f"{skill_n} standardized skills &middot; {cat_n} strict IT categories &middot; "
        f"License: {lic}</div>"
        "</div>"
    )


def render_hero(title: str, subtitle: str, badge_text: str | None = None) -> None:
    """Display hero header card in Streamlit."""
    st.markdown(build_hero_html(title, subtitle, badge_text=badge_text), unsafe_allow_html=True)


def render_kpi_grid(cards: Sequence[KpiCardSpec]) -> None:
    """Display responsive KPI metric cards in Streamlit."""
    st.markdown(build_kpi_grid_html(cards), unsafe_allow_html=True)


def build_careerlens_logo_svg(size: int = 44) -> str:
    """Return reference-accurate CareerLens AI ribbon-C and growth-arrow SVG logo."""
    px = int(size)
    return (
        f'<svg width="{px}" height="{px}" viewBox="0 0 120 120" fill="none" '
        'role="img" aria-label="CareerLens AI logo" xmlns="http://www.w3.org/2000/svg">'
        "<defs>"
        '<linearGradient id="clMarkBase" x1="36" y1="86" x2="95" y2="82" gradientUnits="userSpaceOnUse">'
        '<stop offset="0%" stop-color="#4B20C4"/><stop offset="0.45" stop-color="#7636F2"/>'
        '<stop offset="100%" stop-color="#A16EFF"/></linearGradient>'
        '<linearGradient id="clMarkFold" x1="20" y1="18" x2="66" y2="96" gradientUnits="userSpaceOnUse">'
        '<stop offset="0%" stop-color="#A362FF"/><stop offset="0.55" stop-color="#7130F0"/>'
        '<stop offset="100%" stop-color="#3C13AA"/></linearGradient>'
        '<linearGradient id="clMarkArrow" x1="72" y1="43" x2="103" y2="62" gradientUnits="userSpaceOnUse">'
        '<stop offset="0%" stop-color="#6A2CE8"/><stop offset="100%" stop-color="#4819B8"/>'
        "</linearGradient>"
        '<clipPath id="clMarkClip">'
        '<path d="M90.8 32.8C83.5 23.1 72 17 59 17C36.9 17 19 34.9 19 57C19 79.1 36.9 97 59 97'
        "C71.5 97 82.8 91.2 90.2 82.1C91.7 80.2 91.4 77.5 89.6 75.9L83.2 70.3"
        "C81.5 68.8 78.9 69.1 77.4 70.8C72.9 75.8 66.3 79 59 79C46.8 79 37 69.2 37 57"
        "C37 44.8 46.8 35 59 35C66.6 35 73.3 38.4 77.7 43.7C79.3 45.6 82.1 45.8 84 44.1"
        'L90.2 38.6C92.1 37 92.3 34.7 90.8 32.8Z"/></clipPath></defs>'
        '<g clip-path="url(#clMarkClip)">'
        '<rect x="16" y="14" width="80" height="86" fill="url(#clMarkBase)"/>'
        '<path d="M16 14H94V50H46C34 50 32 66 44 80C52 89 62 94.5 76 99H16V14Z" fill="url(#clMarkFold)"/>'
        "</g>"
        '<path d="M76.5 47.4L99.4 41.4C102.4 40.6 105.1 43.3 104.2 46.3L97.3 68.9'
        "C96.3 71.9 92.3 72.5 90.7 69.7L85.7 61C85 59.8 84 58.8 82.8 58.1L75.7 54.1"
        'C72.9 52.5 73.5 48.2 76.5 47.4Z" fill="url(#clMarkArrow)"/>'
        "</svg>"
    )


def build_skeleton_cards_html(count: int = 4) -> str:
    """Return lightweight static shimmer skeleton cards (never contains private user data)."""
    n = max(1, min(int(count), 6))
    items = "".join(
        '<div style="background:linear-gradient(90deg,#f3f0ff 25%,#ebe5ff 50%,#f3f0ff 75%);'
        'border:1px solid #e5e0f3;border-radius:14px;padding:1rem;min-height:74px;">'
        '<div style="height:10px;width:48%;border-radius:6px;background:#dfd6fb;margin-bottom:10px;"></div>'
        '<div style="height:18px;width:62%;border-radius:6px;background:#d2c5f9;"></div>'
        "</div>"
        for _ in range(n)
    )
    return (
        f'<div class="cl-skeleton-grid" role="status" aria-label="Loading section" '
        f'style="display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));'
        f'gap:0.85rem;margin:0.5rem 0 0.9rem 0;">{items}</div>'
    )


def render_lazy_tabs(
    options: Sequence[str],
    *,
    key: str,
    default: str | None = None,
    format_func: Any | None = None,
    label: str = "Section",
) -> str:
    """Render a native Streamlit segmented control so only the active tab executes."""
    opts = list(options)
    if not opts:
        raise ValueError("render_lazy_tabs requires at least one option.")
    fallback = default if (default in opts) else opts[0]
    kwargs: dict[str, Any] = {
        "options": opts,
        "default": fallback,
        "key": key,
        "label_visibility": "collapsed",
    }
    if format_func is not None:
        kwargs["format_func"] = format_func
    selected = st.segmented_control(label, **kwargs)
    return selected if selected in opts else fallback


def build_inline_loader_html(label: str, *, compact: bool = False) -> str:
    """Return a lightweight CareerLens-branded inline indeterminate loader pill."""
    compact_cls = " cl-inline-loader--compact" if compact else ""
    safe_label = esc(label)
    return (
        f'<div class="cl-inline-loader{compact_cls}" role="status" aria-live="polite">'
        '<span class="cl-inline-loader-mark" aria-hidden="true">'
        f"{build_careerlens_logo_svg(20 if compact else 24)}"
        "</span>"
        '<div class="cl-inline-loader-body">'
        f'<span class="cl-inline-loader-text">{safe_label}</span>'
        '<div class="cl-inline-loader-track"><div class="cl-inline-loader-bar"></div></div>'
        "</div>"
        "</div>"
    )


def build_wifi_loader_html(*, element_id: str | None = "wifi-loader") -> str:
    """Return the exact Uiverse.io WiFi loader HTML markup.

    From Uiverse.io by mobinkakei -
    https://uiverse.io/mobinkakei/pink-deer-76
    MIT License, Copyright (c) mobinkakei (Mobeen)
    """
    id_attr = f' id="{esc(element_id)}"' if element_id else ""
    return (
        f'<div{id_attr} class="cl-wifi-loader">'
        '<svg class="circle-outer" viewBox="0 0 86 86" aria-hidden="true">'
        '<circle class="back" cx="43" cy="43" r="40"></circle>'
        '<circle class="front" cx="43" cy="43" r="40"></circle>'
        '<circle class="new" cx="43" cy="43" r="40"></circle>'
        "</svg>"
        '<svg class="circle-middle" viewBox="0 0 60 60" aria-hidden="true">'
        '<circle class="back" cx="30" cy="30" r="27"></circle>'
        '<circle class="front" cx="30" cy="30" r="27"></circle>'
        "</svg>"
        '<svg class="circle-inner" viewBox="0 0 34 34" aria-hidden="true">'
        '<circle class="back" cx="17" cy="17" r="14"></circle>'
        '<circle class="front" cx="17" cy="17" r="14"></circle>'
        "</svg>"
        '<div class="text" data-text="Searching"></div>'
        "</div>"
    )


def build_wifi_loader_overlay_html(
    *,
    overlay_id: str | None = None,
    server_managed: bool = False,
    fade_once: bool = False,
    hidden: bool = False,
    loader_id: str | None = "wifi-loader",
    label: str | None = None,
) -> str:
    """Wrap the animated loader in a crisp centered card overlay without page blur."""
    classes = ["cl-wifi-overlay"]
    if server_managed:
        classes.append("cl-wifi-server-overlay")
    if fade_once:
        classes.append("cl-wifi-boot-once")
    id_attr = f' id="{esc(overlay_id)}"' if overlay_id else ""
    hidden_attr = " hidden" if hidden else ""
    clean_label = " ".join(str(label or "").split()).strip()
    aria_label = clean_label or "Searching"
    aria_hidden = ' aria-hidden="true"' if fade_once or hidden else ""
    card_classes = "cl-wifi-card has-label" if clean_label else "cl-wifi-card"
    label_html = f'<div class="cl-wifi-card-label">{esc(clean_label)}</div>' if clean_label else ""
    return (
        f'<div{id_attr} class="{" ".join(classes)}" role="status" '
        f'aria-live="polite" aria-label="{esc(aria_label)}"{aria_hidden}{hidden_attr}>'
        f'<div class="{card_classes}">'
        f"{build_wifi_loader_html(element_id=loader_id)}"
        f"{label_html}"
        "</div>"
        "</div>"
    )


@contextmanager
def wifi_loading_overlay(label: str | None = None) -> Iterator[None]:
    """Render the centered animated loader during async work and always clear on exit/error."""
    holder = st.empty()
    holder.markdown(
        build_wifi_loader_overlay_html(server_managed=True, loader_id=None, label=label),
        unsafe_allow_html=True,
    )
    try:
        yield
    finally:
        holder.empty()


def render_dashboard_boot_splash() -> None:
    """Render a one-time non-blocking WiFi loader crossfade for pre-authenticated entry."""
    st.markdown(
        build_wifi_loader_overlay_html(fade_once=True, loader_id=None),
        unsafe_allow_html=True,
    )


def build_post_login_brand_reveal_html() -> str:
    """Render Jitter-timed white abstract logo zoom + 'CareerLens AI' reveal on brand gradient."""
    arc_d = (
        "M86 20 H118 Q125 20 125 27 "
        "A98 98 0 0 1 27 125 "
        "Q20 125 20 118 V86 "
        "Q20 79 27 79 "
        "A52 52 0 0 0 79 27 "
        "Q79 20 86 20 Z"
    )
    svg_logo = (
        '<svg class="cl-pl-logo-svg" viewBox="0 0 200 200" fill="none" '
        'xmlns="http://www.w3.org/2000/svg" aria-hidden="true">'
        f'<path d="{arc_d}" fill="#FFFFFF"/>'
        f'<path d="{arc_d}" fill="#FFFFFF" transform="rotate(180 100 100)"/>'
        "</svg>"
    )
    return (
        '<div id="cl-post-login-brand-reveal" class="cl-post-login-reveal" '
        'role="status" aria-live="polite" aria-label="CareerLens AI workspace opening">'
        '<div class="cl-pl-bg-orb cl-pl-bg-orb-a" aria-hidden="true"></div>'
        '<div class="cl-pl-bg-orb cl-pl-bg-orb-b" aria-hidden="true"></div>'
        '<div class="cl-pl-stage">'
        f'<div class="cl-pl-logo-wrap">{svg_logo}</div>'
        '<div class="cl-pl-wordmark">CareerLens AI</div>'
        "</div>"
        "</div>"
    )


def render_post_login_brand_reveal() -> None:
    """Mount full-viewport post-login brand reveal onto parent body transitioning to dashboard."""
    reveal_json = json.dumps(build_post_login_brand_reveal_html()).replace("</", "<\\/")
    components.html(
        f"""
        <script>
        (function () {{
          try {{
            var pdoc = window.parent && window.parent.document;
            if (!pdoc || !pdoc.body) return;
            var prev = pdoc.getElementById("cl-post-login-brand-reveal");
            if (prev) prev.remove();
            var wifiOv = pdoc.getElementById("cl-global-wifi-overlay");
            if (wifiOv) wifiOv.hidden = true;
            pdoc.documentElement.removeAttribute("data-cl-loading");

            var wrap = pdoc.createElement("div");
            wrap.innerHTML = {reveal_json};
            var el = wrap.firstElementChild;
            if (!el) return;
            pdoc.body.appendChild(el);

            var cleanDone = false;
            function cleanup() {{
              if (cleanDone) return;
              cleanDone = true;
              if (el && el.parentNode) el.remove();
            }}
            el.addEventListener("animationend", function (ev) {{
              if (ev.target === el) cleanup();
            }});
            var reduced = false;
            try {{
              reduced = Boolean(
                window.parent.matchMedia &&
                window.parent.matchMedia("(prefers-reduced-motion: reduce)").matches
              );
            }} catch (_m) {{}}
            window.parent.setTimeout(cleanup, reduced ? 1050 : 3050);
          }} catch (_err) {{}}
        }})();
        </script>
        """,
        height=0,
    )


def build_illustrated_empty_state_html(
    title: str,
    body: str,
    *,
    image_uri: str | None = None,
    badge: str | None = None,
) -> str:
    """Render clean lavender-themed empty state reusing existing 3D assets when provided."""
    img_part = (
        f'<img class="cl-empty-box-img" src="{image_uri}" alt="" />' if image_uri else ""
    )
    badge_part = (
        f'<div class="cl-badge cl-badge-cyan" style="margin-bottom:0.35rem;">{esc(badge)}</div>'
        if badge
        else ""
    )
    return (
        '<div class="cl-empty-box">'
        f"{img_part}"
        "<div>"
        f"{badge_part}"
        f'<div class="cl-card-title" style="margin-bottom:0.25rem;">{esc(title)}</div>'
        f'<div class="cl-kpi-note">{esc(body)}</div>'
        "</div>"
        "</div>"
    )


def build_resume_completeness_svg(score_pct: float) -> str:
    """Render circular XX / 100 resume completeness gauge matching reference styling."""
    clamped = max(0.0, min(100.0, float(score_pct)))
    circumference = 314.16
    offset = circumference * (1.0 - (clamped / 100.0))
    return (
        '<div class="cl-res-ring-box">'
        '<svg class="cl-res-ring-svg" viewBox="0 0 120 120" role="img" '
        f'aria-label="Resume completeness {clamped:.0f} out of 100">'
        "<defs>"
        '<linearGradient id="clResumeRingGrad" x1="0%" y1="0%" x2="100%" y2="100%">'
        '<stop offset="0%" stop-color="#A855F7"/>'
        '<stop offset="55%" stop-color="#7C3AED"/>'
        '<stop offset="100%" stop-color="#5B21B6"/>'
        "</linearGradient>"
        "</defs>"
        '<circle cx="60" cy="60" r="50" fill="none" stroke="#ECE8FB" stroke-width="11"/>'
        f'<circle class="cl-ring-progress" cx="60" cy="60" r="50" fill="none" '
        f'stroke="url(#clResumeRingGrad)" stroke-width="11" stroke-linecap="round" '
        f'stroke-dasharray="{circumference:.2f}" stroke-dashoffset="{offset:.2f}" '
        'transform="rotate(-90 60 60)"/>'
        f'<text x="60" y="59" text-anchor="middle" fill="#17143D" font-size="27" '
        f'font-weight="800">{clamped:.0f}</text>'
        '<text x="60" y="79" text-anchor="middle" fill="#6B7280" font-size="11.5" '
        'font-weight="600">/ 100</text>'
        "</svg>"
        "</div>"
    )
