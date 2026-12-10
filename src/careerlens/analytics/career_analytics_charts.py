"""Focused, student-friendly and academically explainable Career Analytics chart builders."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import Any

import pandas as pd
import plotly.graph_objects as go

# CareerLens Analytics Design Tokens
BRAND_PURPLE = "#7C3AED"
BRAND_MID_PURPLE = "#9D6FF2"
BRAND_LAVENDER = "#AC8AEB"
BRAND_SOFT_TRACK = "#F5F4FA"
BRAND_NAVY = "#15112F"
BRAND_MUTED = "#64748B"
BRAND_GRID = "#EAE5F8"
MISSING_AMBER = "#F2C47F"
CARD_WHITE = "#FFFFFF"


def _wrap_role_label(label: str, max_chars: int = 34) -> str:
    """Wrap long career titles gracefully at word boundaries without ugly ellipsis cutoffs."""
    words = " ".join(str(label or "").split()).split(" ")
    if not words:
        return ""
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) <= max_chars or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    if len(lines) > 2:
        lines = [lines[0], " ".join(lines[1:])]
    return "<br>".join(lines)


def _format_short_date(iso_str: str) -> str:
    """Format an ISO-8601 date prefix into clean readable day-month form."""
    date_part = str(iso_str or "")[:10]
    try:
        dt = datetime.strptime(date_part, "%Y-%m-%d")
        return dt.strftime("%d %b")
    except ValueError:
        return date_part or "Recorded"


def classify_technical_axis(skill_label: str) -> str:
    """Classify an IT requirement into clean student-readable technical skill categories."""
    low = str(skill_label or "").strip().casefold()
    if not low:
        return "Core CS & Engineering"

    if any(
        tok in low
        for tok in (
            "pytest",
            "junit",
            "selenium",
            "cypress",
            "playwright",
            "unit test",
            "integration test",
            "test automation",
            "software testing",
            "quality assurance",
            "debugging",
            "qa ",
            " qa",
        )
    ) or low == "qa":
        return "Testing"

    if any(
        tok in low
        for tok in (
            "database",
            "sql",
            "mysql",
            "postgresql",
            "postgres",
            "sqlite",
            "mongodb",
            "redis",
            "oracle",
            "nosql",
            "rdbms",
            "dbms",
            "etl",
            "bigquery",
            "snowflake",
            "data modeling",
            "orm",
        )
    ):
        return "Databases"

    if any(
        tok in low
        for tok in (
            "aws",
            "azure",
            "gcp",
            "google cloud",
            "docker",
            "kubernetes",
            "devops",
            "ci/cd",
            "continuous integration",
            "terraform",
            "ansible",
            "jenkins",
            "linux",
            "serverless",
            "cloud",
            "deployment",
            "nginx",
            "git",
            "version control",
        )
    ):
        return "Cloud & DevOps"

    if any(
        tok in low
        for tok in (
            "machine learning",
            "deep learning",
            "neural",
            "nlp",
            "natural language",
            "computer vision",
            "scikit",
            "pytorch",
            "tensorflow",
            "pandas",
            "numpy",
            "power bi",
            "tableau",
            "data science",
            "data analysis",
            "analytics",
            "statistics",
            "spark",
            "kafka",
        )
    ):
        return "Data & ML"

    if any(
        tok in low
        for tok in (
            "api",
            "rest",
            "graphql",
            "fastapi",
            "django",
            "flask",
            "spring",
            "react",
            "angular",
            "vue",
            "node.js",
            "express",
            "next.js",
            "microservices",
            "web services",
            "framework",
        )
    ):
        return "APIs & Frameworks"

    if any(
        tok in low
        for tok in (
            "html",
            "css",
            "tailwind",
            "bootstrap",
            "figma",
            "ui/ux",
            "user interface",
            "user experience",
            "wireframe",
            "responsive",
            "markup language",
            "style sheet",
        )
    ):
        return "Frontend & UI"

    if any(
        tok in low
        for tok in (
            "python",
            "java",
            "javascript",
            "typescript",
            "c++",
            "c#",
            "golang",
            "rust",
            "kotlin",
            "swift",
            "ruby",
            "php",
            "scala",
            "computer programming",
            "object-oriented",
            "oop",
            "scripting",
            "bash",
        )
    ) or low in {"c", "r", "go"}:
        return "Programming"

    return "Core CS & Engineering"


def resolve_unique_role_skills(
    occupation_detail: dict[str, Any] | None,
    candidate_skills: Sequence[str],
    *,
    matched_override: Sequence[str] = (),
) -> dict[str, Any]:
    """Deduplicate occupation skill requirements and classify confirmed matches accurately."""
    if not occupation_detail:
        return {
            "unique_rows": [],
            "matched_labels": [],
            "missing_labels": [],
            "total": 0,
            "matched_count": 0,
            "missing_count": 0,
            "matched_pct": 0.0,
        }

    cand_low = {str(s).strip().casefold() for s in candidate_skills if str(s).strip()}
    match_low = {str(s).strip().casefold() for s in matched_override if str(s).strip()}
    confirmed_set = cand_low | match_low

    seen_keys: set[str] = set()
    unique_rows: list[dict[str, Any]] = []
    matched_labels: list[str] = []
    missing_labels: list[str] = []

    raw_items = list(occupation_detail.get("essential_skills") or []) + list(
        occupation_detail.get("optional_skills") or []
    )
    for item in raw_items:
        label = " ".join(str(item.get("preferred_label") or "").split())
        code = str(item.get("skill_code") or "").strip().casefold()
        if not label:
            continue
        label_low = label.casefold()
        dedup_key = code or label_low
        if dedup_key in seen_keys or label_low in seen_keys:
            continue
        seen_keys.add(dedup_key)
        seen_keys.add(label_low)

        is_matched = (label_low in confirmed_set) or (bool(code) and code in confirmed_set)
        if is_matched:
            matched_labels.append(label)
        else:
            missing_labels.append(label)

        unique_rows.append(
            {
                "skill_code": code or label_low,
                "label": label,
                "priority": str(item.get("relation_type") or item.get("skill_type") or "required"),
                "matched": is_matched,
            }
        )

    total = len(unique_rows)
    matched_count = len(matched_labels)
    missing_count = len(missing_labels)
    matched_pct = round((matched_count / total) * 100.0, 1) if total > 0 else 0.0
    return {
        "unique_rows": unique_rows,
        "matched_labels": matched_labels,
        "missing_labels": missing_labels,
        "total": total,
        "matched_count": matched_count,
        "missing_count": missing_count,
        "matched_pct": matched_pct,
    }


def build_career_potential_figure(
    recommendations: Sequence[dict[str, Any]],
    *,
    max_roles: int = 5,
) -> tuple[go.Figure | None, dict[str, Any]]:
    """Graph 1: Sorted rounded horizontal bars for Top 5 career alignment recommendations."""
    sorted_recs = sorted(
        list(recommendations),
        key=lambda r: float(r.get("overall_match_score") or 0.0),
        reverse=True,
    )[: max(1, int(max_roles))]

    if not sorted_recs:
        return None, {"count": 0, "insight": "", "df": pd.DataFrame()}

    y_labels = [_wrap_role_label(str(r.get("occupation_title") or "IT Role"), 34) for r in sorted_recs]
    scores = [round(min(100.0, max(0.0, float(r.get("overall_match_score") or 0.0))), 1) for r in sorted_recs]
    colors = [BRAND_PURPLE if idx == 0 else BRAND_LAVENDER for idx in range(len(sorted_recs))]

    hover_texts: list[str] = []
    table_rows: list[dict[str, Any]] = []
    for idx, rec in enumerate(sorted_recs):
        title = str(rec.get("occupation_title") or "IT Role")
        score = scores[idx]
        m_ess = int(rec.get("matched_essential_count") or 0)
        t_ess = int(rec.get("total_essential_count") or 0)
        domain = str(rec.get("category_name") or "India IT")
        hover_texts.append(
            f"<b>{title}</b><br>"
            f"Domain: {domain}<br>"
            f"Alignment Score: <b>{score:.1f}%</b> (out of 100)<br>"
            f"Essential Skills Matched: {m_ess}/{t_ess}<br>"
            "<span style='color:#64748B;'>Measures skill & text overlap, not hiring probability.</span>"
        )
        table_rows.append(
            {
                "Rank": idx + 1,
                "Career Role": title,
                "Domain": domain,
                "Alignment (%)": score,
                "Matched Essential": f"{m_ess}/{t_ess}",
            }
        )

    fig = go.Figure()
    # Soft background track bars (0–100)
    fig.add_trace(
        go.Bar(
            y=y_labels,
            x=[100.0] * len(sorted_recs),
            orientation="h",
            marker=dict(color=BRAND_SOFT_TRACK, cornerradius=8),
            width=0.46,
            hoverinfo="skip",
            showlegend=False,
        )
    )
    # Actual alignment bars
    fig.add_trace(
        go.Bar(
            y=y_labels,
            x=scores,
            orientation="h",
            marker=dict(color=colors, cornerradius=8),
            width=0.46,
            hovertext=hover_texts,
            hoverinfo="text",
            showlegend=False,
        )
    )

    annotations = []
    for label, score, idx in zip(y_labels, scores, range(len(sorted_recs)), strict=False):
        annotations.append(
            dict(
                x=102.5,
                y=label,
                xref="x",
                yref="y",
                text=f"<b>{score:.1f}%</b>",
                showarrow=False,
                xanchor="left",
                yanchor="middle",
                font=dict(
                    size=13,
                    color=BRAND_PURPLE if idx == 0 else "#4C1D95",
                    family="Inter, Plus Jakarta Sans, sans-serif",
                ),
            )
        )

    row_count = len(sorted_recs)
    height = max(175, 52 * row_count + 32)

    fig.update_layout(
        barmode="overlay",
        paper_bgcolor=CARD_WHITE,
        plot_bgcolor=CARD_WHITE,
        font=dict(color=BRAND_NAVY, size=12.5, family="Inter, Plus Jakarta Sans, sans-serif"),
        height=height,
        margin=dict(l=10, r=56, t=8, b=10),
        xaxis=dict(
            range=[0, 112],
            showgrid=False,
            zeroline=False,
            showticklabels=False,
            fixedrange=True,
        ),
        yaxis=dict(
            autorange="reversed",
            showgrid=False,
            zeroline=False,
            automargin=True,
            tickfont=dict(size=12.5, color=BRAND_NAVY),
            fixedrange=True,
        ),
        annotations=annotations,
        transition=dict(duration=450, easing="cubic-out"),
        hoverlabel=dict(bgcolor="#FFFFFF", bordercolor="#DDD6FE", font_color=BRAND_NAVY),
    )

    top_rec = sorted_recs[0]
    top_title = str(top_rec.get("occupation_title") or "Selected Role")
    top_score = scores[0]
    insight = (
        f"{top_title} is your strongest match ({top_score:.1f}% skill & text alignment). "
        "Scores reflect profile overlap, not job selection probability."
    )
    return fig, {
        "count": row_count,
        "top_title": top_title,
        "top_score": top_score,
        "insight": insight,
        "df": pd.DataFrame(table_rows),
    }


def build_skill_coverage_donut_figure(
    occupation_detail: dict[str, Any] | None,
    candidate_skills: Sequence[str],
    *,
    matched_override: Sequence[str] = (),
) -> tuple[go.Figure | None, dict[str, Any]]:
    """Graph 2: Clean Matched vs. Missing Skill Coverage Donut using unique skill IDs."""
    resolved = resolve_unique_role_skills(
        occupation_detail,
        candidate_skills,
        matched_override=matched_override,
    )
    if resolved["total"] == 0:
        return None, resolved

    matched_n = resolved["matched_count"]
    missing_n = resolved["missing_count"]
    matched_pct = resolved["matched_pct"]
    matched_preview = ", ".join(resolved["matched_labels"][:6]) or "None yet"
    missing_preview = ", ".join(resolved["missing_labels"][:6]) or "All requirements covered!"

    labels = [f"Matched ({matched_n})", f"Missing ({missing_n})"]
    values = [matched_n, missing_n]
    hovers = [
        f"<b>Matched Skills: {matched_n}</b> ({matched_pct:.1f}%)<br>Examples: {matched_preview}",
        f"<b>Missing Skills: {missing_n}</b> ({round(100.0 - matched_pct, 1):.1f}%)<br>Priority gaps: {missing_preview}",
    ]

    fig = go.Figure(
        data=[
            go.Pie(
                labels=labels,
                values=values,
                hole=0.68,
                sort=False,
                direction="clockwise",
                rotation=0,
                marker=dict(
                    colors=[BRAND_PURPLE, MISSING_AMBER],
                    line=dict(color=CARD_WHITE, width=3),
                ),
                textinfo="none",
                hovertext=hovers,
                hoverinfo="text",
            )
        ]
    )

    center_pct_text = f"{matched_pct:.0f}%"
    fig.update_layout(
        paper_bgcolor=CARD_WHITE,
        plot_bgcolor=CARD_WHITE,
        font=dict(color=BRAND_NAVY, size=12, family="Inter, Plus Jakarta Sans, sans-serif"),
        height=255,
        margin=dict(l=12, r=12, t=12, b=36),
        showlegend=True,
        legend=dict(
            orientation="h",
            yanchor="top",
            y=-0.04,
            xanchor="center",
            x=0.5,
            font=dict(size=12.5, color=BRAND_NAVY),
        ),
        annotations=[
            dict(
                text=f"<b>{center_pct_text}</b><br><span style='font-size:12px;color:#64748B;'>Matched</span>",
                x=0.5,
                y=0.5,
                font=dict(size=24, color=BRAND_NAVY, family="Inter, Plus Jakarta Sans, sans-serif"),
                showarrow=False,
            )
        ],
        transition=dict(duration=450, easing="cubic-out"),
        hoverlabel=dict(bgcolor="#FFFFFF", bordercolor="#DDD6FE", font_color=BRAND_NAVY),
    )

    return fig, resolved


def build_technical_skill_radar_figure(
    occupation_detail: dict[str, Any] | None,
    candidate_skills: Sequence[str],
    *,
    matched_override: Sequence[str] = (),
) -> tuple[go.Figure | None, pd.DataFrame]:
    """Graph 3: Dynamic required-skill category coverage radar (no fabricated proficiency)."""
    resolved = resolve_unique_role_skills(
        occupation_detail,
        candidate_skills,
        matched_override=matched_override,
    )
    if resolved["total"] == 0:
        return None, pd.DataFrame()

    req_by_axis: dict[str, list[str]] = defaultdict(list)
    matched_by_axis: dict[str, list[str]] = defaultdict(list)

    for row in resolved["unique_rows"]:
        axis = classify_technical_axis(row["label"])
        req_by_axis[axis].append(row["label"])
        if row["matched"]:
            matched_by_axis[axis].append(row["label"])

    # Order axes cleanly by requirement count descending so the 5 strongest categories appear cleanly
    populated_axes = [
        ax for ax, _items in sorted(req_by_axis.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    ][:5]

    if len(populated_axes) < 3:
        for fallback in ("Programming", "Databases", "APIs & Frameworks", "Testing", "Cloud & DevOps"):
            if fallback not in populated_axes and len(populated_axes) < 3:
                populated_axes.append(fallback)

    axis_labels: list[str] = []
    cov_pcts: list[float] = []
    hover_texts: list[str] = []
    df_rows: list[dict[str, Any]] = []

    _short_radar_names: dict[str, str] = {
        "APIs & Frameworks": "APIs",
        "Cloud & DevOps": "Cloud &<br>DevOps",
        "Core CS & Engineering": "Core CS",
        "Frontend & UI": "Frontend",
    }

    for ax in populated_axes:
        reqs = req_by_axis.get(ax) or []
        mats = matched_by_axis.get(ax) or []
        req_n = len(reqs)
        mat_n = len(mats)
        pct = round((mat_n / req_n) * 100.0, 1) if req_n > 0 else 0.0
        axis_labels.append(_short_radar_names.get(ax, ax))
        cov_pcts.append(pct)
        sample_mat = ", ".join(mats[:5]) if mats else "None matched yet"
        hover_texts.append(
            f"<b>{ax}</b><br>"
            f"Coverage: <b>{pct:.0f}%</b> ({mat_n}/{req_n} required skills)<br>"
            f"Matched: {sample_mat}"
        )
        df_rows.append(
            {
                "Category": ax,
                "Matched Skills": mat_n,
                "Required Skills": req_n,
                "Coverage (%)": pct,
            }
        )

    closed_theta = [*axis_labels, axis_labels[0]]
    closed_r = [*cov_pcts, cov_pcts[0]]
    closed_hover = [*hover_texts, hover_texts[0]]

    fig = go.Figure(
        data=[
            go.Scatterpolar(
                r=closed_r,
                theta=closed_theta,
                fill="toself",
                fillcolor="rgba(124, 58, 237, 0.16)",
                line=dict(color=BRAND_PURPLE, width=2.5),
                marker=dict(color=BRAND_PURPLE, size=6.5),
                name="Required Skill Coverage",
                hovertext=closed_hover,
                hoverinfo="text",
            )
        ]
    )

    fig.update_layout(
        paper_bgcolor=CARD_WHITE,
        plot_bgcolor=CARD_WHITE,
        font=dict(color=BRAND_NAVY, size=11, family="Inter, Plus Jakarta Sans, sans-serif"),
        height=262,
        margin=dict(l=48, r=52, t=26, b=28),
        showlegend=False,
        polar=dict(
            bgcolor="#FAF8FF",
            gridshape="linear",
            radialaxis=dict(
                visible=True,
                range=[0, 100],
                angle=45,
                tickvals=[50, 100],
                ticktext=["50%", "100%"],
                tickfont=dict(size=9.5, color=BRAND_MUTED),
                gridcolor=BRAND_GRID,
                linecolor="rgba(0,0,0,0)",
            ),
            angularaxis=dict(
                gridcolor=BRAND_GRID,
                linecolor=BRAND_GRID,
                tickfont=dict(size=10.5, color=BRAND_NAVY),
            ),
        ),
        transition=dict(duration=450, easing="cubic-out"),
        hoverlabel=dict(bgcolor="#FFFFFF", bordercolor="#DDD6FE", font_color=BRAND_NAVY),
    )
    return fig, pd.DataFrame(df_rows)


def extract_algorithm_score_breakdown(recommendation: dict[str, Any] | None) -> dict[str, float]:
    """Extract and verify exact hybrid scoring components against matcher weights (55/20/25)."""
    if not recommendation:
        return {
            "ess_weight": 55.0,
            "opt_weight": 20.0,
            "tfidf_weight": 25.0,
            "ess_earned": 0.0,
            "opt_earned": 0.0,
            "tfidf_earned": 0.0,
            "final_score": 0.0,
            "ess_pct": 0.0,
            "opt_pct": 0.0,
            "tfidf_pct": 0.0,
        }

    expl = recommendation.get("explanation") or {}
    bd = expl.get("score_breakdown") or {}

    ess_cov = float(recommendation.get("essential_coverage") or 0.0)
    opt_cov = float(recommendation.get("optional_coverage") or 0.0)
    tfidf_sim = float(recommendation.get("tfidf_similarity") or 0.0)

    ess_pts = round(
        float(bd["essential_component"])
        if bd.get("essential_component") is not None
        else ess_cov * 55.0,
        1,
    )
    opt_pts = round(
        float(bd["optional_component"])
        if bd.get("optional_component") is not None
        else opt_cov * 20.0,
        1,
    )
    tfidf_pts = round(
        float(bd["tfidf_component"])
        if bd.get("tfidf_component") is not None
        else tfidf_sim * 25.0,
        1,
    )
    computed_total = round(min(100.0, max(0.0, ess_pts + opt_pts + tfidf_pts)), 1)
    stored_raw = recommendation.get("overall_match_score")
    final_score = round(float(stored_raw), 1) if stored_raw is not None else computed_total

    return {
        "ess_weight": 55.0,
        "opt_weight": 20.0,
        "tfidf_weight": 25.0,
        "ess_earned": ess_pts,
        "opt_earned": opt_pts,
        "tfidf_earned": tfidf_pts,
        "final_score": final_score,
        "ess_pct": round(ess_cov * 100.0, 1),
        "opt_pct": round(opt_cov * 100.0, 1),
        "tfidf_pct": round(tfidf_sim * 100.0, 1),
    }


def build_algorithm_contribution_figure(
    recommendation: dict[str, Any] | None,
) -> tuple[go.Figure | None, dict[str, float]]:
    """Graph 4: Actual earned component points vs. maximum 55/20/25 weights."""
    stats = extract_algorithm_score_breakdown(recommendation)
    if not recommendation:
        return None, stats

    categories = [
        "Essential Skills (Max 55 pts)",
        "TF-IDF Similarity (Max 25 pts)",
        "Optional Skills (Max 20 pts)",
    ]
    max_pts = [55.0, 25.0, 20.0]
    earned_pts = [stats["ess_earned"], stats["tfidf_earned"], stats["opt_earned"]]
    bar_colors = [BRAND_PURPLE, BRAND_MID_PURPLE, BRAND_LAVENDER]
    hovers = [
        f"<b>Essential Skills</b><br>Earned: <b>{stats['ess_earned']:.1f} / 55.0 pts</b> ({stats['ess_pct']:.1f}% matched)",
        f"<b>TF-IDF Text Similarity</b><br>Earned: <b>{stats['tfidf_earned']:.1f} / 25.0 pts</b> ({stats['tfidf_pct']:.1f}% cosine overlap)",
        f"<b>Optional Skills</b><br>Earned: <b>{stats['opt_earned']:.1f} / 20.0 pts</b> ({stats['opt_pct']:.1f}% matched)",
    ]

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            y=categories,
            x=max_pts,
            orientation="h",
            marker=dict(color=BRAND_SOFT_TRACK, cornerradius=8),
            width=0.48,
            hoverinfo="skip",
            showlegend=False,
        )
    )
    fig.add_trace(
        go.Bar(
            y=categories,
            x=earned_pts,
            orientation="h",
            marker=dict(color=bar_colors, cornerradius=8),
            width=0.48,
            hovertext=hovers,
            hoverinfo="text",
            showlegend=False,
        )
    )

    annotations = [
        dict(
            x=mx + 1.8,
            y=cat,
            xref="x",
            yref="y",
            text=f"<b>{earn:.1f}</b> / {mx:.0f} pts",
            showarrow=False,
            xanchor="left",
            yanchor="middle",
            font=dict(size=12, color=BRAND_NAVY, family="Inter, Plus Jakarta Sans, sans-serif"),
        )
        for cat, earn, mx in zip(categories, earned_pts, max_pts, strict=False)
    ]

    fig.update_layout(
        barmode="overlay",
        paper_bgcolor=CARD_WHITE,
        plot_bgcolor=CARD_WHITE,
        font=dict(color=BRAND_NAVY, size=12, family="Inter, Plus Jakarta Sans, sans-serif"),
        height=172,
        margin=dict(l=10, r=86, t=6, b=8),
        xaxis=dict(
            range=[0, 68],
            showgrid=False,
            zeroline=False,
            showticklabels=False,
            fixedrange=True,
        ),
        yaxis=dict(
            autorange="reversed",
            showgrid=False,
            zeroline=False,
            automargin=True,
            tickfont=dict(size=12, color=BRAND_NAVY),
            fixedrange=True,
        ),
        annotations=annotations,
        transition=dict(duration=450, easing="cubic-out"),
        hoverlabel=dict(bgcolor="#FFFFFF", bordercolor="#DDD6FE", font_color=BRAND_NAVY),
    )
    return fig, stats


def build_learning_progress_figure(
    roadmap_items: Sequence[dict[str, Any]],
    *,
    target_occupation_id: int | None = None,
) -> tuple[go.Figure | None, dict[str, Any]]:
    """Graph 5: Chronological milestone completion chart built strictly from real saved roadmap records."""
    all_items = list(roadmap_items)
    if not all_items:
        return None, {
            "state": "no_roadmap",
            "total_items": 0,
            "completed_count": 0,
            "in_progress_count": 0,
            "scope_title": "",
            "df": pd.DataFrame(),
        }

    scoped = (
        [it for it in all_items if int(it.get("occupation_id") or 0) == int(target_occupation_id)]
        if target_occupation_id is not None
        else []
    )
    active_items = scoped if scoped else all_items
    scope_title = str(active_items[0].get("occupation_title") or "Learning Roadmap")

    total_items = len(active_items)
    completed_items = [it for it in active_items if it.get("status") == "completed"]
    in_progress_count = sum(1 for it in active_items if it.get("status") == "in_progress")
    completed_count = len(completed_items)

    if completed_count == 0:
        return None, {
            "state": "no_completions",
            "total_items": total_items,
            "completed_count": 0,
            "in_progress_count": in_progress_count,
            "scope_title": scope_title,
            "df": pd.DataFrame(),
        }

    # Group real completed milestones strictly by calendar date ascending
    by_date: dict[str, list[str]] = defaultdict(list)
    for item in completed_items:
        d_key = str(item.get("updated_at") or item.get("created_at") or "")[:10]
        if not d_key:
            continue
        by_date[d_key].append(str(item.get("skill_name") or "Milestone"))

    ordered_dates = sorted(by_date.keys())
    earliest_created = min(
        (str(it.get("created_at") or "")[:10] for it in active_items if it.get("created_at")),
        default="",
    )

    x_dates: list[str] = []
    x_labels: list[str] = []
    y_pcts: list[float] = []
    hovers: list[str] = []
    table_rows: list[dict[str, Any]] = []

    if earliest_created and ordered_dates and earliest_created < ordered_dates[0]:
        short_start = _format_short_date(earliest_created)
        x_dates.append(earliest_created)
        x_labels.append(short_start)
        y_pcts.append(0.0)
        hovers.append(
            f"<b>Roadmap Started ({short_start})</b><br>Completed: 0/{total_items} milestones (0%)"
        )
        table_rows.append(
            {
                "Date": earliest_created,
                "Completed Milestones": 0,
                "Total Milestones": total_items,
                "Completion (%)": 0.0,
            }
        )

    cumulative_done = 0
    for d_key in ordered_dates:
        skills_done = by_date[d_key]
        cumulative_done += len(skills_done)
        pct = round((cumulative_done / total_items) * 100.0, 1)
        short_lbl = _format_short_date(d_key)
        x_dates.append(d_key)
        # Disambiguate duplicate short labels only if different years exist
        x_labels.append(short_lbl if len(ordered_dates) <= 10 else d_key[5:])
        y_pcts.append(pct)
        skills_preview = ", ".join(skills_done[:4]) + (
            f" (+{len(skills_done) - 4} more)" if len(skills_done) > 4 else ""
        )
        hovers.append(
            f"<b>{short_lbl}</b> ({d_key})<br>"
            f"Completed: <b>{cumulative_done}/{total_items}</b> ({pct:.1f}%)<br>"
            f"Milestones finished: {skills_preview}"
        )
        table_rows.append(
            {
                "Date": d_key,
                "Completed Milestones": cumulative_done,
                "Total Milestones": total_items,
                "Completion (%)": pct,
            }
        )

    fig = go.Figure(
        data=[
            go.Scatter(
                x=x_dates,
                y=y_pcts,
                mode="lines+markers",
                line=dict(color=BRAND_PURPLE, width=3),
                marker=dict(
                    size=8,
                    color=CARD_WHITE,
                    line=dict(color=BRAND_PURPLE, width=2.5),
                ),
                fill="tozeroy",
                fillcolor="rgba(124, 58, 237, 0.13)",
                hovertext=hovers,
                hoverinfo="text",
                name="Milestone Completion (%)",
            )
        ]
    )

    fig.update_layout(
        paper_bgcolor=CARD_WHITE,
        plot_bgcolor="#FCFBFD",
        font=dict(color=BRAND_NAVY, size=11.5, family="Inter, Plus Jakarta Sans, sans-serif"),
        height=235,
        margin=dict(l=42, r=18, t=12, b=34),
        showlegend=False,
        xaxis=dict(
            type="category",
            tickmode="array",
            tickvals=x_dates,
            ticktext=x_labels,
            showgrid=False,
            zeroline=False,
            fixedrange=True,
        ),
        yaxis=dict(
            range=[0, 108],
            tickvals=[0, 25, 50, 75, 100],
            ticktext=["0%", "25%", "50%", "75%", "100%"],
            gridcolor=BRAND_GRID,
            zeroline=False,
            fixedrange=True,
        ),
        transition=dict(duration=450, easing="cubic-out"),
        hoverlabel=dict(bgcolor="#FFFFFF", bordercolor="#DDD6FE", font_color=BRAND_NAVY),
    )

    return fig, {
        "state": "active",
        "total_items": total_items,
        "completed_count": completed_count,
        "in_progress_count": in_progress_count,
        "completion_pct": round((completed_count / total_items) * 100.0, 1),
        "scope_title": scope_title,
        "points_count": len(x_dates),
        "df": pd.DataFrame(table_rows),
    }
