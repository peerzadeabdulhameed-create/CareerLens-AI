"""Phase 8 Advanced Career Intelligence Lab Plotly Visualizations (Strict Verified Data)."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from typing import Any

import pandas as pd
import plotly.graph_objects as go

from careerlens.analytics.charts import (
    _AMBER,
    _BG_PAPER,
    _BG_PLOT,
    _CYAN,
    _EMERALD,
    _GRID_COLOR,
    _SLATE,
    _TEAL,
    _TEXT_COLOR,
    _truncate_label,
)
from careerlens.nlp.intelligence import summarize_market_skills
from careerlens.nlp.roadmap import lookup_official_learning_resource
from careerlens.nlp.skill_extractor import classify_skill_category
from careerlens.providers.base import NormalizedVacancy
from careerlens.providers.manager import score_vacancy_skill_overlap

_INDIAN_CITY_COORDS: dict[str, tuple[float, float]] = {
    "bengaluru": (12.9716, 77.5946),
    "bangalore": (12.9716, 77.5946),
    "hyderabad": (17.3850, 78.4867),
    "pune": (18.5204, 73.8567),
    "chennai": (13.0827, 80.2707),
    "mumbai": (19.0760, 72.8777),
    "delhi ncr": (28.6139, 77.2090),
    "delhi": (28.6139, 77.2090),
    "new delhi": (28.6139, 77.2090),
    "noida": (28.5355, 77.3910),
    "gurugram": (28.4595, 77.0266),
    "gurgaon": (28.4595, 77.0266),
    "kolkata": (22.5726, 88.3639),
    "ahmedabad": (23.0225, 72.5714),
    "kochi": (9.9312, 76.2673),
    "jaipur": (26.9124, 75.7873),
    "indore": (22.7196, 75.8577),
    "chandigarh": (30.7333, 76.7794),
    "coimbatore": (11.0168, 76.9558),
    "thiruvananthapuram": (8.5241, 76.9366),
}


def build_alignment_waterfall_figure(
    recommendation: dict[str, Any] | None,
) -> tuple[go.Figure, pd.DataFrame] | None:
    """Build exact waterfall reconciling Essential (55%), Optional (20%) & TF-IDF (25%)."""
    if not recommendation:
        return None
    title = str(recommendation.get("occupation_title") or "Selected Career")
    expl = recommendation.get("explanation") or {}
    bd = expl.get("score_breakdown") or {}

    ess = float(
        bd.get("essential_component")
        if bd.get("essential_component") is not None
        else float(recommendation.get("essential_coverage") or 0.0) * 55.0
    )
    opt = float(
        bd.get("optional_component")
        if bd.get("optional_component") is not None
        else float(recommendation.get("optional_coverage") or 0.0) * 20.0
    )
    tfidf = float(
        bd.get("tfidf_component")
        if bd.get("tfidf_component") is not None
        else float(recommendation.get("tfidf_similarity") or 0.0) * 25.0
    )
    total_raw = round(ess + opt + tfidf, 2)
    stored_total = round(float(recommendation.get("overall_match_score") or total_raw), 2)

    df = pd.DataFrame(
        [
            {"Factor": "Essential Skills (55%)", "Points": round(ess, 2), "Type": "relative"},
            {"Factor": "Optional Skills (20%)", "Points": round(opt, 2), "Type": "relative"},
            {"Factor": "TF-IDF Overlap (25%)", "Points": round(tfidf, 2), "Type": "relative"},
            {"Factor": "Final Alignment Score", "Points": stored_total, "Type": "total"},
        ]
    )

    fig = go.Figure(
        go.Waterfall(
            orientation="v",
            measure=["relative", "relative", "relative", "total"],
            x=df["Factor"].tolist(),
            y=[round(ess, 2), round(opt, 2), round(tfidf, 2), stored_total],
            text=[
                f"+{ess:.2f}",
                f"+{opt:.2f}",
                f"+{tfidf:.2f}",
                f"{stored_total:.2f}/100",
            ],
            textposition="outside",
            connector={"line": {"color": _SLATE, "dash": "dot"}},
            increasing={"marker": {"color": "#6755E7"}},
            totals={"marker": {"color": _EMERALD}},
            hovertemplate="%{x}: %{y:.2f} pts<extra></extra>",
        )
    )
    fig.update_layout(
        title=dict(
            text=f"Alignment Waterfall — {_truncate_label(title, 34)}",
            font=dict(size=15, color=_TEXT_COLOR),
            y=0.96,
        ),
        paper_bgcolor=_BG_PAPER,
        plot_bgcolor=_BG_PLOT,
        font=dict(color=_TEXT_COLOR, size=12),
        yaxis=dict(
            title="Alignment Score (0–100)",
            range=[0, min(115, max(50, stored_total + 18))],
            gridcolor=_GRID_COLOR,
        ),
        xaxis=dict(gridcolor=_GRID_COLOR, automargin=True),
        margin=dict(l=20, r=20, t=64, b=40),
        height=370,
        showlegend=False,
    )
    return fig, df


def build_skill_coverage_radar_pct_figure(
    occupation_detail: dict[str, Any] | None,
    candidate_skills: Sequence[str],
) -> tuple[go.Figure, pd.DataFrame] | None:
    """Build 0-100% category coverage radar comparing candidate skills vs role requirements."""
    if not occupation_detail:
        return None
    title = str(occupation_detail.get("title") or "Target Role")
    req_items = list(occupation_detail.get("essential_skills") or []) + list(
        occupation_detail.get("optional_skills") or []
    )
    if not req_items:
        return None

    cand_low = {str(s).strip().casefold() for s in candidate_skills if str(s).strip()}
    req_by_cat: dict[str, list[str]] = {}
    det_by_cat: dict[str, list[str]] = {}

    for item in req_items:
        lbl = str(item.get("preferred_label") or "")
        st_type = str(item.get("skill_type") or "")
        cat = classify_skill_category(lbl, lbl, st_type)
        req_by_cat.setdefault(cat, []).append(lbl)
        if lbl.casefold() in cand_low:
            det_by_cat.setdefault(cat, []).append(lbl)

    cats = sorted(req_by_cat.keys())
    if len(cats) < 3:
        # Ensure minimum 3 axes cleanly using standard domain buckets only when needed
        for extra in (
            "Programming Languages",
            "Databases & SQL",
            "Frameworks & APIs",
            "Cloud & Infrastructure",
        ):
            if extra not in cats and len(cats) < 3:
                cats.append(extra)
                req_by_cat.setdefault(extra, [])

    rows: list[dict[str, Any]] = []
    short_labels: list[str] = []
    cov_pcts: list[float] = []
    target_pcts: list[float] = []
    hovers: list[str] = []

    for c in cats:
        req_n = len(req_by_cat.get(c) or [])
        det_n = len(det_by_cat.get(c) or [])
        pct = round((det_n / req_n) * 100.0, 1) if req_n > 0 else 0.0
        cov_pcts.append(pct)
        target_pcts.append(100.0 if req_n > 0 else 0.0)
        short_labels.append(_truncate_label(c, 18))
        hovers.append(
            f"<b>{c}</b><br>Detected Coverage: {pct:.1f}% "
            f"({det_n}/{req_n} required/optional skills)<br>"
            "Note: Keyword overlap only, not proficiency."
        )
        rows.append(
            {
                "Skill Category": c,
                "Detected Count": det_n,
                "Role Requirement Count": req_n,
                "Coverage (%)": pct,
            }
        )

    fig = go.Figure()
    fig.add_trace(
        go.Scatterpolar(
            r=[*target_pcts, target_pcts[0]],
            theta=[*short_labels, short_labels[0]],
            fill="toself",
            name="Role Reference (100%)",
            line=dict(color="#2563EB", dash="dot"),
            fillcolor="rgba(37,99,235,0.08)",
            hoverinfo="skip",
        )
    )
    fig.add_trace(
        go.Scatterpolar(
            r=[*cov_pcts, cov_pcts[0]],
            theta=[*short_labels, short_labels[0]],
            fill="toself",
            name="Detected Skill Coverage (%)",
            line=dict(color="#6755E7", width=2.5),
            fillcolor="rgba(103,85,231,0.24)",
            hovertext=[*hovers, hovers[0]],
            hoverinfo="text",
        )
    )
    fig.update_layout(
        title=dict(
            text=f"Category Coverage Radar (%) — {_truncate_label(title, 30)}",
            font=dict(size=15, color=_TEXT_COLOR),
            y=0.97,
        ),
        paper_bgcolor=_BG_PAPER,
        polar=dict(
            bgcolor="#F8FAFC",
            radialaxis=dict(visible=True, range=[0, 100], ticksuffix="%", gridcolor=_GRID_COLOR),
            angularaxis=dict(gridcolor=_GRID_COLOR),
        ),
        font=dict(color=_TEXT_COLOR, size=11),
        margin=dict(l=72, r=76, t=68, b=46),
        height=400,
        legend=dict(orientation="h", yanchor="bottom", y=-0.22, xanchor="center", x=0.5),
    )
    return fig, pd.DataFrame(rows)


def build_career_skill_heatmap_figure(
    occupation_details: Sequence[dict[str, Any]],
    candidate_skills: Sequence[str],
    *,
    category_filter: str | None = None,
    max_skills: int = 16,
) -> tuple[go.Figure, pd.DataFrame] | None:
    """Build interactive Career x Skill matrix heatmap distinguishing matched vs missing tiers."""
    if not occupation_details:
        return None
    cand_low = {str(s).strip().casefold() for s in candidate_skills if str(s).strip()}

    skill_freq: Counter[str] = Counter()
    role_maps: list[tuple[str, dict[str, str]]] = []
    for det in occupation_details:
        r_title = str(det.get("title") or "Role")
        rel_map: dict[str, str] = {}
        for sk in det.get("essential_skills") or []:
            lbl = str(sk.get("preferred_label") or "")
            cat = classify_skill_category(lbl, lbl, str(sk.get("skill_type") or ""))
            if category_filter and category_filter != "All" and cat != category_filter:
                continue
            rel_map[lbl] = "essential"
            skill_freq[lbl] += 2
        for sk in det.get("optional_skills") or []:
            lbl = str(sk.get("preferred_label") or "")
            cat = classify_skill_category(lbl, lbl, str(sk.get("skill_type") or ""))
            if category_filter and category_filter != "All" and cat != category_filter:
                continue
            if lbl not in rel_map:
                rel_map[lbl] = "optional"
                skill_freq[lbl] += 1
        role_maps.append((r_title, rel_map))

    selected_skills = [lbl for lbl, _ in skill_freq.most_common(max(4, int(max_skills)))]
    if not selected_skills:
        return None

    y_roles = [_truncate_label(r_t, 30) for r_t, _ in role_maps][::-1]
    x_skills = [_truncate_label(sk, 18) for sk in selected_skills]
    z_vals: list[list[int]] = []
    hover_mat: list[list[str]] = []
    csv_rows: list[dict[str, Any]] = []

    for r_t, rel_map in reversed(role_maps):
        z_row: list[int] = []
        h_row: list[str] = []
        for sk in selected_skills:
            rel = rel_map.get(sk)
            detected = sk.casefold() in cand_low
            if rel == "essential" and detected:
                val, label = 3, "Matched Essential"
            elif rel == "optional" and detected:
                val, label = 2, "Matched Optional"
            elif rel == "optional":
                val, label = 1, "Missing Optional"
            elif rel == "essential":
                val, label = -1, "Missing Essential"
            else:
                val, label = 0, "Not Required"
            z_row.append(val)
            h_row.append(f"<b>{r_t}</b><br>Skill: {sk}<br>Status: {label}")
            csv_rows.append({"Career Role": r_t, "Skill": sk, "Matrix Code": val, "Status": label})
        z_vals.append(z_row)
        hover_mat.append(h_row)

    colorscale = [
        [0.0, "#FEE2E2"],
        [0.24, "#FCA5A5"],
        [0.25, "#F1F5F9"],
        [0.49, "#E2E8F0"],
        [0.50, "#FEF3C7"],
        [0.74, "#FCD34D"],
        [0.75, "#DDD6FE"],
        [0.99, "#22C55E"],
        [1.0, "#16A34A"],
    ]
    fig = go.Figure(
        data=go.Heatmap(
            z=z_vals,
            x=x_skills,
            y=y_roles,
            zmin=-1,
            zmax=3,
            colorscale=colorscale,
            text=hover_mat,
            hoverinfo="text",
            colorbar=dict(
                title="Status",
                tickvals=[-1, 0, 1, 2, 3],
                ticktext=[
                    "Missing Essential",
                    "Not Required",
                    "Missing Optional",
                    "Matched Optional",
                    "Matched Essential",
                ],
            ),
        )
    )
    fig.update_layout(
        title=dict(
            text="Career × Skill Requirement & Gap Heatmap",
            font=dict(size=15, color=_TEXT_COLOR),
            y=0.97,
        ),
        paper_bgcolor=_BG_PAPER,
        plot_bgcolor=_BG_PLOT,
        font=dict(color=_TEXT_COLOR, size=11),
        xaxis=dict(tickangle=-32, automargin=True),
        yaxis=dict(automargin=True),
        margin=dict(l=20, r=20, t=58, b=64),
        height=max(360, 38 * len(role_maps) + 140),
    )
    return fig, pd.DataFrame(csv_rows)


def build_enhanced_knowledge_graph_figure(
    occupation_detail: dict[str, Any] | None,
    *,
    related_roles: Sequence[str] = (),
    matched_skills: Sequence[str] = (),
    in_progress_skills: Sequence[str] = (),
    completed_skills: Sequence[str] = (),
    status_filter: str = "All",
    max_nodes_per_ring: int = 10,
    db_path: Any = None,
) -> tuple[go.Figure, pd.DataFrame] | None:
    """Build multi-entity Career Knowledge Graph: Role, Skills, Related Roles & Learning Links."""
    if not occupation_detail or not occupation_detail.get("title"):
        return None
    title = str(occupation_detail["title"])
    ess_list = list(occupation_detail.get("essential_skills") or [])[:max_nodes_per_ring]
    opt_list = list(occupation_detail.get("optional_skills") or [])[:max_nodes_per_ring]

    matched_set = {str(s).strip().casefold() for s in matched_skills if str(s).strip()}
    completed_set = {str(s).strip().casefold() for s in completed_skills if str(s).strip()}
    prog_set = {str(s).strip().casefold() for s in in_progress_skills if str(s).strip()}

    fig = go.Figure()
    edge_x: list[float | None] = []
    edge_y: list[float | None] = []
    csv_edges: list[dict[str, Any]] = []

    nodes: dict[str, dict[str, list[Any]]] = {
        "Target Role": {
            "x": [0.0],
            "y": [0.0],
            "text": [_truncate_label(title, 26)],
            "hover": [f"<b>{title}</b><br>Selected Career Goal"],
            "color": _CYAN,
            "symbol": "diamond",
            "size": 24,
        },
        "Matched / Completed": {
            "x": [],
            "y": [],
            "text": [],
            "hover": [],
            "color": _EMERALD,
            "symbol": "circle",
            "size": 14,
        },
        "In Progress": {
            "x": [],
            "y": [],
            "text": [],
            "hover": [],
            "color": "#2563EB",
            "symbol": "circle",
            "size": 14,
        },
        "Missing Essential": {
            "x": [],
            "y": [],
            "text": [],
            "hover": [],
            "color": _AMBER,
            "symbol": "circle",
            "size": 14,
        },
        "Missing Optional": {
            "x": [],
            "y": [],
            "text": [],
            "hover": [],
            "color": _SLATE,
            "symbol": "circle",
            "size": 11,
        },
        "Related Career Path": {
            "x": [],
            "y": [],
            "text": [],
            "hover": [],
            "color": _TEAL,
            "symbol": "square",
            "size": 15,
        },
        "Learning Resource": {
            "x": [],
            "y": [],
            "text": [],
            "hover": [],
            "color": "#EC4899",
            "symbol": "triangle-up",
            "size": 12,
        },
    }

    combined = [(s, "essential", 1.25) for s in ess_list] + [
        (s, "optional", 2.05) for s in opt_list
    ]
    n_skills = max(1, len(combined))
    res_seen: set[str] = set()

    for idx, (sk, rel_type, rad) in enumerate(combined):
        lbl = str(sk.get("preferred_label") or "Skill")
        low = lbl.casefold()
        if low in matched_set or low in completed_set:
            bucket = "Matched / Completed"
        elif low in prog_set:
            bucket = "In Progress"
        elif rel_type == "essential":
            bucket = "Missing Essential"
        else:
            bucket = "Missing Optional"

        if status_filter == "Matched Only" and bucket != "Matched / Completed":
            continue
        if status_filter == "Missing Essential" and bucket != "Missing Essential":
            continue

        ang = (2.0 * math.pi * idx) / n_skills
        sx, sy = round(rad * math.cos(ang), 4), round(rad * math.sin(ang), 4)
        edge_x.extend([0.0, sx, None])
        edge_y.extend([0.0, sy, None])
        nodes[bucket]["x"].append(sx)
        nodes[bucket]["y"].append(sy)
        nodes[bucket]["text"].append(_truncate_label(lbl, 18))
        nodes[bucket]["hover"].append(
            f"<b>{lbl}</b><br>Tier: {rel_type.title()}<br>Status: {bucket}"
        )
        csv_edges.append({"Source": title, "Relation": rel_type, "Target": lbl, "Status": bucket})

        if bucket in {"Missing Essential", "In Progress"}:
            res = lookup_official_learning_resource(lbl, db_path=db_path)
            if res and res[0] not in res_seen and len(res_seen) < 6:
                res_seen.add(res[0])
                rx, ry = round(sx * 1.42, 4), round(sy * 1.42, 4)
                edge_x.extend([sx, rx, None])
                edge_y.extend([sy, ry, None])
                nodes["Learning Resource"]["x"].append(rx)
                nodes["Learning Resource"]["y"].append(ry)
                nodes["Learning Resource"]["text"].append(_truncate_label(res[0], 18))
                nodes["Learning Resource"]["hover"].append(
                    f"<b>{res[0]}</b><br>For: {lbl}<br>URL: {res[1]}"
                )
                csv_edges.append(
                    {
                        "Source": lbl,
                        "Relation": "learning_resource",
                        "Target": res[0],
                        "Status": res[1],
                    }
                )

    for r_idx, rel_title in enumerate(list(related_roles)[:4]):
        ang = -0.35 + r_idx * (math.pi / 4.2)
        rx, ry = round(2.55 * math.cos(ang), 4), round(2.55 * math.sin(ang), 4)
        edge_x.extend([0.0, rx, None])
        edge_y.extend([0.0, ry, None])
        nodes["Related Career Path"]["x"].append(rx)
        nodes["Related Career Path"]["y"].append(ry)
        nodes["Related Career Path"]["text"].append(_truncate_label(rel_title, 22))
        nodes["Related Career Path"]["hover"].append(f"<b>Related IT Career</b><br>{rel_title}")
        csv_edges.append(
            {
                "Source": title,
                "Relation": "related_career",
                "Target": rel_title,
                "Status": "alternative",
            }
        )

    fig.add_trace(
        go.Scatter(
            x=edge_x,
            y=edge_y,
            mode="lines",
            line=dict(width=1.2, color="rgba(100,116,139,0.35)"),
            hoverinfo="skip",
            showlegend=False,
        )
    )
    for b_name, nd in nodes.items():
        if not nd["x"]:
            continue
        fig.add_trace(
            go.Scatter(
                x=nd["x"],
                y=nd["y"],
                mode="markers+text",
                marker=dict(
                    size=nd["size"],
                    color=nd["color"],
                    symbol=nd["symbol"],
                    line=dict(width=1.5, color="#FFFFFF"),
                ),
                text=nd["text"],
                textposition="top center",
                textfont=dict(size=10, color=_TEXT_COLOR),
                hovertext=nd["hover"],
                hoverinfo="text",
                name=b_name,
            )
        )

    fig.update_layout(
        title=dict(
            text=f"Interactive Career Knowledge Network — {_truncate_label(title, 32)}",
            font=dict(size=15, color=_TEXT_COLOR),
            y=0.97,
        ),
        paper_bgcolor=_BG_PAPER,
        plot_bgcolor=_BG_PLOT,
        font=dict(color=_TEXT_COLOR, size=11),
        xaxis=dict(showgrid=False, zeroline=False, showticklabels=False, range=[-3.1, 3.1]),
        yaxis=dict(showgrid=False, zeroline=False, showticklabels=False, range=[-3.0, 3.1]),
        margin=dict(l=12, r=12, t=64, b=24),
        height=540,
        dragmode="pan",
        legend=dict(orientation="h", yanchor="bottom", y=-0.08, xanchor="center", x=0.5),
    )
    return fig, pd.DataFrame(csv_edges)


def build_career_path_sankey_figure(
    recommendations: Sequence[dict[str, Any]],
    candidate_skills: Sequence[str],
    *,
    top_k: int = 6,
) -> tuple[go.Figure, pd.DataFrame] | None:
    """Build Plotly Sankey flowing Detected Skills -> Skill Categories -> Career Roles."""
    recs = list(recommendations)[: max(1, int(top_k))]
    if not recs or not candidate_skills:
        return None

    skill_to_cat: dict[str, str] = {}
    link_sc: Counter[tuple[str, str]] = Counter()
    link_cr: Counter[tuple[str, str]] = Counter()

    for rec in recs:
        r_title = str(rec.get("occupation_title") or "Role")
        for sk in list(rec.get("matched_skills") or [])[:10]:
            s_name = str(sk).strip()
            if not s_name:
                continue
            cat = skill_to_cat.setdefault(s_name, classify_skill_category(s_name, s_name, ""))
            link_sc[(s_name, cat)] += 1
            link_cr[(cat, r_title)] += 1

    if not link_sc or not link_cr:
        return None

    skills_nodes = sorted({s for s, _ in link_sc})[:14]
    valid_sc = {(s, c): w for (s, c), w in link_sc.items() if s in skills_nodes}
    cat_nodes = sorted({c for _, c in valid_sc})
    role_nodes = sorted({r for c, r in link_cr if c in cat_nodes})

    labels = [*skills_nodes, *cat_nodes, *role_nodes]
    idx_map = {lbl: i for i, lbl in enumerate(labels)}

    node_colors = (
        ["#6755E7"] * len(skills_nodes)
        + ["#14B8A6"] * len(cat_nodes)
        + ["#2563EB"] * len(role_nodes)
    )

    sources: list[int] = []
    targets: list[int] = []
    values: list[int] = []
    csv_rows: list[dict[str, Any]] = []

    for (sk, cat), w in sorted(valid_sc.items()):
        sources.append(idx_map[sk])
        targets.append(idx_map[cat])
        values.append(w)
        csv_rows.append({"Stage From": sk, "Stage To": cat, "Connection Weight": w})
    for (cat, role), w in sorted(link_cr.items()):
        if cat in idx_map and role in idx_map:
            sources.append(idx_map[cat])
            targets.append(idx_map[role])
            values.append(w)
            csv_rows.append({"Stage From": cat, "Stage To": role, "Connection Weight": w})

    fig = go.Figure(
        data=[
            go.Sankey(
                node=dict(
                    pad=14,
                    thickness=16,
                    line=dict(color="#FFFFFF", width=0.8),
                    label=labels,
                    color=node_colors,
                ),
                link=dict(
                    source=sources, target=targets, value=values, color="rgba(103,85,231,0.22)"
                ),
            )
        ]
    )
    fig.update_layout(
        title=dict(
            text="Transferable Skill -> Category -> Career Flow (Sankey)",
            font=dict(size=15, color=_TEXT_COLOR),
            y=0.97,
        ),
        paper_bgcolor=_BG_PAPER,
        font=dict(color=_TEXT_COLOR, size=11),
        margin=dict(l=16, r=16, t=54, b=24),
        height=430,
    )
    return fig, pd.DataFrame(csv_rows)


def build_readiness_timeline_figure(
    readiness_history: Sequence[dict[str, Any]],
    roadmap_items: Sequence[dict[str, Any]] = (),
    assessments: Sequence[dict[str, Any]] = (),
) -> tuple[go.Figure, pd.DataFrame] | None:
    """Build historical Career Readiness & Coverage timeline strictly from saved snapshots."""
    if not readiness_history and not assessments:
        return None

    ordered = list(reversed(list(readiness_history)))
    if not ordered:
        return None

    done_count = sum(1 for item in roadmap_items if item.get("status") == "completed")
    times = [str(r.get("computed_at") or "")[:19].replace("T", " ") for r in ordered]
    scores = [float(r.get("readiness_score") or 0.0) for r in ordered]
    req_cov = [round(float(r.get("required_skill_coverage") or 0.0) * 100.0, 1) for r in ordered]
    opt_cov = [round(float(r.get("optional_skill_coverage") or 0.0) * 100.0, 1) for r in ordered]

    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=times,
            y=scores,
            mode="lines+markers",
            name="Career Readiness Score (0–100)",
            line=dict(color="#6755E7", width=3),
            marker=dict(size=8),
        )
    )
    fig.add_trace(
        go.Scatter(
            x=times,
            y=req_cov,
            mode="lines+markers",
            name="Required Skill Coverage (%)",
            line=dict(color=_EMERALD, width=2, dash="dash"),
            marker=dict(size=6),
        )
    )
    fig.add_trace(
        go.Scatter(
            x=times,
            y=opt_cov,
            mode="lines+markers",
            name="Optional Skill Coverage (%)",
            line=dict(color=_TEAL, width=2, dash="dot"),
            marker=dict(size=6),
        )
    )
    if assessments:
        a_times = [
            str(a.get("assessed_at") or "")[:19].replace("T", " ")
            for a in reversed(list(assessments))
        ]
        a_scores = [round(float(a.get("score_pct") or 0.0), 1) for a in reversed(list(assessments))]
        fig.add_trace(
            go.Scatter(
                x=a_times,
                y=a_scores,
                mode="markers",
                name=f"Skill Assessments ({len(assessments)})",
                marker=dict(color=_AMBER, size=10, symbol="diamond"),
            )
        )

    fig.update_layout(
        title=dict(
            text=(
                f"Readiness & Coverage History ({len(ordered)} snapshot(s), "
                f"{done_count} completed milestones)"
            ),
            font=dict(size=15, color=_TEXT_COLOR),
            y=0.96,
        ),
        paper_bgcolor=_BG_PAPER,
        plot_bgcolor=_BG_PLOT,
        font=dict(color=_TEXT_COLOR, size=11),
        yaxis=dict(title="Score / Coverage (%)", range=[0, 105], gridcolor=_GRID_COLOR),
        xaxis=dict(title="Saved Snapshot Timestamp (UTC)", gridcolor=_GRID_COLOR, automargin=True),
        margin=dict(l=20, r=20, t=72, b=40),
        height=380,
        legend=dict(orientation="h", yanchor="bottom", y=1.01, xanchor="left", x=0.0),
    )
    df = pd.DataFrame(
        [
            {
                "Timestamp": t,
                "Readiness Score": s,
                "Required Coverage (%)": rq,
                "Optional Coverage (%)": op,
            }
            for t, s, rq, op in zip(times, scores, req_cov, opt_cov, strict=False)
        ]
    )
    return fig, df


def build_learning_progress_sunburst_figure(
    occupation_title: str,
    roadmap_items: Sequence[dict[str, Any]],
) -> tuple[go.Figure, pd.DataFrame] | None:
    """Build Sunburst: Career Goal -> Skill Category -> Skill -> Milestone Status."""
    if not roadmap_items:
        return None

    goal_node = _truncate_label(occupation_title or "Career Goal", 28)
    ids: list[str] = ["goal"]
    labels: list[str] = [goal_node]
    parents: list[str] = [""]
    values: list[int] = [sum(max(1, int(it.get("estimated_hours") or 8)) for it in roadmap_items)]
    colors: list[str] = ["#F0EFFF"]

    seen_cats: dict[str, int] = {}
    for it in roadmap_items:
        s_name = str(it.get("skill_name") or "Skill")
        cat = classify_skill_category(s_name, s_name, str(it.get("skill_type") or ""))
        hrs = max(1, int(it.get("estimated_hours") or 8))
        seen_cats[cat] = seen_cats.get(cat, 0) + hrs

    for cat, hrs in sorted(seen_cats.items()):
        cid = f"cat::{cat}"
        ids.append(cid)
        labels.append(_truncate_label(cat, 22))
        parents.append("goal")
        values.append(hrs)
        colors.append("#DDD6FE")

    csv_rows: list[dict[str, Any]] = []
    status_palette = {"completed": _EMERALD, "in_progress": "#6755E7", "not_started": _AMBER}
    status_names = {
        "completed": "Completed",
        "in_progress": "In Progress",
        "not_started": "Pending",
    }

    for idx, it in enumerate(roadmap_items):
        s_name = str(it.get("skill_name") or "Skill")
        cat = classify_skill_category(s_name, s_name, str(it.get("skill_type") or ""))
        hrs = max(1, int(it.get("estimated_hours") or 8))
        st_code = str(it.get("status") or "not_started")
        sk_id = f"sk::{idx}::{s_name}"
        ms_id = f"ms::{idx}::{s_name}"
        ids.extend([sk_id, ms_id])
        labels.extend(
            [_truncate_label(s_name, 20), f"{status_names.get(st_code, 'Pending')} ({hrs}h)"]
        )
        parents.extend([f"cat::{cat}", sk_id])
        values.extend([hrs, hrs])
        col = status_palette.get(st_code, _AMBER)
        colors.extend([col, col])
        csv_rows.append(
            {
                "Career Goal": occupation_title,
                "Skill Category": cat,
                "Skill": s_name,
                "Status": status_names.get(st_code, "Pending"),
                "Estimated Hours": hrs,
            }
        )

    fig = go.Figure(
        go.Sunburst(
            ids=ids,
            labels=labels,
            parents=parents,
            values=values,
            branchvalues="total",
            marker=dict(colors=colors, line=dict(color="#FFFFFF", width=1.2)),
            hovertemplate="%{label}<br>Study Effort: %{value} hrs<extra></extra>",
        )
    )
    fig.update_layout(
        title=dict(
            text="Hierarchical Learning Roadmap Progress (Sunburst)",
            font=dict(size=15, color=_TEXT_COLOR),
            y=0.97,
        ),
        paper_bgcolor=_BG_PAPER,
        font=dict(color=_TEXT_COLOR, size=11),
        margin=dict(l=12, r=12, t=54, b=16),
        height=440,
    )
    return fig, pd.DataFrame(csv_rows)


def build_skill_demand_treemap_figure(
    vacancies: Sequence[NormalizedVacancy],
    vocab_labels: Sequence[str],
    *,
    top_n: int = 24,
) -> tuple[go.Figure, pd.DataFrame] | None:
    """Build IT Skill Demand Treemap strictly from filtered genuine vacancies."""
    if not vacancies or not vocab_labels:
        return None
    counts = summarize_market_skills(vacancies, vocab_labels, top_n=top_n)
    if not counts:
        return None

    cat_totals: Counter[str] = Counter()
    for sk, cnt in counts:
        cat_totals[classify_skill_category(sk, sk, "")] += cnt

    ids = ["market_root"]
    labels = [f"Genuine Listings ({len(vacancies)})"]
    parents = [""]
    values = [sum(cnt for _, cnt in counts)]

    for cat, tot in sorted(cat_totals.items()):
        ids.append(f"cat::{cat}")
        labels.append(cat)
        parents.append("market_root")
        values.append(tot)

    csv_rows: list[dict[str, Any]] = []
    for sk, cnt in counts:
        cat = classify_skill_category(sk, sk, "")
        ids.append(f"sk::{cat}::{sk}")
        labels.append(sk)
        parents.append(f"cat::{cat}")
        values.append(cnt)
        csv_rows.append({"Skill Category": cat, "Skill": sk, "Listing Mentions": cnt})

    fig = go.Figure(
        go.Treemap(
            ids=ids,
            labels=labels,
            parents=parents,
            values=values,
            branchvalues="total",
            marker=dict(colorscale=[[0, "#EDE9FE"], [0.5, "#8B5CF6"], [1, "#5B21B6"]]),
            hovertemplate="%{label}<br>Genuine Mentions: %{value}<extra></extra>",
        )
    )
    fig.update_layout(
        title=dict(
            text=f"IT Skill Demand Treemap (N={len(vacancies)} Genuine Listings)",
            font=dict(size=15, color=_TEXT_COLOR),
            y=0.97,
        ),
        paper_bgcolor=_BG_PAPER,
        font=dict(color=_TEXT_COLOR, size=11),
        margin=dict(l=12, r=12, t=52, b=16),
        height=410,
    )
    return fig, pd.DataFrame(csv_rows)


def _count_role_matching_vacancies(
    rec: dict[str, Any],
    vacancies: Sequence[NormalizedVacancy],
) -> int:
    title_tokens = {
        tok
        for tok in str(rec.get("occupation_title") or "").lower().split()
        if len(tok) >= 4 and tok not in {"and", "with", "india", "track", "engineer", "developer"}
    }
    role_skills = list(rec.get("matched_skills") or []) + list(
        rec.get("missing_essential_skills") or []
    )
    hits = 0
    for vac in vacancies:
        overlap = score_vacancy_skill_overlap(vac, role_skills[:12])
        title_low = vac.title.lower()
        if len(overlap) >= 2 or any(tok in title_low for tok in title_tokens):
            hits += 1
    return hits


def build_career_opportunity_matrix_figure(
    recommendations: Sequence[dict[str, Any]],
    vacancies: Sequence[NormalizedVacancy],
    *,
    top_k: int = 10,
) -> tuple[go.Figure, pd.DataFrame] | None:
    """Build Alignment vs Genuine Listing Demand Matrix bubble scatter."""
    recs = list(recommendations)[: max(1, int(top_k))]
    if not recs or not vacancies:
        return None

    rows: list[dict[str, Any]] = []
    for rec in recs:
        role = str(rec.get("occupation_title") or "Role")
        dom = str(rec.get("category_name") or "Software Development")
        align = round(float(rec.get("overall_match_score") or 0.0), 2)
        miss_n = len(rec.get("missing_essential_skills") or [])
        relevant_n = _count_role_matching_vacancies(rec, vacancies)
        demand_pct = round((relevant_n / max(1, len(vacancies))) * 100.0, 1)
        rows.append(
            {
                "Role": role,
                "Domain": dom,
                "Alignment Score": align,
                "Missing Essential Skills": miss_n,
                "Relevant Listings": relevant_n,
                "Observed Demand (%)": demand_pct,
            }
        )

    df = pd.DataFrame(rows)
    fig = go.Figure()
    for dom in sorted(df["Domain"].unique()):
        sub = df[df["Domain"] == dom]
        fig.add_trace(
            go.Scatter(
                x=sub["Alignment Score"],
                y=sub["Observed Demand (%)"],
                mode="markers+text",
                name=dom,
                text=[_truncate_label(r, 18) for r in sub["Role"]],
                textposition="top center",
                marker=dict(
                    size=[max(14, min(46, 12 + int(c) * 4)) for c in sub["Relevant Listings"]],
                    opacity=0.82,
                    line=dict(width=1.5, color="#FFFFFF"),
                ),
                customdata=list(
                    zip(
                        sub["Role"],
                        sub["Relevant Listings"],
                        sub["Missing Essential Skills"],
                        strict=False,
                    )
                ),
                hovertemplate=(
                    "<b>%{customdata[0]}</b><br>"
                    "Alignment: %{x:.1f}/100<br>"
                    "Observed Demand: %{y:.1f}% (%{customdata[1]} listings)<br>"
                    "Missing Essential: %{customdata[2]}<extra></extra>"
                ),
            )
        )

    fig.update_layout(
        title=dict(
            text="Career Opportunity Matrix (Alignment vs. Observed Listing Demand)",
            font=dict(size=15, color=_TEXT_COLOR),
            y=0.97,
        ),
        paper_bgcolor=_BG_PAPER,
        plot_bgcolor=_BG_PLOT,
        font=dict(color=_TEXT_COLOR, size=11),
        xaxis=dict(
            title="Personalized Career Alignment (0–100)", range=[0, 105], gridcolor=_GRID_COLOR
        ),
        yaxis=dict(title="Observed Listing Share (%)", range=[-5, 105], gridcolor=_GRID_COLOR),
        margin=dict(l=20, r=20, t=70, b=40),
        height=440,
        legend=dict(orientation="h", yanchor="bottom", y=-0.24, xanchor="center", x=0.5),
    )
    return fig, df


def build_india_it_job_map_figure(
    vacancies: Sequence[NormalizedVacancy],
) -> tuple[go.Figure, pd.DataFrame] | None:
    """Plot genuine listing counts across Indian IT cities with verified coordinates only."""
    if not vacancies:
        return None
    city_counts: Counter[str] = Counter()
    canonical_names: dict[str, str] = {}
    for vac in vacancies:
        raw_city = " ".join(str(vac.city or vac.location_raw or "").split())
        if not raw_city:
            continue
        low = raw_city.split(",")[0].strip().lower()
        if low in _INDIAN_CITY_COORDS:
            city_counts[low] += 1
            canonical_names.setdefault(low, raw_city.split(",")[0].strip().title())

    if not city_counts:
        return None

    rows = []
    for key, cnt in city_counts.most_common():
        lat, lon = _INDIAN_CITY_COORDS[key]
        rows.append(
            {"City": canonical_names[key], "Latitude": lat, "Longitude": lon, "Listings": cnt}
        )

    df = pd.DataFrame(rows)
    fig = go.Figure(
        go.Scattergeo(
            lat=df["Latitude"],
            lon=df["Longitude"],
            text=[f"{r['City']}: {r['Listings']}" for r in rows],
            mode="markers+text",
            textposition="top center",
            marker=dict(
                size=[max(11, min(38, 9 + int(c) * 3)) for c in df["Listings"]],
                color="#6755E7",
                line=dict(width=1.5, color="#FFFFFF"),
                opacity=0.88,
            ),
            hovertemplate="<b>%{text} listing(s)</b><extra></extra>",
        )
    )
    fig.update_geos(
        scope="asia",
        center=dict(lat=21.5, lon=79.0),
        projection_scale=3.6,
        showland=True,
        landcolor="#EEF2FF",
        countrycolor="#CBD5E1",
        showcountries=True,
        bgcolor=_BG_PAPER,
    )
    fig.update_layout(
        title=dict(
            text="India IT Verified Job Listing Distribution Map",
            font=dict(size=15, color=_TEXT_COLOR),
            y=0.97,
        ),
        paper_bgcolor=_BG_PAPER,
        font=dict(color=_TEXT_COLOR, size=11),
        margin=dict(l=12, r=12, t=52, b=16),
        height=430,
    )
    return fig, df


def build_3d_career_comparison_figure(
    recommendations: Sequence[dict[str, Any]],
    vacancies: Sequence[NormalizedVacancy],
    *,
    top_k: int = 10,
) -> tuple[go.Figure, pd.DataFrame] | None:
    """Build lightweight Plotly 3D Scatter: Alignment x Missing Essential Skills x Job Demand."""
    recs = list(recommendations)[: max(1, int(top_k))]
    if len(recs) < 2:
        return None

    rows: list[dict[str, Any]] = []
    for rec in recs:
        role = str(rec.get("occupation_title") or "Role")
        align = round(float(rec.get("overall_match_score") or 0.0), 2)
        miss = len(rec.get("missing_essential_skills") or [])
        rel_n = _count_role_matching_vacancies(rec, vacancies)
        rows.append(
            {
                "Role": role,
                "Domain": str(rec.get("category_name") or "Software Development"),
                "Alignment": align,
                "Missing Essential": miss,
                "Observed Listings": rel_n,
            }
        )

    df = pd.DataFrame(rows)
    fig = go.Figure(
        data=[
            go.Scatter3d(
                x=df["Alignment"],
                y=df["Missing Essential"],
                z=df["Observed Listings"],
                mode="markers+text",
                text=[_truncate_label(r, 16) for r in df["Role"]],
                marker=dict(size=8, color=df["Alignment"], colorscale="Viridis", opacity=0.88),
                customdata=list(zip(df["Role"], df["Domain"], strict=False)),
                hovertemplate=(
                    "<b>%{customdata[0]}</b> (%{customdata[1]})<br>"
                    "Alignment: %{x:.1f}/100<br>"
                    "Missing Essential: %{y}<br>"
                    "Observed Listings: %{z}<extra></extra>"
                ),
            )
        ]
    )
    fig.update_layout(
        title=dict(
            text="Optional 3D Career Explorer (Drag to Rotate)",
            font=dict(size=15, color=_TEXT_COLOR),
            y=0.97,
        ),
        scene=dict(
            xaxis_title="Alignment (0–100)",
            yaxis_title="Missing Essential",
            zaxis_title="Observed Listings",
            bgcolor=_BG_PLOT,
        ),
        paper_bgcolor=_BG_PAPER,
        font=dict(color=_TEXT_COLOR, size=11),
        margin=dict(l=12, r=12, t=54, b=16),
        height=470,
    )
    return fig, df
