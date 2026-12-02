"""HTML-escaped dark-navy UI components, KPI cards, and safe vacancy/recommendation renderers."""

from __future__ import annotations

import base64
import html
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import streamlit as st

from careerlens.providers.base import NormalizedVacancy, is_valid_http_url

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


def inject_global_styles(css_path: Path) -> None:
    """Load and inject modular stylesheet safely into the current Streamlit page."""
    if not css_path.is_file():
        return
    css_text = css_path.read_text(encoding="utf-8")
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

    return (
        '<article class="cl-card">'
        '<div class="cl-card-header">'
        f'<h3 class="cl-card-title">#{int(rank)} &middot; {title}</h3>'
        f'<span class="cl-score-pill">{score:.1f}% Alignment</span>'
        "</div>"
        f'<span class="cl-badge cl-badge-cyan">{category}</span> '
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
) -> str:
    """Render an external job vacancy card with provenance, skill overlap, and salary gate."""
    city_label = vacancy.city or vacancy.location_raw or "India"
    remote_badge = (
        '<span class="cl-badge cl-badge-emerald">Remote</span>'
        if vacancy.is_remote
        else '<span class="cl-badge cl-badge-ref">On-site / Hybrid</span>'
    )
    provider_badge = (
        f'<span class="cl-badge cl-badge-cyan">{esc(vacancy.provider_name.title())}</span>'
    )
    geo_badge = (
        '<span class="cl-badge cl-badge-amber">International Remote</span>'
        if vacancy.provider_name == "remotive" and vacancy.country.lower() != "india"
        else '<span class="cl-badge cl-badge-ref">India IT Listing</span>'
    )
    freshness_badge = (
        f' <span class="cl-badge cl-badge-ref">{esc(freshness_label)}</span>'
        if freshness_label
        else ""
    )
    salary_text = esc(format_verified_salary(vacancy))
    snippet = esc((vacancy.description_snippet or "")[:220])
    if len(vacancy.description_snippet or "") > 220:
        snippet += "..."

    overlap_html = ""
    if matched_skills:
        pills = " ".join(
            f'<span class="cl-badge cl-badge-emerald" style="margin-right:4px;">{esc(s)}</span>'
            for s in list(matched_skills)[:6]
        )
        overlap_html = f'<div style="margin-top:0.45rem;">Your matched skills: {pills}</div>'
    if missing_skills:
        miss_pills = " ".join(
            f'<span class="cl-badge cl-badge-amber" style="margin-right:4px;">{esc(s)}</span>'
            for s in list(missing_skills)[:5]
        )
        overlap_html += (
            f'<div style="margin-top:0.35rem;">Listing gaps to learn: {miss_pills}</div>'
        )

    link_html = (
        f'<a class="cl-vacancy-link" href="{esc(vacancy.redirect_url)}" '
        'target="_blank" rel="noopener noreferrer">Open external listing &nearr;</a>'
        if is_valid_http_url(vacancy.redirect_url)
        else '<span class="cl-disclaimer">External link unavailable</span>'
    )

    return (
        '<article class="cl-vacancy-card">'
        f'<div class="cl-card-header"><h4 class="cl-card-title">{esc(vacancy.title)}</h4>'
        f"<div>{provider_badge} {geo_badge} {remote_badge}{freshness_badge}</div></div>"
        f'<div class="cl-vacancy-meta">{esc(vacancy.company_name)} &middot; {esc(city_label)} '
        f"&middot; {salary_text}</div>"
        f'<div class="cl-kpi-note">{snippet}</div>'
        f"{overlap_html}"
        f'<div style="margin-top:0.5rem;">{link_html}</div>'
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
    """Return CareerLens AI crescent-and-star purple logo matching login branding."""
    return (
        f'<svg width="{int(size)}" height="{int(size)}" viewBox="0 0 48 48" '
        'role="img" aria-label="CareerLens AI logo" xmlns="http://www.w3.org/2000/svg">'
        '<defs><linearGradient id="cl-logo-grad" x1="6" y1="6" x2="42" y2="42" '
        'gradientUnits="userSpaceOnUse">'
        '<stop stop-color="#9B6BFF"/><stop offset="0.55" stop-color="#6F42F6"/>'
        '<stop offset="1" stop-color="#4C2DE0"/></linearGradient></defs>'
        '<path d="M34.6 31.8C32 36.2 27.1 39.2 21.5 39.2C13.2 39.2 6.5 32.5 6.5 24.2'
        "C6.5 15.9 13.2 9.2 21.5 9.2C24.8 9.2 27.9 10.3 30.4 12.1C26.7 11.4 22.8 12.3 "
        "19.7 14.9C15.1 18.8 14.5 25.8 18.4 30.4C22.2 34.9 29.2 35.6 33.8 31.7"
        'C34.1 31.7 34.4 31.7 34.6 31.8Z" fill="url(#cl-logo-grad)"/>'
        '<path d="M35.5 7.5L37.4 13.1L43 15L37.4 16.9L35.5 22.5L33.6 16.9L28 15L33.6 13.1'
        'L35.5 7.5Z" fill="url(#cl-logo-grad)"/>'
        "</svg>"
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
