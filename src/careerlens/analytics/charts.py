"""Dark-navy themed Plotly figure builders with strict verified-data and empty-state guards."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from typing import Any

import plotly.graph_objects as go

from careerlens.constants import INDIA_CITY_COORDINATES
from careerlens.providers.base import NormalizedVacancy

_BG_PAPER = "rgba(0,0,0,0)"
_BG_PLOT = "#FAF8FF"
_GRID_COLOR = "#E5E0F3"
_TEXT_COLOR = "#17143D"
_CYAN = "#7C3AED"
_TEAL = "#9333EA"
_EMERALD = "#10B981"
_AMBER = "#F59E0B"
_SLATE = "#64748B"


def _truncate_label(label: str, max_len: int = 28) -> str:
    cleaned = " ".join(str(label).split())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 3].rstrip() + "..."


def _apply_dark_layout(
    fig: go.Figure,
    *,
    title: str,
    xaxis_title: str,
    yaxis_title: str,
    height: int = 380,
) -> go.Figure:
    fig.update_layout(
        title=dict(text=title, font=dict(size=15, color=_TEXT_COLOR), y=0.96),
        paper_bgcolor=_BG_PAPER,
        plot_bgcolor=_BG_PLOT,
        font=dict(color=_TEXT_COLOR, size=12),
        xaxis=dict(
            title=xaxis_title,
            gridcolor=_GRID_COLOR,
            zerolinecolor=_GRID_COLOR,
            automargin=True,
        ),
        yaxis=dict(
            title=yaxis_title,
            gridcolor=_GRID_COLOR,
            zerolinecolor=_GRID_COLOR,
            automargin=True,
        ),
        margin=dict(l=16, r=20, t=54, b=76),
        height=height,
        legend=dict(
            orientation="h",
            yanchor="top",
            y=-0.24,
            xanchor="center",
            x=0.5,
            bgcolor="rgba(0,0,0,0)",
        ),
    )
    return fig


def build_skill_gap_comparison_figure(
    recommendations: Sequence[dict[str, Any]],
    *,
    top_k: int = 8,
) -> go.Figure | None:
    """Build grouped horizontal stacked bar comparing matched vs. missing skills per match."""
    rows = list(recommendations)[: max(1, int(top_k))]
    if not rows:
        return None

    labels = [_truncate_label(str(r.get("occupation_title") or "Role")) for r in rows][::-1]
    full_names = [str(r.get("occupation_title") or "Role") for r in rows][::-1]

    matched_ess: list[int] = []
    missing_ess: list[int] = []
    matched_opt: list[int] = []
    missing_opt: list[int] = []

    for r in rows[::-1]:
        expl = r.get("explanation") or {}
        m_ess = len(expl.get("matched_essential") or [])
        m_opt = len(expl.get("matched_optional") or [])
        if m_ess == 0 and m_opt == 0 and r.get("matched_skills"):
            m_ess = len(r.get("matched_skills") or [])
        matched_ess.append(m_ess)
        missing_ess.append(len(r.get("missing_essential_skills") or []))
        matched_opt.append(m_opt)
        missing_opt.append(len(r.get("missing_optional_skills") or []))

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            name="Matched Essential",
            y=labels,
            x=matched_ess,
            orientation="h",
            marker_color=_EMERALD,
            customdata=full_names,
            hovertemplate="%{customdata}<br>Matched Essential: %{x} skills<extra></extra>",
        )
    )
    fig.add_trace(
        go.Bar(
            name="Missing Essential",
            y=labels,
            x=missing_ess,
            orientation="h",
            marker_color=_AMBER,
            customdata=full_names,
            hovertemplate="%{customdata}<br>Missing Essential: %{x} skills<extra></extra>",
        )
    )
    fig.add_trace(
        go.Bar(
            name="Matched Optional",
            y=labels,
            x=matched_opt,
            orientation="h",
            marker_color=_CYAN,
            customdata=full_names,
            hovertemplate="%{customdata}<br>Matched Optional: %{x} skills<extra></extra>",
        )
    )
    fig.add_trace(
        go.Bar(
            name="Missing Optional",
            y=labels,
            x=missing_opt,
            orientation="h",
            marker_color=_SLATE,
            customdata=full_names,
            hovertemplate="%{customdata}<br>Missing Optional: %{x} skills<extra></extra>",
        )
    )
    fig.update_layout(barmode="stack")
    return _apply_dark_layout(
        fig,
        title="Matched vs. Missing Skill Counts Across Top Matches",
        xaxis_title="Skill Count",
        yaxis_title="Target IT Role",
        height=max(320, 48 * len(rows) + 120),
    )


def build_score_decomposition_figure(
    recommendations: Sequence[dict[str, Any]],
    *,
    top_k: int = 8,
) -> go.Figure | None:
    """Build stacked horizontal bar decomposing alignment score (0-100) into 3 factors."""
    rows = list(recommendations)[: max(1, int(top_k))]
    if not rows:
        return None

    rev = list(reversed(rows))
    labels = [_truncate_label(str(r.get("occupation_title") or "Role")) for r in rev]
    full_names = [str(r.get("occupation_title") or "Role") for r in rev]

    ess_pts: list[float] = []
    opt_pts: list[float] = []
    tfidf_pts: list[float] = []
    for r in rev:
        bd = (r.get("explanation") or {}).get("score_breakdown") or {}
        ess_val = bd.get("essential_component")
        opt_val = bd.get("optional_component")
        tf_val = bd.get("tfidf_component")
        ess_pts.append(
            float(ess_val if ess_val is not None else float(r["essential_coverage"]) * 55.0)
        )
        opt_pts.append(
            float(opt_val if opt_val is not None else float(r["optional_coverage"]) * 20.0)
        )
        tfidf_pts.append(
            float(tf_val if tf_val is not None else float(r["tfidf_similarity"]) * 25.0)
        )

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            name="Essential Skills (55%)",
            y=labels,
            x=ess_pts,
            orientation="h",
            marker_color=_EMERALD,
            customdata=full_names,
            hovertemplate="%{customdata}<br>Essential contribution: %{x:.1f} pts<extra></extra>",
        )
    )
    fig.add_trace(
        go.Bar(
            name="Optional Skills (20%)",
            y=labels,
            x=opt_pts,
            orientation="h",
            marker_color=_CYAN,
            customdata=full_names,
            hovertemplate="%{customdata}<br>Optional contribution: %{x:.1f} pts<extra></extra>",
        )
    )
    fig.add_trace(
        go.Bar(
            name="TF-IDF Text Overlap (25%)",
            y=labels,
            x=tfidf_pts,
            orientation="h",
            marker_color=_TEAL,
            customdata=full_names,
            hovertemplate="%{customdata}<br>TF-IDF contribution: %{x:.1f} pts<extra></extra>",
        )
    )
    fig.update_layout(barmode="stack", xaxis_range=[0, 100])
    return _apply_dark_layout(
        fig,
        title="Explainable Alignment Score Decomposition (Points out of 100)",
        xaxis_title="Weighted Alignment Points (0-100)",
        yaxis_title="Target IT Role",
        height=max(320, 48 * len(rows) + 120),
    )


def build_category_distribution_figure(
    occupations: Sequence[dict[str, Any]],
) -> go.Figure | None:
    """Plot active reference IT occupations count per strict India IT category."""
    if not occupations:
        return None
    counts = Counter(str(occ.get("category_name") or "Other") for occ in occupations)
    ordered = sorted(counts.items(), key=lambda kv: (kv[1], kv[0]))
    cats = [_truncate_label(k, 26) for k, _ in ordered]
    full_cats = [k for k, _ in ordered]
    vals = [v for _, v in ordered]

    fig = go.Figure(
        data=[
            go.Bar(
                y=cats,
                x=vals,
                orientation="h",
                marker_color=_CYAN,
                customdata=full_cats,
                hovertemplate="%{customdata}: %{x} reference IT occupations<extra></extra>",
            )
        ]
    )
    return _apply_dark_layout(
        fig,
        title="Active Reference IT Occupations by Category (Taxonomy Only)",
        xaxis_title="Number of Reference IT Occupations",
        yaxis_title="India IT Category",
        height=max(360, 26 * len(ordered) + 110),
    )


def build_vacancy_city_distribution_figure(
    by_city: Sequence[dict[str, Any]],
) -> go.Figure | None:
    """Plot cached live vacancy counts by Indian hub / remote status."""
    if not by_city:
        return None
    rows = list(reversed(list(by_city)[:12]))
    cities = [_truncate_label(str(r.get("city") or "India"), 24) for r in rows]
    full_cities = [str(r.get("city") or "India") for r in rows]
    counts = [int(r.get("vacancy_count") or 0) for r in rows]

    fig = go.Figure(
        data=[
            go.Bar(
                y=cities,
                x=counts,
                orientation="h",
                marker_color=_TEAL,
                customdata=full_cities,
                hovertemplate="%{customdata}: %{x} active cached vacancies<extra></extra>",
            )
        ]
    )
    return _apply_dark_layout(
        fig,
        title="Active Cached Indian IT Vacancies by City / Hub",
        xaxis_title="Vacancy Count",
        yaxis_title="Location",
        height=max(300, 32 * len(rows) + 110),
    )


def build_verified_salary_range_figure(
    vacancies: Sequence[NormalizedVacancy],
) -> go.Figure | None:
    """Plot ONLY verified annual INR salary midpoints/ranges; return None when absent."""
    verified = [
        v
        for v in vacancies
        if v.salary_verified
        and v.salary_currency == "INR"
        and v.salary_period == "annual"
        and (v.salary_min is not None or v.salary_max is not None)
    ][:12]
    if not verified:
        return None

    labels = [
        _truncate_label(f"{v.title} ({v.city or 'India'})", 32) for v in reversed(verified)
    ]
    mins = [
        float(v.salary_min if v.salary_min is not None else v.salary_max or 0.0) / 100000.0
        for v in reversed(verified)
    ]
    maxs = [
        float(v.salary_max if v.salary_max is not None else v.salary_min or 0.0) / 100000.0
        for v in reversed(verified)
    ]

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            name="Verified Min (LPA)",
            y=labels,
            x=mins,
            orientation="h",
            marker_color=_CYAN,
            hovertemplate="%{y}<br>Verified Min: INR %{x:.2f} LPA<extra></extra>",
        )
    )
    fig.add_trace(
        go.Bar(
            name="Verified Max (LPA)",
            y=labels,
            x=maxs,
            orientation="h",
            marker_color=_EMERALD,
            hovertemplate="%{y}<br>Verified Max: INR %{x:.2f} LPA<extra></extra>",
        )
    )
    fig.update_layout(barmode="group")
    return _apply_dark_layout(
        fig,
        title="Verified Annual INR Compensation Ranges (LPA)",
        xaxis_title="Annual Compensation (INR Lakhs / LPA)",
        yaxis_title="Verified Vacancy",
        height=max(300, 42 * len(verified) + 110),
    )


def build_career_readiness_gauge_figure(score: float, target_role: str) -> go.Figure:
    """Build circular Career Readiness indicator (0-100, distinct from hiring probability)."""
    val = max(0.0, min(100.0, float(score)))
    fig = go.Figure(
        go.Indicator(
            mode="gauge+number",
            value=val,
            number={"suffix": "/100", "font": {"size": 30, "color": _TEXT_COLOR}},
            title={
                "text": f"Career Readiness — {_truncate_label(target_role, 32)}",
                "font": {"size": 14, "color": _TEXT_COLOR},
            },
            gauge={
                "axis": {"range": [0, 100], "tickwidth": 1, "tickcolor": _SLATE},
                "bar": {"color": "#6755E7"},
                "bgcolor": "#F0EFFF",
                "borderwidth": 1,
                "bordercolor": "#DCE4EF",
                "steps": [
                    {"range": [0, 40], "color": "#FEE2E2"},
                    {"range": [40, 70], "color": "#FEF3C7"},
                    {"range": [70, 100], "color": "#DCFCE7"},
                ],
            },
        )
    )
    fig.update_layout(
        paper_bgcolor=_BG_PAPER,
        font=dict(color=_TEXT_COLOR),
        margin=dict(l=20, r=20, t=54, b=16),
        height=275,
    )
    return fig


def build_skill_category_radar_figure(
    detected_by_cat: dict[str, int],
    required_by_cat: dict[str, int],
) -> go.Figure | None:
    """Build Plotly Radar chart comparing user skill coverage vs target role categories."""
    cats = sorted(set(detected_by_cat.keys()) | set(required_by_cat.keys()))
    if len(cats) < 3:
        return None
    det_vals = [int(detected_by_cat.get(c, 0)) for c in cats]
    req_vals = [int(required_by_cat.get(c, 0)) for c in cats]
    if sum(det_vals) == 0 and sum(req_vals) == 0:
        return None

    short_cats = [_truncate_label(c, 16) for c in cats]
    fig = go.Figure()
    fig.add_trace(
        go.Scatterpolar(
            r=[*req_vals, req_vals[0]],
            theta=[*short_cats, short_cats[0]],
            fill="toself",
            name="Target Role Skills",
            line=dict(color="#2563EB"),
            fillcolor="rgba(37,99,235,0.14)",
        )
    )
    fig.add_trace(
        go.Scatterpolar(
            r=[*det_vals, det_vals[0]],
            theta=[*short_cats, short_cats[0]],
            fill="toself",
            name="Your Skills",
            line=dict(color="#6755E7"),
            fillcolor="rgba(103,85,231,0.24)",
        )
    )
    fig.update_layout(
        title=dict(text="Skill Category Alignment Radar", font=dict(size=15, color=_TEXT_COLOR)),
        paper_bgcolor=_BG_PAPER,
        polar=dict(
            bgcolor="#F8FAFC",
            radialaxis=dict(visible=True, gridcolor=_GRID_COLOR),
            angularaxis=dict(gridcolor=_GRID_COLOR),
        ),
        font=dict(color=_TEXT_COLOR, size=11),
        margin=dict(l=68, r=72, t=54, b=34),
        height=370,
        legend=dict(orientation="h", yanchor="bottom", y=-0.22, xanchor="center", x=0.5),
    )
    return fig


def build_market_demand_skills_figure(skill_counts: Sequence[tuple[str, int]]) -> go.Figure | None:
    """Plot top requested skills observed in live/cached IT vacancies."""
    if not skill_counts:
        return None
    items = list(skill_counts)[:12][::-1]
    labels = [_truncate_label(k, 28) for k, _ in items]
    vals = [int(v) for _, v in items]
    fig = go.Figure(
        go.Bar(
            x=vals,
            y=labels,
            orientation="h",
            marker_color="#6755E7",
            hovertemplate="%{y}: %{x} listing(s)<extra></extra>",
        )
    )
    return _apply_dark_layout(
        fig,
        title="Most Requested Skills in Available Job Listings",
        xaxis_title="Vacancy Mentions",
        yaxis_title="IT Skill",
        height=max(300, 32 * len(items) + 100),
    )


def build_work_mode_pie_figure(vacancies: Sequence[NormalizedVacancy]) -> go.Figure | None:
    """Plot Remote vs Onsite/Hybrid breakdown strictly from stored genuine vacancies."""
    if not vacancies:
        return None
    remote_n = sum(1 for v in vacancies if v.is_remote)
    onsite_n = len(vacancies) - remote_n
    fig = go.Figure(
        go.Pie(
            labels=["Remote / WFH", "Onsite / Hybrid India"],
            values=[remote_n, onsite_n],
            hole=0.45,
            marker=dict(colors=["#14B8A6", "#6755E7"]),
        )
    )
    fig.update_layout(
        title=dict(text="Remote vs Onsite Distribution", font=dict(size=15, color=_TEXT_COLOR)),
        paper_bgcolor=_BG_PAPER,
        font=dict(color=_TEXT_COLOR, size=12),
        margin=dict(l=16, r=16, t=48, b=20),
        height=320,
    )
    return fig


def build_career_knowledge_graph_figure(
    occupation_detail: dict[str, Any] | None,
    *,
    matched_skills: Sequence[str] = (),
    in_progress_skills: Sequence[str] = (),
    completed_skills: Sequence[str] = (),
    max_nodes_per_ring: int = 12,
) -> go.Figure | None:
    """Build interactive radial Career Knowledge Graph for one occupation & skill overlay."""
    if not occupation_detail or not occupation_detail.get("title"):
        return None

    title = str(occupation_detail["title"])
    category_name = str(occupation_detail.get("category_name") or "Software Development")
    ess_list = list(occupation_detail.get("essential_skills") or ())
    opt_list = list(occupation_detail.get("optional_skills") or ())

    matched_set = {str(s).strip().casefold() for s in matched_skills if str(s).strip()}
    completed_set = {str(s).strip().casefold() for s in completed_skills if str(s).strip()}
    progress_set = {str(s).strip().casefold() for s in in_progress_skills if str(s).strip()}

    cap = max(1, int(max_nodes_per_ring))
    # Prioritize showing matched & top essential skills cleanly without overcrowding canvas
    ess_sorted = sorted(
        ess_list,
        key=lambda s: (
            0
            if str(s.get("preferred_label", "")).casefold() in (matched_set | completed_set)
            else 1,
            str(s.get("preferred_label", "")).casefold(),
        ),
    )[:cap]
    opt_sorted = sorted(
        opt_list,
        key=lambda s: (
            0
            if str(s.get("preferred_label", "")).casefold() in (matched_set | completed_set)
            else 1,
            str(s.get("preferred_label", "")).casefold(),
        ),
    )[:cap]

    fig = go.Figure()

    def _add_edges(
        coords: list[tuple[float, float]],
        *,
        color: str,
        dash: str,
        name: str,
        width: float = 1.4,
    ) -> None:
        if not coords:
            return
        ex: list[float | None] = []
        ey: list[float | None] = []
        for nx, ny in coords:
            ex.extend([0.0, nx, None])
            ey.extend([0.0, ny, None])
        fig.add_trace(
            go.Scatter(
                x=ex,
                y=ey,
                mode="lines",
                line=dict(width=width, color=color, dash=dash),
                hoverinfo="skip",
                name=name,
                showlegend=False,
            )
        )

    cat_pos = (0.0, 2.55)
    _add_edges([cat_pos], color="rgba(20,184,166,0.55)", dash="dot", name="Category", width=2.0)

    ring_specs = [
        (ess_sorted, 1.25, 0.0, "essential", "solid", "rgba(245,158,11,0.42)"),
        (
            opt_sorted,
            2.18,
            math.pi / max(2, len(opt_sorted)),
            "optional",
            "dash",
            "rgba(148,163,184,0.28)",
        ),
    ]

    grouped_nodes: dict[str, dict[str, list[Any]]] = {
        "Matched / Completed": {"x": [], "y": [], "text": [], "hover": []},
        "In Progress": {"x": [], "y": [], "text": [], "hover": []},
        "Missing Essential": {"x": [], "y": [], "text": [], "hover": []},
        "Missing Optional": {"x": [], "y": [], "text": [], "hover": []},
    }

    for items, radius, offset, rel_type, dash, edge_color in ring_specs:
        ring_coords: list[tuple[float, float]] = []
        n = len(items)
        for idx, sk in enumerate(items):
            angle = offset + (2.0 * math.pi * idx / max(1, n))
            x = round(radius * math.cos(angle), 4)
            y = round(radius * math.sin(angle), 4)
            ring_coords.append((x, y))

            label = str(sk.get("preferred_label") or "Skill")
            low = label.casefold()
            if low in matched_set or low in completed_set:
                bucket = "Matched / Completed"
            elif low in progress_set:
                bucket = "In Progress"
            elif rel_type == "essential":
                bucket = "Missing Essential"
            else:
                bucket = "Missing Optional"

            desc = " ".join(str(sk.get("description") or "").split())[:140]
            st_type = str(sk.get("skill_type") or "knowledge")
            hover = (
                f"<b>{label}</b><br>"
                f"Relation: {rel_type.title()}<br>"
                f"Type: {st_type}<br>"
                f"Status: {bucket}"
                + (f"<br>{desc}" if desc else "")
            )
            grouped_nodes[bucket]["x"].append(x)
            grouped_nodes[bucket]["y"].append(y)
            grouped_nodes[bucket]["text"].append(_truncate_label(label, 20))
            grouped_nodes[bucket]["hover"].append(hover)

        _add_edges(ring_coords, color=edge_color, dash=dash, name=rel_type)

    # Category hub trace
    fig.add_trace(
        go.Scatter(
            x=[cat_pos[0]],
            y=[cat_pos[1]],
            mode="markers+text",
            marker=dict(
                size=18,
                color=_TEAL,
                symbol="square",
                line=dict(width=1.5, color="#F1F5F9"),
            ),
            text=[f"Domain: {_truncate_label(category_name, 22)}"],
            textposition="top center",
            hovertext=[f"<b>{category_name}</b><br>Strict India IT Category Hub"],
            hoverinfo="text",
            name="IT Category",
        )
    )

    # Center occupation node
    fig.add_trace(
        go.Scatter(
            x=[0.0],
            y=[0.0],
            mode="markers+text",
            marker=dict(
                size=26,
                color=_CYAN,
                symbol="diamond",
                line=dict(width=2, color="#F1F5F9"),
            ),
            text=[_truncate_label(title, 24)],
            textposition="bottom center",
            hovertext=[
                f"<b>{title}</b><br>"
                f"Category: {category_name}<br>"
                f"ISCO-08: {occupation_detail.get('isco_group', 'N/A')} · "
                f"NCO-2015: {occupation_detail.get('nco_2015_code') or 'N/A'}<br>"
                f"Essential: {len(ess_list)} · Optional: {len(opt_list)}"
            ],
            hoverinfo="text",
            name="Target Role",
        )
    )

    bucket_styles = {
        "Matched / Completed": (_EMERALD, "circle", 14),
        "In Progress": ("#2563EB", "circle", 14),
        "Missing Essential": (_AMBER, "circle", 14),
        "Missing Optional": (_SLATE, "circle", 12),
    }
    for bucket, data in grouped_nodes.items():
        if not data["x"]:
            continue
        color, sym, sz = bucket_styles[bucket]
        fig.add_trace(
            go.Scatter(
                x=data["x"],
                y=data["y"],
                mode="markers+text",
                marker=dict(
                    size=sz,
                    color=color,
                    symbol=sym,
                    line=dict(width=1.5, color="#FFFFFF"),
                ),
                text=data["text"],
                textposition="top center",
                textfont=dict(size=10, color="#334155"),
                hovertext=data["hover"],
                hoverinfo="text",
                name=bucket,
            )
        )

    fig.update_layout(
        title=dict(
            text=f"Career Knowledge Graph — {_truncate_label(title, 36)}",
            font=dict(size=15, color=_TEXT_COLOR),
        ),
        paper_bgcolor=_BG_PAPER,
        plot_bgcolor=_BG_PLOT,
        font=dict(color=_TEXT_COLOR, size=12),
        xaxis=dict(showgrid=False, zeroline=False, showticklabels=False, range=[-2.8, 2.8]),
        yaxis=dict(showgrid=False, zeroline=False, showticklabels=False, range=[-2.7, 3.05]),
        margin=dict(l=12, r=12, t=54, b=16),
        height=540,
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.01,
            xanchor="center",
            x=0.5,
            bgcolor="rgba(0,0,0,0)",
        ),
    )
    return fig


def build_experience_level_distribution_figure(
    vacancies: Sequence[NormalizedVacancy],
) -> go.Figure | None:
    """Summarize experience tier signals explicitly present in cached vacancy titles/snippets."""
    if not vacancies:
        return None
    buckets = {
        "Internship / Trainee": 0,
        "Fresher / Entry (0-2 yrs)": 0,
        "Mid-Level (2-5 yrs)": 0,
        "Senior / Lead (5+ yrs)": 0,
        "Experience Unspecified": 0,
    }
    for vac in vacancies:
        hay = f"{vac.title} {vac.contract_type or ''} {vac.description_snippet}".lower()
        if any(t in hay for t in ("intern", "trainee", "apprentice")):
            buckets["Internship / Trainee"] += 1
        elif any(t in hay for t in ("fresher", "junior", "entry", "graduate", "0-1", "0-2")):
            buckets["Fresher / Entry (0-2 yrs)"] += 1
        elif any(t in hay for t in ("senior", "sr.", "lead", "principal", "architect", "staff")):
            buckets["Senior / Lead (5+ yrs)"] += 1
        elif any(t in hay for t in ("mid", "associate", "2+ years", "3+ years")):
            buckets["Mid-Level (2-5 yrs)"] += 1
        else:
            buckets["Experience Unspecified"] += 1

    non_zero = [(k, v) for k, v in buckets.items() if v > 0]
    if not non_zero:
        return None
    labels, values = zip(*non_zero, strict=False)
    fig = go.Figure(
        data=[
            go.Bar(
                x=list(labels),
                y=list(values),
                marker_color=[_EMERALD, "#6755E7", _CYAN, _AMBER, _SLATE][: len(labels)],
                hovertemplate="%{x}: %{y} listings<extra></extra>",
            )
        ]
    )
    return _apply_dark_layout(
        fig,
        title="Experience Level Signals Across Cached Vacancies",
        xaxis_title="Inferred Listing Experience Tier",
        yaxis_title="Cached Listings",
        height=330,
    )


def build_admin_bar_figure(
    rows: Sequence[dict[str, Any]],
    *,
    label_key: str,
    value_key: str,
    title: str,
    xaxis_title: str,
    yaxis_title: str,
    color: str = "#6755E7",
) -> go.Figure | None:
    """Build reusable aggregate horizontal or vertical admin analytics bar figure."""
    valid = [(str(r.get(label_key) or ""), int(r.get(value_key) or 0)) for r in rows]
    valid = [(k, v) for k, v in valid if k and v > 0]
    if not valid:
        return None
    labels = [_truncate_label(k, 28) for k, _ in valid]
    values = [v for _, v in valid]
    fig = go.Figure(
        data=[
            go.Bar(
                x=labels,
                y=values,
                marker_color=color,
                hovertemplate="%{x}: %{y}<extra></extra>",
            )
        ]
    )
    return _apply_dark_layout(
        fig,
        title=title,
        xaxis_title=xaxis_title,
        yaxis_title=yaxis_title,
        height=320,
    )


def build_admin_donut_figure(
    rows: Sequence[dict[str, Any]],
    *,
    label_key: str,
    value_key: str,
    title: str,
) -> go.Figure | None:
    """Build light-themed admin status breakdown donut figure."""
    valid = [(str(r.get(label_key) or ""), int(r.get(value_key) or 0)) for r in rows]
    valid = [(k, v) for k, v in valid if k and v > 0]
    if not valid:
        return None
    labels = [k for k, _ in valid]
    values = [v for _, v in valid]
    fig = go.Figure(
        data=[
            go.Pie(
                labels=labels,
                values=values,
                hole=0.52,
                marker=dict(colors=["#6755E7", _EMERALD, _AMBER, "#DC2626", _CYAN, _SLATE]),
                textinfo="label+value",
            )
        ]
    )
    fig.update_layout(
        title=dict(text=title, font=dict(size=15, color=_TEXT_COLOR)),
        paper_bgcolor=_BG_PAPER,
        font=dict(color=_TEXT_COLOR, size=12),
        margin=dict(l=16, r=16, t=52, b=16),
        height=320,
    )
    return fig


# Approximate simplified mainland India coastal/border polygon (Lon, Lat) for offline-safe Plotly map
_INDIA_OUTLINE_LON: tuple[float, ...] = (
    68.1, 68.5, 70.0, 68.9, 71.1, 72.6, 72.8, 73.3, 74.8, 76.2, 77.5, 78.2,
    79.8, 80.3, 82.2, 84.8, 86.9, 88.3, 89.0, 88.8, 91.2, 92.8, 94.5, 96.0,
    97.1, 95.3, 93.8, 92.2, 89.8, 88.2, 85.0, 81.0, 79.5, 77.8, 76.5, 74.8,
    74.4, 73.5, 71.0, 69.5, 68.1,
)
_INDIA_OUTLINE_LAT: tuple[float, ...] = (
    23.6, 22.4, 20.8, 22.8, 21.6, 21.1, 19.1, 17.0, 13.0, 9.9, 8.1, 8.8,
    10.4, 13.1, 16.5, 19.3, 20.8, 21.9, 25.0, 26.6, 26.2, 24.8, 26.8, 28.0,
    27.9, 29.1, 28.2, 27.6, 27.9, 27.1, 28.4, 30.8, 32.5, 35.4, 34.8, 33.1,
    31.6, 29.5, 27.0, 24.7, 23.6,
)


def build_india_city_map_figure(
    by_city_rows: Sequence[dict[str, Any]],
) -> go.Figure | None:
    """Plot observed city-level India IT vacancy counts on an offline-safe India map."""
    lats: list[float] = []
    lons: list[float] = []
    labels: list[str] = []
    hover_texts: list[str] = []
    sizes: list[float] = []
    counts: list[int] = []

    for row in by_city_rows:
        city = str(row.get("city") or "").strip()
        cnt = int(row.get("vacancy_count") or 0)
        coords = INDIA_CITY_COORDINATES.get(city)
        if not coords or cnt <= 0:
            continue
        lats.append(coords[0])
        lons.append(coords[1])
        counts.append(cnt)
        labels.append(f"{city} ({cnt})")
        sizes.append(min(40.0, max(12.0, 10.0 + cnt * 1.4)))
        hover_texts.append(f"<b>{city}</b><br>Observed Active Listings: {cnt}")

    if not lats:
        return None

    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=list(_INDIA_OUTLINE_LON),
            y=list(_INDIA_OUTLINE_LAT),
            mode="lines",
            fill="toself",
            fillcolor="rgba(237, 233, 254, 0.55)",
            line=dict(color="#A78BFA", width=1.4),
            hoverinfo="skip",
            showlegend=False,
            name="India Reference Extent",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=lons,
            y=lats,
            text=labels,
            hovertext=hover_texts,
            hoverinfo="text",
            mode="markers+text",
            textposition="top center",
            textfont=dict(size=10, color=_TEXT_COLOR),
            marker=dict(
                size=sizes,
                color=counts,
                colorscale=[[0.0, "#8B5CF6"], [0.5, "#7C3AED"], [1.0, "#4C1D95"]],
                line=dict(width=1.4, color="#FFFFFF"),
                showscale=True,
                colorbar=dict(title="Listings"),
            ),
            showlegend=False,
        )
    )
    fig.update_layout(
        title=dict(
            text="Observed India IT Opportunity Map (Active Provider Coverage)",
            font=dict(size=15, color=_TEXT_COLOR),
        ),
        paper_bgcolor=_BG_PAPER,
        plot_bgcolor="#F8FAFC",
        font=dict(color=_TEXT_COLOR, size=12),
        xaxis=dict(
            title="Longitude (°E)",
            range=[66.5, 98.5],
            gridcolor=_GRID_COLOR,
            zeroline=False,
        ),
        yaxis=dict(
            title="Latitude (°N)",
            range=[6.5, 36.8],
            scaleanchor="x",
            scaleratio=1.0,
            gridcolor=_GRID_COLOR,
            zeroline=False,
        ),
        margin=dict(l=16, r=16, t=50, b=16),
        height=460,
    )
    return fig


def build_snapshot_timeline_figure(
    snapshot_rows: Sequence[dict[str, Any]],
) -> go.Figure | None:
    """Plot observed vacancy snapshot counts by retrieval date cleanly (no fake trends)."""
    valid = [
        (str(r.get("snapshot_date") or ""), int(r.get("vacancy_count") or 0))
        for r in snapshot_rows
        if r.get("snapshot_date") and int(r.get("vacancy_count") or 0) > 0
    ]
    if not valid:
        return None
    dates = [d for d, _ in valid]
    counts = [c for _, c in valid]
    fig = go.Figure(
        data=[
            go.Bar(
                x=dates,
                y=counts,
                marker_color=_CYAN,
                hovertemplate="Date: %{x}<br>Retrieved Active Listings: %{y}<extra></extra>",
            )
        ]
    )
    return _apply_dark_layout(
        fig,
        title="Observed Hiring Snapshots by Retrieval Date",
        xaxis_title="Snapshot Date (UTC)",
        yaxis_title="Retrieved Listings",
        height=320,
    )
