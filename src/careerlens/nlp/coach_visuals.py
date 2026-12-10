"""Structured visual intelligence planner, schema validator, and SVG diagram renderer."""

from __future__ import annotations

import base64
import html
import json
import math
import re
from collections import defaultdict, deque
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

VisualizationType = Literal[
    "none",
    "roadmap",
    "flowchart",
    "architecture",
    "decision_tree",
    "er_diagram",
    "sequence",
    "comparison_table",
    "timeline",
    "checklist",
    "skill_gap_chart",
    "career_comparison_chart",
    "knowledge_graph",
    "job_cards",
    "code",
]

DiagramKind = Literal[
    "flowchart",
    "architecture",
    "decision_tree",
    "er_diagram",
    "sequence",
    "career_progression",
    "skill_dependency",
]

NodeShape = Literal["box", "decision", "pill", "database"]
NodeTone = Literal["primary", "lavender", "emerald", "amber", "slate"]
EdgeStyle = Literal["solid", "dashed"]
PhaseIcon = Literal[
    "compass",
    "code",
    "layers",
    "database",
    "shield",
    "rocket",
    "briefcase",
    "target",
]
ChecklistPriority = Literal["High", "Medium", "Core"]

_UNSAFE_MARKUP_RE = re.compile(
    r"(<\s*/?\s*(script|iframe|object|embed|svg|style|link|meta|base|form)\b"
    r"|javascript\s*:|vbscript\s*:|data\s*:\s*text/html|on[a-z]{2,20}\s*=)",
    re.IGNORECASE,
)
_HTML_TAG_RE = re.compile(r"<[^>]{1,120}>")


def sanitize_visual_text(value: Any, max_len: int = 240) -> str:
    """Strip unsafe script/HTML patterns cleanly from visual text fields."""
    if value is None:
        return ""
    raw = str(value)
    if _UNSAFE_MARKUP_RE.search(raw):
        raw = _UNSAFE_MARKUP_RE.sub("", raw)
    raw = _HTML_TAG_RE.sub("", raw)
    cleaned = " ".join(raw.strip().split())
    return cleaned[:max_len]


def has_unsafe_markup(value: Any) -> bool:
    """Detect whether arbitrary string attempts script/HTML/URI injection."""
    if value is None:
        return False
    return bool(_UNSAFE_MARKUP_RE.search(str(value)))


def _safe_id(value: Any, fallback: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(value or "").strip()).strip("_")
    return (cleaned[:40] or fallback).lower()


# ---------------------------------------------------------------------------
# Controlled Gemini Structured Output & Persisted Visual Payload Schemas
# ---------------------------------------------------------------------------


class DiagramNodeSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    label: str
    subtitle: str = ""
    group: str = ""
    shape: NodeShape = "box"
    tone: NodeTone = "lavender"


class DiagramEdgeSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    source: str
    target: str
    label: str = ""
    style: EdgeStyle = "solid"


class ErAttributeSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    type_label: str = ""
    key: str = ""  # "", "PK", "FK", or "UK" (kept as plain str for Gemini JSON Schema compatibility)


class ErEntitySpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    name: str
    attributes: list[ErAttributeSpec] = Field(default_factory=list)


class ErRelationSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    source: str
    target: str
    cardinality: str = "1:N"
    label: str = ""


class DiagramSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    diagram_kind: DiagramKind = "flowchart"
    title: str = "Visual Diagram"
    direction: Literal["LR", "TD"] = "LR"
    nodes: list[DiagramNodeSpec] = Field(default_factory=list)
    edges: list[DiagramEdgeSpec] = Field(default_factory=list)
    entities: list[ErEntitySpec] = Field(default_factory=list)
    relations: list[ErRelationSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_structure(self) -> DiagramSpec:
        self.title = sanitize_visual_text(self.title, 120) or "Visual Diagram"
        if self.diagram_kind == "er_diagram":
            if len(self.entities) < 2 and len(self.nodes) >= 2:
                # Promote simple entity nodes if model emitted nodes instead of entities
                self.entities = [
                    ErEntitySpec(
                        id=_safe_id(n.id, f"e{i}"),
                        name=sanitize_visual_text(n.label, 50),
                        attributes=[
                            ErAttributeSpec(
                                name="id",
                                type_label="INTEGER",
                                key="PK",
                            ),
                            ErAttributeSpec(
                                name=sanitize_visual_text(n.subtitle or "details", 40),
                                type_label="TEXT",
                            ),
                        ],
                    )
                    for i, n in enumerate(self.nodes[:8], start=1)
                ]
                self.relations = [
                    ErRelationSpec(
                        source=_safe_id(e.source, "e1"),
                        target=_safe_id(e.target, "e2"),
                        cardinality="1:N",
                        label=sanitize_visual_text(e.label, 40),
                    )
                    for e in self.edges[:16]
                ]
            clean_entities: list[ErEntitySpec] = []
            entity_ids: set[str] = set()
            for idx, ent in enumerate(self.entities[:8], start=1):
                if has_unsafe_markup(ent.name):
                    raise ValueError("Unsafe markup rejected in ER entity.")
                eid = _safe_id(ent.id, f"entity_{idx}")
                ename = sanitize_visual_text(ent.name, 48)
                if not ename or eid in entity_ids:
                    continue
                entity_ids.add(eid)
                attrs: list[ErAttributeSpec] = []
                for attr in ent.attributes[:8]:
                    if has_unsafe_markup(attr.name) or has_unsafe_markup(attr.type_label):
                        raise ValueError("Unsafe markup rejected in ER attribute.")
                    aname = sanitize_visual_text(attr.name, 42)
                    raw_key = str(attr.key or "").strip().upper()
                    safe_key = raw_key if raw_key in {"PK", "FK", "UK"} else ""
                    if aname:
                        attrs.append(
                            ErAttributeSpec(
                                name=aname,
                                type_label=sanitize_visual_text(attr.type_label, 24),
                                key=safe_key,
                            )
                        )
                clean_entities.append(ErEntitySpec(id=eid, name=ename, attributes=attrs))
            if len(clean_entities) < 2:
                raise ValueError("ER diagram requires at least 2 valid entities.")
            clean_rels: list[ErRelationSpec] = []
            for rel in self.relations[:18]:
                src = _safe_id(rel.source, "")
                tgt = _safe_id(rel.target, "")
                if src not in entity_ids or tgt not in entity_ids:
                    raise ValueError("ER relationship references unknown entity ID.")
                if has_unsafe_markup(rel.label) or has_unsafe_markup(rel.cardinality):
                    raise ValueError("Unsafe markup rejected in ER relation.")
                clean_rels.append(
                    ErRelationSpec(
                        source=src,
                        target=tgt,
                        cardinality=sanitize_visual_text(rel.cardinality or "1:N", 16) or "1:N",
                        label=sanitize_visual_text(rel.label, 48),
                    )
                )
            self.entities = clean_entities
            self.relations = clean_rels
            return self

        clean_nodes: list[DiagramNodeSpec] = []
        node_ids: set[str] = set()
        for idx, node in enumerate(self.nodes[:14], start=1):
            if has_unsafe_markup(node.label) or has_unsafe_markup(node.subtitle):
                raise ValueError("Unsafe markup rejected in diagram node.")
            nid = _safe_id(node.id, f"n{idx}")
            lbl = sanitize_visual_text(node.label, 64)
            if not lbl or nid in node_ids:
                continue
            node_ids.add(nid)
            clean_nodes.append(
                DiagramNodeSpec(
                    id=nid,
                    label=lbl,
                    subtitle=sanitize_visual_text(node.subtitle, 56),
                    group=sanitize_visual_text(node.group, 36),
                    shape=node.shape,
                    tone=node.tone,
                )
            )
        if len(clean_nodes) < 2:
            raise ValueError("Diagram requires at least 2 valid nodes.")

        clean_edges: list[DiagramEdgeSpec] = []
        for edge in self.edges[:28]:
            src = _safe_id(edge.source, "")
            tgt = _safe_id(edge.target, "")
            if src not in node_ids or tgt not in node_ids:
                raise ValueError(f"Diagram edge references unknown node ({src} -> {tgt}).")
            if has_unsafe_markup(edge.label):
                raise ValueError("Unsafe markup rejected in diagram edge.")
            clean_edges.append(
                DiagramEdgeSpec(
                    source=src,
                    target=tgt,
                    label=sanitize_visual_text(edge.label, 48),
                    style=edge.style,
                )
            )
        self.nodes = clean_nodes
        self.edges = clean_edges
        return self


class RoadmapPhaseSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    phase_number: int = 1
    title: str
    duration_label: str = "Suggested: Weeks 1-2"
    icon: PhaseIcon = "layers"
    summary: str = ""
    prerequisites: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    technologies: list[str] = Field(default_factory=list)
    exercises: list[str] = Field(default_factory=list)
    projects: list[str] = Field(default_factory=list)
    milestones: list[str] = Field(default_factory=list)


class RoadmapVisualSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    career_objective: str
    current_level: str = "Beginner / Student"
    suggested_duration: str = "90 Days (Suggested)"
    target_occupation_hint: str = ""
    phases: list[RoadmapPhaseSpec] = Field(default_factory=list)
    interview_prep: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_roadmap(self) -> RoadmapVisualSpec:
        self.career_objective = sanitize_visual_text(self.career_objective, 160)
        self.current_level = sanitize_visual_text(self.current_level, 80) or "Beginner"
        self.suggested_duration = (
            sanitize_visual_text(self.suggested_duration, 80) or "90 Days (Suggested)"
        )
        self.target_occupation_hint = sanitize_visual_text(self.target_occupation_hint, 100)
        if not self.career_objective or len(self.phases) < 2:
            raise ValueError("Visual roadmap requires a career_objective and >= 2 phases.")
        cleaned_phases: list[RoadmapPhaseSpec] = []
        for idx, ph in enumerate(self.phases[:8], start=1):
            if has_unsafe_markup(ph.title) or has_unsafe_markup(ph.summary):
                raise ValueError("Unsafe markup rejected in roadmap phase.")
            ptitle = sanitize_visual_text(ph.title, 90)
            if not ptitle:
                continue
            cleaned_phases.append(
                RoadmapPhaseSpec(
                    phase_number=idx,
                    title=ptitle,
                    duration_label=sanitize_visual_text(ph.duration_label, 60)
                    or f"Phase {idx} (Suggested)",
                    icon=ph.icon,
                    summary=sanitize_visual_text(ph.summary, 240),
                    prerequisites=[
                        s for x in ph.prerequisites[:5] if (s := sanitize_visual_text(x, 80))
                    ],
                    skills=[s for x in ph.skills[:8] if (s := sanitize_visual_text(x, 60))],
                    technologies=[
                        s for x in ph.technologies[:8] if (s := sanitize_visual_text(x, 60))
                    ],
                    exercises=[
                        s for x in ph.exercises[:5] if (s := sanitize_visual_text(x, 120))
                    ],
                    projects=[
                        s for x in ph.projects[:4] if (s := sanitize_visual_text(x, 140))
                    ],
                    milestones=[
                        s for x in ph.milestones[:5] if (s := sanitize_visual_text(x, 140))
                    ],
                )
            )
        if len(cleaned_phases) < 2:
            raise ValueError("Roadmap validation left fewer than 2 valid phases.")
        self.phases = cleaned_phases
        self.interview_prep = [
            s for x in self.interview_prep[:6] if (s := sanitize_visual_text(x, 140))
        ]
        self.next_steps = [
            s for x in self.next_steps[:6] if (s := sanitize_visual_text(x, 140))
        ]
        return self


class TableSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    columns: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)
    footnote: str = ""

    @model_validator(mode="after")
    def _validate_table(self) -> TableSpec:
        cols = [s for c in self.columns[:8] if (s := sanitize_visual_text(c, 56))]
        if len(cols) < 2:
            raise ValueError("Comparison table requires at least 2 columns.")
        clean_rows: list[list[str]] = []
        for row in self.rows[:20]:
            if not isinstance(row, list):
                continue
            vals = [sanitize_visual_text(cell, 160) for cell in row[: len(cols)]]
            while len(vals) < len(cols):
                vals.append("")
            if any(vals):
                clean_rows.append(vals)
        if not clean_rows:
            raise ValueError("Comparison table requires at least 1 non-empty row.")
        self.columns = cols
        self.rows = clean_rows
        self.footnote = sanitize_visual_text(self.footnote, 200)
        return self


class TimelineStepSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    period: str
    title: str
    focus: str = ""
    deliverables: list[str] = Field(default_factory=list)


class TimelineSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    total_duration: str = "Suggested Learning Timeline"
    is_suggested_duration: bool = True
    steps: list[TimelineStepSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_timeline(self) -> TimelineSpec:
        self.total_duration = (
            sanitize_visual_text(self.total_duration, 90) or "Suggested Learning Timeline"
        )
        clean_steps: list[TimelineStepSpec] = []
        for step in self.steps[:12]:
            period = sanitize_visual_text(step.period, 48)
            title = sanitize_visual_text(step.title, 90)
            if period and title:
                clean_steps.append(
                    TimelineStepSpec(
                        period=period,
                        title=title,
                        focus=sanitize_visual_text(step.focus, 200),
                        deliverables=[
                            s
                            for d in step.deliverables[:4]
                            if (s := sanitize_visual_text(d, 100))
                        ],
                    )
                )
        if len(clean_steps) < 2:
            raise ValueError("Timeline requires at least 2 milestones.")
        self.steps = clean_steps
        return self


class ChecklistItemSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = ""
    label: str
    priority: ChecklistPriority = "Core"
    detail: str = ""
    checked: bool = False  # Always initialized unchecked until user clicks


class ChecklistSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    category: str = "Preparation Checklist"
    items: list[ChecklistItemSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_checklist(self) -> ChecklistSpec:
        self.category = sanitize_visual_text(self.category, 90) or "Preparation Checklist"
        clean_items: list[ChecklistItemSpec] = []
        seen_ids: set[str] = set()
        for idx, item in enumerate(self.items[:18], start=1):
            lbl = sanitize_visual_text(item.label, 140)
            if not lbl or has_unsafe_markup(item.label) or has_unsafe_markup(item.detail):
                continue
            cid = _safe_id(item.id or f"chk_{idx}", f"chk_{idx}")
            if cid in seen_ids:
                cid = f"chk_{idx}"
            seen_ids.add(cid)
            clean_items.append(
                ChecklistItemSpec(
                    id=cid,
                    label=lbl,
                    priority=item.priority,
                    detail=sanitize_visual_text(item.detail, 200),
                    checked=False,  # Strictly enforce: never auto-checked by AI
                )
            )
        if len(clean_items) < 2:
            raise ValueError("Checklist requires at least 2 valid items.")
        self.items = clean_items
        return self


class JobQueryFilterSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    city_filter: str = ""
    compare_cities: list[str] = Field(default_factory=list)
    role_keywords: list[str] = Field(default_factory=list)
    company_filter: str = ""
    company_portal_url: str = ""
    company_feed_supported: bool | None = None
    mentioned_companies: list[str] = Field(default_factory=list)
    internship_only: bool = False
    fresher_only: bool = False
    paid_only: bool = False
    min_stipend_inr: int | None = None
    grad_year: int | None = None
    remote_only: bool = False
    explain_missing_skills: bool = True


class CoachStructuredGeminiOutput(BaseModel):
    """Schema passed to Google Gen AI SDK `response_schema` for visual responses."""

    model_config = ConfigDict(extra="ignore")

    title: str
    explanation_markdown: str
    visualization_type: VisualizationType
    diagram: DiagramSpec | None = None
    roadmap: RoadmapVisualSpec | None = None
    table: TableSpec | None = None
    timeline: TimelineSpec | None = None
    checklist: ChecklistSpec | None = None
    follow_up_questions: list[str] = Field(default_factory=list)
    related_actions: list[str] = Field(default_factory=list)


class CoachVisualPayload(BaseModel):
    """Validated, sanitized visual bundle persisted on an assistant message."""

    model_config = ConfigDict(extra="ignore")

    schema_version: int = 1
    title: str = ""
    explanation_markdown: str = ""
    visualization_type: VisualizationType = "none"
    diagram: DiagramSpec | None = None
    roadmap: RoadmapVisualSpec | None = None
    table: TableSpec | None = None
    timeline: TimelineSpec | None = None
    checklist: ChecklistSpec | None = None
    job_filter: JobQueryFilterSpec | None = None
    follow_up_questions: list[str] = Field(default_factory=list)
    related_actions: list[str] = Field(default_factory=list)
    checklist_checked_ids: list[str] = Field(default_factory=list)
    saved_roadmap_occ_id: int | None = None
    saved_roadmap_occ_title: str | None = None
    validation_fallback_reason: str | None = None

    def has_visual(self) -> bool:
        return self.visualization_type not in {"none", "code"}


class CoachResponsePlan(BaseModel):
    """Intent planning output deciding how Gemini and Coach UI handle a prompt."""

    model_config = ConfigDict(frozen=True)

    should_request_visual: bool
    preferred_format: VisualizationType
    requires_workspace_data: bool = False
    requires_live_jobs: bool = False
    job_filter: JobQueryFilterSpec | None = None
    planner_note: str = ""


# ---------------------------------------------------------------------------
# Response Intent Planner
# ---------------------------------------------------------------------------

_INDIA_CITY_ALIASES: tuple[tuple[str, str], ...] = (
    ("bengaluru", "Bengaluru"),
    ("bangalore", "Bengaluru"),
    ("hyderabad", "Hyderabad"),
    ("pune", "Pune"),
    ("chennai", "Chennai"),
    ("mumbai", "Mumbai"),
    ("gurugram", "Gurugram"),
    ("gurgaon", "Gurugram"),
    ("noida", "Noida"),
    ("delhi", "Delhi NCR"),
    ("kolkata", "Kolkata"),
    ("ahmedabad", "Ahmedabad"),
    ("kochi", "Kochi"),
)


def extract_job_filter_from_question(question: str) -> JobQueryFilterSpec:
    from careerlens.providers.companies import ALL_EMPLOYERS_COMBINED, match_employer_from_text

    low = " ".join(question.lower().split())
    cities_found: list[str] = []
    for kw, canonical in _INDIA_CITY_ALIASES:
        if re.search(rf"\b{re.escape(kw)}\b", low) and canonical not in cities_found:
            cities_found.append(canonical)

    mentioned_companies: list[str] = []
    for emp in ALL_EMPLOYERS_COMBINED:
        terms = [emp.company_name.lower(), *(a.lower() for a in emp.aliases if len(a) >= 2)]
        if any(re.search(rf"\b{re.escape(t)}\b", low) for t in terms):
            if emp.company_name not in mentioned_companies:
                mentioned_companies.append(emp.company_name)

    matched_emp = match_employer_from_text(question)

    role_terms: list[str] = []
    for term in (
        "backend",
        "frontend",
        "full stack",
        "fullstack",
        "python",
        "java",
        "react",
        "node",
        "data science",
        "data analyst",
        "machine learning",
        "ml",
        "ai",
        "llm",
        "genai",
        "devops",
        "cloud engineering",
        "cloud engineer",
        "cloud",
        "cybersecurity",
        "security",
        "qa",
        "testing",
        "sql",
        "android",
        "flutter",
        "sde",
        "software developer",
        "software engineer",
        "developer",
    ):
        if re.search(rf"\b{re.escape(term)}\b", low) and term not in role_terms:
            role_terms.append(term)

    internship = bool(re.search(r"\b(?:intern|internship|internships)\b", low))
    fresher = any(
        k in low for k in ("fresher", "entry-level", "entry level", "graduate", "new grad")
    )
    remote_only = bool(re.search(r"\b(?:remote|wfh|work from home)\b", low))
    paid_only = bool(re.search(r"\b(?:paid|stipend|stipends|compensation|salary)\b", low))

    min_stipend_inr: int | None = None
    stipend_m = re.search(
        r"(?:>=|above|over|at least|minimum|min|inr|rs\.?|₹)\s*([0-9][0-9,]{1,6})\s*(k)?",
        low,
    )
    if not stipend_m and paid_only:
        stipend_m = re.search(r"\b([1-9][0-9]{1,4})\s*(k)?(?:/mo| per month|\s*pm)?\b", low)
    if stipend_m:
        raw_digits = stipend_m.group(1).replace(",", "")
        try:
            val = int(raw_digits)
            if stipend_m.group(2):
                val *= 1000
            if 1000 <= val <= 500_000:
                min_stipend_inr = val
                paid_only = True
        except ValueError:
            pass

    grad_year: int | None = None
    batch_m = re.search(r"\b(202[5-9]|203[0-5])\b", low)
    if batch_m:
        grad_year = int(batch_m.group(1))

    primary_emp_name = matched_emp.company_name if matched_emp and len(mentioned_companies) <= 1 else ""
    return JobQueryFilterSpec(
        city_filter=cities_found[0] if len(cities_found) == 1 else "",
        compare_cities=cities_found[:3] if len(cities_found) >= 2 else [],
        role_keywords=role_terms[:5],
        company_filter=primary_emp_name,
        company_portal_url=matched_emp.career_portal_url if matched_emp and primary_emp_name else "",
        company_feed_supported=bool(matched_emp.feed_provider) if matched_emp and primary_emp_name else None,
        mentioned_companies=mentioned_companies[:6],
        internship_only=internship,
        fresher_only=fresher,
        paid_only=paid_only,
        min_stipend_inr=min_stipend_inr,
        grad_year=grad_year,
        remote_only=remote_only,
        explain_missing_skills=any(
            k in low for k in ("missing skill", "gap", "qualif", "require", "match", "which skills")
        ),
    )


def filter_ranked_vacancies_for_query(
    ranked: list[Any],
    job_filter: JobQueryFilterSpec | None,
    *,
    exp_lvl: str = "fresher",
) -> list[Any]:
    """Apply uniform Coach query filters (internship, paid stipend, batch, remote, city, companies)."""
    from careerlens.providers.internship_intelligence import check_student_eligibility

    if job_filter is None:
        return list(ranked)

    filtered = list(ranked)
    if getattr(job_filter, "internship_only", False):
        interns = [
            r
            for r in filtered
            if (r.vacancy.employment_type == "internship" or r.vacancy.experience_tier == "internship")
            and getattr(r.vacancy, "safety_status", "") not in {"blocked_fee_required", "pending_admin_review"}
        ]
        filtered = interns

    if getattr(job_filter, "fresher_only", False) or (exp_lvl in {"student", "fresher"}):
        non_senior = [
            r
            for r in filtered
            if r.vacancy.experience_tier != "senior"
            and (r.vacancy.experience_min_years is None or r.vacancy.experience_min_years < 3.0)
        ]
        if non_senior or getattr(job_filter, "fresher_only", False):
            filtered = non_senior

    if getattr(job_filter, "paid_only", False):
        min_inr = getattr(job_filter, "min_stipend_inr", None) or 0
        paid = [
            r
            for r in filtered
            if getattr(r.vacancy, "compensation_status", "not_disclosed") in {"confirmed_paid", "paid_undisclosed"}
            and (
                min_inr <= 0
                or (
                    getattr(r.vacancy, "stipend_monthly_inr", None) is not None
                    and float(r.vacancy.stipend_monthly_inr) >= float(min_inr)
                )
            )
        ]
        if paid or min_inr > 0:
            filtered = paid

    grad_year = getattr(job_filter, "grad_year", None)
    if grad_year is not None:
        filtered = [
            r for r in filtered if check_student_eligibility(r.vacancy, grad_year=grad_year)[0]
        ]

    if getattr(job_filter, "remote_only", False):
        rem = [r for r in filtered if r.vacancy.is_remote or r.vacancy.work_mode == "remote"]
        if rem:
            filtered = rem

    mentioned = [c.casefold() for c in getattr(job_filter, "mentioned_companies", []) or []]
    if mentioned:
        co_matches = [
            r
            for r in filtered
            if any(c in r.vacancy.company_name.casefold() for c in mentioned)
        ]
        if co_matches or len(mentioned) > 1:
            filtered = co_matches

    cities = list(getattr(job_filter, "compare_cities", ()) or ())
    cf = str(getattr(job_filter, "city_filter", "") or "")
    if len(cities) >= 2:
        clows = [c.lower() for c in cities]
        multi = [
            r
            for r in filtered
            if any(c in f"{r.vacancy.city} {r.vacancy.location_raw}".lower() for c in clows)
        ]
        if multi:
            filtered = multi
    elif cf:
        cf_low = cf.lower()
        single_c = [
            r for r in filtered if cf_low in f"{r.vacancy.city} {r.vacancy.location_raw}".lower()
        ]
        if single_c:
            filtered = single_c

    rk = list(getattr(job_filter, "role_keywords", ()) or ())
    if rk:
        rk_only = [
            r
            for r in filtered
            if any(
                kw in f"{r.vacancy.title} {r.vacancy.description_snippet}".lower()
                for kw in rk
            )
        ]
        if rk_only:
            filtered = rk_only

    return filtered


def plan_coach_response_intent(
    question: str,
    *,
    consent_external_ai: bool = False,
    workspace_context: dict[str, Any] | None = None,
) -> CoachResponsePlan:
    """Select the cleanest presentation format for a user prompt without over-forcing visuals."""
    low = " ".join(question.lower().split())

    # Conversational / privacy / simple factual turns stay fast streamed Markdown
    if any(
        phrase in low
        for phrase in (
            "do you have access",
            "saved profile",
            "my readiness score right now",
            "private",
            "hello",
            "hi ",
            "hey ",
            "thank you",
            "thanks",
        )
    ) and len(low) < 95:
        return CoachResponsePlan(
            should_request_visual=False,
            preferred_format="none",
            planner_note="Conversational reply cleanly served as streamed Markdown.",
        )

    # 1. Genuine Live Job & Top Company Intelligence queries
    from careerlens.providers.companies import match_employer_from_text

    has_job_phrase = any(
        k in low
        for k in (
            "internship",
            "internships",
            "matching my resume",
            "jobs matching",
            "openings",
            "vacancies",
            "vacancy",
            "job opportunities",
            "opportunities in",
            "engineering opportunities",
            "entry-level",
            "entry level",
            "top-company",
            "top company",
            "missing skills for this",
            "which skills do i need for",
            "jobs in ",
            "developer jobs",
            "find suitable ",
            "show jobs",
            "show amazon",
            "show meta",
        )
    )
    matched_emp = match_employer_from_text(question)
    has_company_hiring_intent = bool(
        matched_emp
        and any(
            k in low
            for k in ("job", "jobs", "hiring", "intern", "vacancy", "vacancies", "opportunities", "opening", "role", "entry")
        )
    )
    if has_job_phrase or has_company_hiring_intent:
        return CoachResponsePlan(
            should_request_visual=True,
            preferred_format="job_cards",
            requires_live_jobs=True,
            requires_workspace_data=consent_external_ai,
            job_filter=extract_job_filter_from_question(question),
            planner_note="Displays verified India IT & Top Tech Company vacancy cards from local SQLite feed cache.",
        )

    # 2. Personalized Workspace Analytics / Skill Gaps / Career Comparison Charts
    if any(
        k in low
        for k in (
            "my existing career skill gap",
            "my skill gap",
            "analyze my ",
            "my career gap",
            "my readiness",
            "my career comparison",
            "compare my top",
            "skill-gap chart",
            "skill gap chart",
            "career comparison chart",
        )
    ):
        fmt: VisualizationType = (
            "career_comparison_chart"
            if any(k in low for k in ("compare", "comparison"))
            else "skill_gap_chart"
        )
        return CoachResponsePlan(
            should_request_visual=True,
            preferred_format=fmt,
            requires_workspace_data=True,
            planner_note="Uses verified CareerLens database readiness & match data when permitted.",
        )

    if any(k in low for k in ("knowledge graph", "skill graph", "role graph", "occupation graph")):
        return CoachResponsePlan(
            should_request_visual=True,
            preferred_format="knowledge_graph",
            requires_workspace_data=True,
            planner_note="Uses CareerLens ESCO + India IT skill taxonomy knowledge graph.",
        )

    # 3. Learning Timeline (explicit timeline request)
    if any(k in low for k in ("learning timeline", "study timeline", "timeline")):
        return CoachResponsePlan(
            should_request_visual=True,
            preferred_format="timeline",
            planner_note="Structured timeline milestones with clearly labeled suggested durations.",
        )

    # 4. Learning Roadmap / Study Plan
    if any(
        k in low
        for k in (
            "roadmap",
            "learning plan",
            "skill development plan",
            "study plan",
            "90-day",
            "90 day",
            "60-day",
            "30-day",
        )
    ):
        return CoachResponsePlan(
            should_request_visual=True,
            preferred_format="roadmap",
            planner_note="Structured multi-phase visual roadmap with Learning Roadmap save support.",
        )

    # 5. ER Diagrams
    if any(
        k in low
        for k in (
            "er diagram",
            "entity relationship",
            "entity-relationship",
            "database relationship",
            "schema diagram",
            "tables and foreign key",
        )
    ):
        return CoachResponsePlan(
            should_request_visual=True,
            preferred_format="er_diagram",
            planner_note="Entity-Relationship diagram rendered cleanly in validated SVG.",
        )

    # 6. Request-Response / Sequence Diagrams
    if any(
        k in low
        for k in (
            "sequence diagram",
            "request-response",
            "request response",
            "how rest api",
            "rest apis work",
            "rest api work",
            "http request",
            "oauth flow",
            "jwt flow",
        )
    ) and any(k in low for k in ("diagram", "visual", "how ", "flow", "explain")):
        return CoachResponsePlan(
            should_request_visual=True,
            preferred_format="sequence",
            planner_note="Request-response sequence diagram rendered cleanly in validated SVG.",
        )

    # 7. Architecture Diagrams
    if any(
        k in low
        for k in (
            "architecture",
            "microservices",
            "system design",
            "network diagram",
            "cloud topology",
            "api gateway",
        )
    ) and any(
        k in low
        for k in ("visual", "diagram", "explain", "design", "how ", "architecture")
    ):
        return CoachResponsePlan(
            should_request_visual=True,
            preferred_format="architecture",
            planner_note="Layered system architecture diagram rendered cleanly in validated SVG.",
        )

    # 8. Decision Trees
    if any(k in low for k in ("decision tree", "should i choose", "which stack should i pick")):
        return CoachResponsePlan(
            should_request_visual=True,
            preferred_format="decision_tree",
            planner_note="Decision tree diagram rendered cleanly in validated SVG.",
        )

    # 9. Flowcharts & Progression / Dependency Diagrams
    if any(
        k in low
        for k in (
            "flowchart",
            "flow chart",
            "workflow diagram",
            "git and github",
            "ci/cd pipeline",
            "progression diagram",
            "dependency diagram",
            "using a diagram",
            "explain visually",
        )
    ):
        return CoachResponsePlan(
            should_request_visual=True,
            preferred_format="flowchart",
            planner_note="Process flowchart rendered cleanly in validated SVG.",
        )

    # 10. Interactive Checklists
    if any(k in low for k in ("checklist", "prep list", "readiness check")):
        return CoachResponsePlan(
            should_request_visual=True,
            preferred_format="checklist",
            planner_note="Interactive user-tracked checklist starting unchecked.",
        )

    # 11. Comparison Tables
    if any(
        k in low
        for k in ("compare ", " vs ", "versus ", "difference between", "comparison table")
    ):
        return CoachResponsePlan(
            should_request_visual=True,
            preferred_format="comparison_table",
            planner_note="Structured comparison table with clear decision criteria.",
        )

    # 12. Code Examples (rendered nicely via Markdown + native st.code copy)
    if any(
        k in low
        for k in ("code example", "write a python", "write a sql", "code snippet", "sample code")
    ):
        return CoachResponsePlan(
            should_request_visual=False,
            preferred_format="code",
            planner_note="Markdown response with copyable syntax-highlighted code blocks.",
        )

    return CoachResponsePlan(
        should_request_visual=False,
        preferred_format="none",
        planner_note="Standard Markdown coaching response.",
    )


# ---------------------------------------------------------------------------
# Structured JSON Extraction & Strict Validation
# ---------------------------------------------------------------------------


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    txt = raw_text.strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt)
    try:
        loaded = json.loads(txt)
        return loaded if isinstance(loaded, dict) else None
    except Exception:
        start = txt.find("{")
        end = txt.rfind("}")
        if start != -1 and end > start:
            try:
                loaded = json.loads(txt[start : end + 1])
                return loaded if isinstance(loaded, dict) else None
            except Exception:
                return None
    return None


def validate_and_coerce_visual_payload(
    raw_input: dict[str, Any] | str,
    *,
    plan: CoachResponsePlan,
) -> CoachVisualPayload:
    """Validate untrusted AI JSON strictly and fall back cleanly to readable text on errors."""
    raw_dict: dict[str, Any] | None
    if isinstance(raw_input, dict):
        raw_dict = raw_input
    else:
        raw_dict = _extract_json_object(raw_input)

    if raw_dict is None:
        # Never expose raw malformed JSON to students
        clean_fallback = sanitize_visual_text(raw_input if isinstance(raw_input, str) else "", 1800)
        if clean_fallback.lstrip().startswith("{"):
            clean_fallback = (
                "Here is concise career guidance for your question. "
                "Try regenerating if you would like a refreshed visual layout."
            )
        return CoachVisualPayload(
            visualization_type="none",
            explanation_markdown=clean_fallback,
            validation_fallback_reason="structured_parse_failed",
        )

    title = sanitize_visual_text(raw_dict.get("title"), 120)
    explanation = str(raw_dict.get("explanation_markdown") or "").strip()
    if has_unsafe_markup(explanation):
        explanation = sanitize_visual_text(explanation, 3500)
    else:
        explanation = explanation[:5000]

    vtype_raw = str(raw_dict.get("visualization_type") or plan.preferred_format or "none").strip()
    allowed_types: set[str] = {
        "none",
        "roadmap",
        "flowchart",
        "architecture",
        "decision_tree",
        "er_diagram",
        "sequence",
        "comparison_table",
        "timeline",
        "checklist",
        "skill_gap_chart",
        "career_comparison_chart",
        "knowledge_graph",
        "job_cards",
        "code",
    }
    vtype: VisualizationType = vtype_raw if vtype_raw in allowed_types else "none"  # type: ignore[assignment]

    follow_ups = [
        s
        for q in list(raw_dict.get("follow_up_questions") or [])[:3]
        if (s := sanitize_visual_text(q, 110))
    ]
    related = [
        str(r)
        for r in list(raw_dict.get("related_actions") or [])[:4]
        if str(r) in {"recommendations", "roadmap", "jobs", "interview"}
    ]

    fallback_reason: str | None = None
    diagram_obj: DiagramSpec | None = None
    roadmap_obj: RoadmapVisualSpec | None = None
    table_obj: TableSpec | None = None
    timeline_obj: TimelineSpec | None = None
    checklist_obj: ChecklistSpec | None = None

    try:
        if vtype in {"flowchart", "architecture", "decision_tree", "er_diagram", "sequence"}:
            d_raw = raw_dict.get("diagram")
            if not isinstance(d_raw, dict):
                raise ValueError("Missing diagram payload.")
            d_copy = dict(d_raw)
            if "diagram_kind" not in d_copy or d_copy.get("diagram_kind") not in {
                "flowchart",
                "architecture",
                "decision_tree",
                "er_diagram",
                "sequence",
                "career_progression",
                "skill_dependency",
            }:
                d_copy["diagram_kind"] = vtype
            diagram_obj = DiagramSpec.model_validate(d_copy)
        elif vtype == "roadmap":
            r_raw = raw_dict.get("roadmap")
            if not isinstance(r_raw, dict):
                raise ValueError("Missing roadmap payload.")
            roadmap_obj = RoadmapVisualSpec.model_validate(r_raw)
        elif vtype == "comparison_table":
            t_raw = raw_dict.get("table")
            if not isinstance(t_raw, dict):
                raise ValueError("Missing table payload.")
            table_obj = TableSpec.model_validate(t_raw)
        elif vtype == "timeline":
            tl_raw = raw_dict.get("timeline")
            if not isinstance(tl_raw, dict):
                raise ValueError("Missing timeline payload.")
            timeline_obj = TimelineSpec.model_validate(tl_raw)
        elif vtype == "checklist":
            ck_raw = raw_dict.get("checklist")
            if not isinstance(ck_raw, dict):
                raise ValueError("Missing checklist payload.")
            checklist_obj = ChecklistSpec.model_validate(ck_raw)
    except (ValidationError, ValueError) as exc:
        fallback_reason = f"visual_validation_rejected:{exc.__class__.__name__}"
        vtype = "none"
        diagram_obj = None
        roadmap_obj = None
        table_obj = None
        timeline_obj = None
        checklist_obj = None

    return CoachVisualPayload(
        title=title,
        explanation_markdown=explanation,
        visualization_type=vtype,
        diagram=diagram_obj,
        roadmap=roadmap_obj,
        table=table_obj,
        timeline=timeline_obj,
        checklist=checklist_obj,
        job_filter=plan.job_filter if vtype == "job_cards" else None,
        follow_up_questions=follow_ups,
        related_actions=related,
        validation_fallback_reason=fallback_reason,
    )


# ---------------------------------------------------------------------------
# Pure Python Validated SVG Diagram Renderer (Zero JS / Zero Unsafe HTML)
# ---------------------------------------------------------------------------

_TONE_STYLES: dict[str, tuple[str, str, str]] = {
    # fill, stroke, text_color
    "primary": ("#7C3AED", "#5B21B6", "#FFFFFF"),
    "lavender": ("#F5F3FF", "#C4B5FD", "#17143D"),
    "emerald": ("#ECFDF5", "#34D399", "#065F46"),
    "amber": ("#FFFBEB", "#FBBF24", "#78350F"),
    "slate": ("#F8FAFC", "#CBD5E1", "#1E293B"),
}


def _esc(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _wrap_svg_lines(text: str, max_chars: int = 22, max_lines: int = 2) -> list[str]:
    words = sanitize_visual_text(text, 120).split()
    if not words:
        return [""]
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip() if cur else w
        if len(cand) <= max_chars:
            cur = cand
        else:
            if cur:
                lines.append(cur)
                if len(lines) >= max_lines:
                    break
            cur = w[:max_chars]
    if cur and len(lines) < max_lines:
        lines.append(cur)
    if len(words) > 0 and len(lines) == max_lines and len(lines[-1]) > max_chars - 2:
        lines[-1] = lines[-1][: max_chars - 1].rstrip() + "…"
    return lines or [text[:max_chars]]


def _svg_header(width: int, height: int, title: str) -> list[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" role="img" aria-label="{_esc(title)}" '
        'style="font-family:\'Plus Jakarta Sans\',Inter,-apple-system,Segoe UI,sans-serif;'
        'background:#FFFFFF;">',
        f"<title>{_esc(title)}</title>",
        "<defs>",
        '<marker id="cl-arrow" viewBox="0 0 10 10" refX="8" refY="5" '
        'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M 0 1 L 9 5 L 0 9 z" fill="#7C3AED"/></marker>',
        '<marker id="cl-arrow-muted" viewBox="0 0 10 10" refX="8" refY="5" '
        'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M 0 1 L 9 5 L 0 9 z" fill="#64748B"/></marker>',
        '<filter id="cl-shadow" x="-10%" y="-10%" width="120%" height="130%">'
        '<feDropShadow dx="0" dy="3" stdDeviation="4" flood-color="#4F25CD" '
        'flood-opacity="0.08"/></filter>',
        "</defs>",
        f'<rect x="1" y="1" width="{width - 2}" height="{height - 2}" rx="18" '
        'fill="#FCFBFF" stroke="#E8E1FA" stroke-width="1.5"/>',
    ]


def _render_sequence_svg(spec: DiagramSpec) -> str:
    nodes = spec.nodes[:7]
    edges = spec.edges[:14]
    n_count = len(nodes)
    col_w = 190
    pad_x = 46
    width = max(720, pad_x * 2 + n_count * col_w)
    row_h = 60
    top_y = 64
    lifeline_start = top_y + 52
    lifeline_end = lifeline_start + max(1, len(edges)) * row_h + 36
    height = lifeline_end + 34

    parts = _svg_header(width, height, spec.title)
    parts.append(
        f'<text x="28" y="34" font-size="15" font-weight="700" fill="#17143D">'
        f"{_esc(spec.title)}</text>"
    )

    centers: dict[str, int] = {}
    for i, node in enumerate(nodes):
        cx = pad_x + i * col_w + col_w // 2
        centers[node.id] = cx
        fill, stroke, fg = _TONE_STYLES.get(node.tone, _TONE_STYLES["lavender"])
        bx = cx - 76
        parts.append(
            f'<rect x="{bx}" y="{top_y}" width="152" height="48" rx="12" '
            f'fill="{fill}" stroke="{stroke}" stroke-width="1.6" filter="url(#cl-shadow)"/>'
        )
        lines = _wrap_svg_lines(node.label, 18, 2)
        if len(lines) == 1:
            parts.append(
                f'<text x="{cx}" y="{top_y + 29}" text-anchor="middle" font-size="12.5" '
                f'font-weight="700" fill="{fg}">{_esc(lines[0])}</text>'
            )
        else:
            parts.append(
                f'<text x="{cx}" y="{top_y + 21}" text-anchor="middle" font-size="12" '
                f'font-weight="700" fill="{fg}">{_esc(lines[0])}</text>'
            )
            parts.append(
                f'<text x="{cx}" y="{top_y + 37}" text-anchor="middle" font-size="11.5" '
                f'font-weight="600" fill="{fg}">{_esc(lines[1])}</text>'
            )
        parts.append(
            f'<line x1="{cx}" y1="{lifeline_start}" x2="{cx}" y2="{lifeline_end}" '
            'stroke="#DDD6FE" stroke-width="2" stroke-dasharray="6 5"/>'
        )

    for idx, edge in enumerate(edges, start=1):
        sx = centers.get(edge.source, pad_x)
        tx = centers.get(edge.target, pad_x + col_w)
        y = lifeline_start + idx * row_h - 16
        is_dashed = edge.style == "dashed"
        dash = ' stroke-dasharray="6 4"' if is_dashed else ""
        stroke_col = "#64748B" if is_dashed else "#7C3AED"
        marker = "url(#cl-arrow-muted)" if is_dashed else "url(#cl-arrow)"
        if sx == tx:
            parts.append(
                f'<path d="M {sx} {y} C {sx + 55} {y}, {sx + 55} {y + 22}, {sx} {y + 22}" '
                f'fill="none" stroke="{stroke_col}" stroke-width="2" marker-end="{marker}"/>'
            )
            lx = sx + 64
        else:
            offset = -8 if tx > sx else 8
            parts.append(
                f'<line x1="{sx}" y1="{y}" x2="{tx + offset}" y2="{y}" '
                f'stroke="{stroke_col}" stroke-width="2.1"{dash} marker-end="{marker}"/>'
            )
            lx = (sx + tx) // 2
        label_txt = f"{idx}. {edge.label}" if edge.label else f"Step {idx}"
        pill_w = min(230, max(92, len(label_txt) * 7 + 20))
        parts.append(
            f'<rect x="{lx - pill_w // 2}" y="{y - 23}" width="{pill_w}" height="19" rx="9" '
            'fill="#FFFFFF" stroke="#E5E0F3" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{lx}" y="{y - 10}" text-anchor="middle" font-size="11" '
            f'font-weight="600" fill="#17143D">{_esc(label_txt[:34])}</text>'
        )

    parts.append("</svg>")
    return "\n".join(parts)


def _render_er_svg(spec: DiagramSpec) -> str:
    entities = spec.entities[:8]
    cols = 3 if len(entities) >= 5 else 2
    box_w = 240
    gap_x = 90
    gap_y = 66
    pad_x = 40
    top_y = 64

    entity_heights: dict[str, int] = {}
    for ent in entities:
        attr_rows = max(2, len(ent.attributes[:7]))
        entity_heights[ent.id] = 38 + attr_rows * 24 + 10

    row_count = math.ceil(len(entities) / cols)
    row_max_h: list[int] = []
    for r in range(row_count):
        slice_e = entities[r * cols : (r + 1) * cols]
        row_max_h.append(max(entity_heights[e.id] for e in slice_e))

    width = pad_x * 2 + cols * box_w + (cols - 1) * gap_x
    height = top_y + sum(row_max_h) + max(0, row_count - 1) * gap_y + 44
    parts = _svg_header(width, height, spec.title)
    parts.append(
        f'<text x="28" y="34" font-size="15" font-weight="700" fill="#17143D">'
        f"{_esc(spec.title)}</text>"
    )

    boxes: dict[str, tuple[int, int, int, int]] = {}
    cur_y = top_y
    for r in range(row_count):
        slice_e = entities[r * cols : (r + 1) * cols]
        for c, ent in enumerate(slice_e):
            x = pad_x + c * (box_w + gap_x)
            h = entity_heights[ent.id]
            boxes[ent.id] = (x, cur_y, box_w, h)
        cur_y += row_max_h[r] + gap_y

    # Edges rendered beneath cards cleanly
    for idx, rel in enumerate(spec.relations):
        sb = boxes.get(rel.source)
        tb = boxes.get(rel.target)
        if not sb or not tb:
            continue
        sx = sb[0] + sb[2] // 2
        sy = sb[1] + sb[3] // 2
        tx = tb[0] + tb[2] // 2
        ty = tb[1] + tb[3] // 2
        # Adjust endpoint slightly to card edge horizontally/vertically
        if abs(tx - sx) >= abs(ty - sy):
            x1 = sb[0] + sb[2] if tx >= sx else sb[0]
            y1 = sy + (idx % 3 - 1) * 10
            x2 = tb[0] if tx >= sx else tb[0] + tb[2]
            y2 = ty + (idx % 3 - 1) * 10
        else:
            x1 = sx + (idx % 3 - 1) * 12
            y1 = sb[1] + sb[3] if ty >= sy else sb[1]
            x2 = tx + (idx % 3 - 1) * 12
            y2 = tb[1] if ty >= sy else tb[1] + tb[3]
        mx = (x1 + x2) // 2
        my = (y1 + y2) // 2
        parts.append(
            f'<path d="M {x1} {y1} Q {mx} {y1}, {mx} {my} T {x2} {y2}" '
            'fill="none" stroke="#7C3AED" stroke-width="2" marker-end="url(#cl-arrow)"/>'
        )
        badge_txt = (
            f"{rel.cardinality} {rel.label}".strip() if rel.label else rel.cardinality
        )[:26]
        pw = max(56, len(badge_txt) * 7 + 16)
        parts.append(
            f'<rect x="{mx - pw // 2}" y="{my - 11}" width="{pw}" height="20" rx="10" '
            'fill="#F5F3FF" stroke="#C4B5FD" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{mx}" y="{my + 3}" text-anchor="middle" font-size="10.5" '
            f'font-weight="700" fill="#4F25CD">{_esc(badge_txt)}</text>'
        )

    for ent in entities:
        x, y, w, h = boxes[ent.id]
        parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" '
            'fill="#FFFFFF" stroke="#C4B5FD" stroke-width="1.6" filter="url(#cl-shadow)"/>'
        )
        parts.append(
            f'<path d="M {x} {y + 12} Q {x} {y} {x + 12} {y} H {x + w - 12} '
            f'Q {x + w} {y} {x + w} {y + 12} V {y + 36} H {x} Z" fill="#7C3AED"/>'
        )
        parts.append(
            f'<text x="{x + 14}" y="{y + 23}" font-size="13" font-weight="700" '
            f'fill="#FFFFFF">{_esc(ent.name[:28])}</text>'
        )
        attrs = ent.attributes[:7] or [
            ErAttributeSpec(name="id", type_label="INT", key="PK")
        ]
        for row_i, attr in enumerate(attrs):
            ay = y + 54 + row_i * 24
            if attr.key:
                key_bg = "#FEF3C7" if attr.key == "PK" else "#EDE9FE"
                key_fg = "#92400E" if attr.key == "PK" else "#5B21B6"
                parts.append(
                    f'<rect x="{x + 12}" y="{ay - 12}" width="26" height="16" rx="5" '
                    f'fill="{key_bg}"/>'
                )
                parts.append(
                    f'<text x="{x + 25}" y="{ay}" text-anchor="middle" font-size="9.5" '
                    f'font-weight="800" fill="{key_fg}">{_esc(attr.key)}</text>'
                )
            tx_off = x + (46 if attr.key else 14)
            parts.append(
                f'<text x="{tx_off}" y="{ay}" font-size="11.5" font-weight="600" '
                f'fill="#17143D">{_esc(attr.name[:22])}</text>'
            )
            if attr.type_label:
                parts.append(
                    f'<text x="{x + w - 12}" y="{ay}" text-anchor="end" font-size="10.5" '
                    f'fill="#64748B">{_esc(attr.type_label[:12])}</text>'
                )

    parts.append("</svg>")
    return "\n".join(parts)


def _assign_layered_positions(
    spec: DiagramSpec,
) -> tuple[dict[str, tuple[int, int, int, int]], list[tuple[str, int, int, int, int]], int, int]:
    """Compute layered DAG or grouped swimlane node coordinates safely."""
    nodes = spec.nodes
    edges = spec.edges

    # Grouped Architecture swimlanes if >= 2 non-empty distinct groups exist
    groups_ordered: list[str] = []
    for n in nodes:
        g = n.group or "Core Layer"
        if g not in groups_ordered:
            groups_ordered.append(g)

    use_groups = spec.diagram_kind == "architecture" and len(groups_ordered) >= 2
    node_w = 192
    node_h = 74
    gap_x = 76
    gap_y = 34
    pad_x = 38
    top_y = 66

    boxes: dict[str, tuple[int, int, int, int]] = {}
    group_rects: list[tuple[str, int, int, int, int]] = []

    if use_groups:
        col_buckets: dict[str, list[DiagramNodeSpec]] = defaultdict(list)
        for n in nodes:
            col_buckets[n.group or "Core Layer"].append(n)
        max_rows = max(len(v) for v in col_buckets.values())
        lane_w = node_w + 34
        lane_gap = 42
        lane_h = max(140, max_rows * (node_h + gap_y) + 46)
        for ci, gname in enumerate(groups_ordered):
            gx = pad_x + ci * (lane_w + lane_gap)
            gy = top_y
            group_rects.append((gname, gx, gy, lane_w, lane_h))
            items = col_buckets[gname]
            for ri, item in enumerate(items):
                nx = gx + 17
                ny = gy + 44 + ri * (node_h + gap_y)
                boxes[item.id] = (nx, ny, node_w, node_h)
        total_w = pad_x * 2 + len(groups_ordered) * lane_w + max(0, len(groups_ordered) - 1) * lane_gap
        total_h = top_y + lane_h + 34
        return boxes, group_rects, max(760, total_w), total_h

    # Topological longest-path layer assignment for flowcharts / decision trees
    adj: dict[str, list[str]] = defaultdict(list)
    indeg: dict[str, int] = {n.id: 0 for n in nodes}
    for e in edges:
        if e.target not in adj[e.source]:
            adj[e.source].append(e.target)
            indeg[e.target] = indeg.get(e.target, 0) + 1

    layer_of: dict[str, int] = {n.id: 0 for n in nodes}
    q: deque[str] = deque(nid for nid, d in indeg.items() if d == 0)
    visited: set[str] = set()
    while q:
        cur = q.popleft()
        visited.add(cur)
        for nxt in adj[cur]:
            if nxt != cur and nxt not in visited:
                layer_of[nxt] = max(layer_of[nxt], layer_of[cur] + 1)
                indeg[nxt] -= 1
                if indeg[nxt] <= 0:
                    q.append(nxt)

    # Guard remaining nodes if cycle existed
    for idx, n in enumerate(nodes):
        if n.id not in visited and len(visited) < len(nodes):
            layer_of[n.id] = min(idx, 5)

    by_layer: dict[int, list[DiagramNodeSpec]] = defaultdict(list)
    for n in nodes:
        by_layer[layer_of[n.id]].append(n)
    layers_sorted = sorted(by_layer.keys())
    max_per_layer = max(len(v) for v in by_layer.values())

    is_td = spec.direction == "TD" or spec.diagram_kind == "decision_tree"
    if is_td:
        col_span = node_w + 56
        row_span = node_h + 62
        content_w = max(720, pad_x * 2 + max_per_layer * col_span - 56)
        for li, lnum in enumerate(layers_sorted):
            row_nodes = by_layer[lnum]
            row_w = len(row_nodes) * node_w + max(0, len(row_nodes) - 1) * 56
            start_x = (content_w - row_w) // 2
            ny = top_y + li * row_span
            for ri, item in enumerate(row_nodes):
                nx = start_x + ri * (node_w + 56)
                boxes[item.id] = (nx, ny, node_w, node_h)
        total_h = top_y + len(layers_sorted) * row_span + 20
        return boxes, group_rects, content_w, max(320, total_h)

    # LR layout
    col_span = node_w + gap_x
    row_span = node_h + gap_y
    content_h = max(320, top_y + max_per_layer * row_span + 24)
    for li, lnum in enumerate(layers_sorted):
        col_nodes = by_layer[lnum]
        col_h = len(col_nodes) * node_h + max(0, len(col_nodes) - 1) * gap_y
        start_y = top_y + ((content_h - top_y - 24) - col_h) // 2
        nx = pad_x + li * col_span
        for ri, item in enumerate(col_nodes):
            ny = max(top_y, start_y + ri * row_span)
            boxes[item.id] = (nx, ny, node_w, node_h)
    total_w = pad_x * 2 + len(layers_sorted) * col_span - gap_x
    return boxes, group_rects, max(760, total_w), content_h


def _render_flow_or_arch_svg(spec: DiagramSpec) -> str:
    boxes, group_rects, width, height = _assign_layered_positions(spec)
    parts = _svg_header(width, height, spec.title)
    parts.append(
        f'<text x="28" y="34" font-size="15" font-weight="700" fill="#17143D">'
        f"{_esc(spec.title)}</text>"
    )

    for gname, gx, gy, gw, gh in group_rects:
        parts.append(
            f'<rect x="{gx}" y="{gy}" width="{gw}" height="{gh}" rx="14" '
            'fill="#F7F5FF" stroke="#DDD6FE" stroke-width="1.3"/>'
        )
        parts.append(
            f'<text x="{gx + 16}" y="{gy + 25}" font-size="12" font-weight="800" '
            f'fill="#5B21B6">{_esc(gname.upper())}</text>'
        )

    # Edges with smooth cubic curves + crisp label pills
    for idx, edge in enumerate(spec.edges):
        sb = boxes.get(edge.source)
        tb = boxes.get(edge.target)
        if not sb or not tb:
            continue
        sx = sb[0] + sb[2] // 2
        sy = sb[1] + sb[3] // 2
        tx = tb[0] + tb[2] // 2
        ty = tb[1] + tb[3] // 2
        if abs(tx - sx) >= abs(ty - sy):
            x1 = sb[0] + sb[2] if tx >= sx else sb[0]
            y1 = sy
            x2 = tb[0] if tx >= sx else tb[0] + tb[2]
            y2 = ty
            dx = max(36, abs(x2 - x1) // 2) * (1 if x2 >= x1 else -1)
            path_d = f"M {x1} {y1} C {x1 + dx} {y1}, {x2 - dx} {y2}, {x2} {y2}"
        else:
            x1 = sx
            y1 = sb[1] + sb[3] if ty >= sy else sb[1]
            x2 = tx
            y2 = tb[1] if ty >= sy else tb[1] + tb[3]
            dy = max(28, abs(y2 - y1) // 2) * (1 if y2 >= y1 else -1)
            path_d = f"M {x1} {y1} C {x1} {y1 + dy}, {x2} {y2 - dy}, {x2} {y2}"

        dash = ' stroke-dasharray="6 4"' if edge.style == "dashed" else ""
        stroke_col = "#64748B" if edge.style == "dashed" else "#7C3AED"
        marker = "url(#cl-arrow-muted)" if edge.style == "dashed" else "url(#cl-arrow)"
        parts.append(
            f'<path d="{path_d}" fill="none" stroke="{stroke_col}" stroke-width="2"{dash} '
            f'marker-end="{marker}"/>'
        )
        if edge.label:
            mx = (x1 + x2) // 2
            my = (y1 + y2) // 2 + ((idx % 2) * 2 - 1) * 4
            pw = min(160, max(54, len(edge.label) * 6 + 18))
            parts.append(
                f'<rect x="{mx - pw // 2}" y="{my - 11}" width="{pw}" height="19" rx="9" '
                'fill="#FFFFFF" stroke="#DDD6FE" stroke-width="1"/>'
            )
            parts.append(
                f'<text x="{mx}" y="{my + 2}" text-anchor="middle" font-size="10.5" '
                f'font-weight="600" fill="#4F25CD">{_esc(edge.label[:24])}</text>'
            )

    for node in spec.nodes:
        x, y, w, h = boxes[node.id]
        fill, stroke, fg = _TONE_STYLES.get(node.tone, _TONE_STYLES["lavender"])
        cx = x + w // 2
        cy = y + h // 2
        if node.shape == "decision":
            pts = f"{cx},{y - 4} {x + w + 6},{cy} {cx},{y + h + 4} {x - 6},{cy}"
            parts.append(
                f'<polygon points="{pts}" fill="{fill}" stroke="{stroke}" stroke-width="1.8" '
                'filter="url(#cl-shadow)"/>'
            )
        elif node.shape == "database":
            parts.append(
                f'<rect x="{x}" y="{y + 6}" width="{w}" height="{h - 6}" rx="12" '
                f'fill="{fill}" stroke="{stroke}" stroke-width="1.6" filter="url(#cl-shadow)"/>'
            )
            parts.append(
                f'<ellipse cx="{cx}" cy="{y + 10}" rx="{w // 2}" ry="8" '
                f'fill="{fill}" stroke="{stroke}" stroke-width="1.6"/>'
            )
        else:
            rx = 30 if node.shape == "pill" else 13
            parts.append(
                f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" '
                f'fill="{fill}" stroke="{stroke}" stroke-width="1.6" filter="url(#cl-shadow)"/>'
            )

        lines = _wrap_svg_lines(node.label, 21, 2)
        if node.subtitle and len(lines) == 1:
            parts.append(
                f'<text x="{cx}" y="{cy - 4}" text-anchor="middle" font-size="12.5" '
                f'font-weight="700" fill="{fg}">{_esc(lines[0])}</text>'
            )
            sub_col = "#E9D5FF" if node.tone == "primary" else "#64748B"
            parts.append(
                f'<text x="{cx}" y="{cy + 14}" text-anchor="middle" font-size="10.5" '
                f'font-weight="500" fill="{sub_col}">{_esc(node.subtitle[:26])}</text>'
            )
        elif len(lines) == 1:
            parts.append(
                f'<text x="{cx}" y="{cy + 4}" text-anchor="middle" font-size="12.5" '
                f'font-weight="700" fill="{fg}">{_esc(lines[0])}</text>'
            )
        else:
            parts.append(
                f'<text x="{cx}" y="{cy - 4}" text-anchor="middle" font-size="12" '
                f'font-weight="700" fill="{fg}">{_esc(lines[0])}</text>'
            )
            parts.append(
                f'<text x="{cx}" y="{cy + 13}" text-anchor="middle" font-size="11.5" '
                f'font-weight="600" fill="{fg}">{_esc(lines[1])}</text>'
            )

    parts.append("</svg>")
    return "\n".join(parts)


def build_diagram_svg(spec: DiagramSpec) -> str:
    """Render a validated DiagramSpec into a safe, self-contained pure SVG document."""
    if spec.diagram_kind == "er_diagram":
        return _render_er_svg(spec)
    if spec.diagram_kind == "sequence":
        return _render_sequence_svg(spec)
    return _render_flow_or_arch_svg(spec)


def build_roadmap_overview_svg(roadmap: RoadmapVisualSpec) -> str:
    """Render a connected phased flow SVG for visual roadmaps (safe export & modal zoom)."""
    nodes = [
        DiagramNodeSpec(
            id=f"p{ph.phase_number}",
            label=f"Phase {ph.phase_number}: {ph.title}",
            subtitle=ph.duration_label,
            tone="primary" if ph.phase_number == 1 else "lavender",
        )
        for ph in roadmap.phases
    ]
    edges = [
        DiagramEdgeSpec(
            source=f"p{roadmap.phases[i].phase_number}",
            target=f"p{roadmap.phases[i + 1].phase_number}",
            label="Next",
        )
        for i in range(len(roadmap.phases) - 1)
    ]
    spec = DiagramSpec(
        diagram_kind="flowchart",
        title=roadmap.career_objective,
        direction="LR" if len(nodes) <= 5 else "TD",
        nodes=nodes,
        edges=edges,
    )
    return build_diagram_svg(spec)


def svg_to_data_uri(svg_markup: str) -> str:
    """Encode pure SVG as sandboxed base64 image data URI (blocks inline script execution)."""
    encoded = base64.b64encode(svg_markup.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


def build_diagram_mermaid_export(spec: DiagramSpec) -> str:
    """Return a clean read-only Mermaid text representation for user download/copy."""
    if spec.diagram_kind == "er_diagram":
        lines = ["erDiagram"]
        for ent in spec.entities:
            ename = re.sub(r"[^A-Za-z0-9_]", "_", ent.name)
            lines.append(f"  {ename} {{")
            for a in ent.attributes:
                lines.append(f"    {a.type_label or 'string'} {re.sub(r'[^A-Za-z0-9_]', '_', a.name)} {a.key}".rstrip())
            lines.append("  }")
        id_map = {e.id: re.sub(r"[^A-Za-z0-9_]", "_", e.name) for e in spec.entities}
        for rel in spec.relations:
            s = id_map.get(rel.source, rel.source)
            t = id_map.get(rel.target, rel.target)
            lines.append(f'  {s} ||--o{{ {t} : "{rel.label or rel.cardinality}"')
        return "\n".join(lines)
    if spec.diagram_kind == "sequence":
        lines = ["sequenceDiagram"]
        for n in spec.nodes:
            lines.append(f"  participant {n.id} as {n.label}")
        for e in spec.edges:
            arrow = "-->>" if e.style == "dashed" else "->>"
            lines.append(f"  {e.source}{arrow}{e.target}: {e.label or 'step'}")
        return "\n".join(lines)
    lines = [f"flowchart {spec.direction}"]
    for n in spec.nodes:
        lines.append(
            f'  {n.id}{{{{"{n.label}"}}}}' if n.shape == "decision" else f'  {n.id}["{n.label}"]'
        )
    for e in spec.edges:
        arrow = f"-. {e.label} .->" if e.style == "dashed" and e.label else (
            f"-- {e.label} -->" if e.label else "-->"
        )
        lines.append(f"  {e.source} {arrow} {e.target}")
    return "\n".join(lines)


def roadmap_to_markdown_export(roadmap: RoadmapVisualSpec) -> str:
    """Export structured roadmap into crisp downloadable Markdown."""
    lines = [
        f"# {roadmap.career_objective}",
        f"- **Current Level:** {roadmap.current_level}",
        f"- **Suggested Duration:** {roadmap.suggested_duration} *(Suggested guidance)*",
        "",
    ]
    for ph in roadmap.phases:
        lines.append(f"## Phase {ph.phase_number}: {ph.title} ({ph.duration_label})")
        if ph.summary:
            lines.append(ph.summary)
        if ph.prerequisites:
            lines.append(f"- **Prerequisites:** {', '.join(ph.prerequisites)}")
        if ph.skills:
            lines.append(f"- **Required Skills:** {', '.join(ph.skills)}")
        if ph.technologies:
            lines.append(f"- **Technologies:** {', '.join(ph.technologies)}")
        if ph.exercises:
            lines.append(f"- **Practical Exercises:** {'; '.join(ph.exercises)}")
        if ph.projects:
            lines.append(f"- **Projects:** {'; '.join(ph.projects)}")
        if ph.milestones:
            lines.append(f"- **Milestones:** {'; '.join(ph.milestones)}")
        lines.append("")
    if roadmap.interview_prep:
        lines.append("## Interview Preparation")
        lines.extend(f"- {item}" for item in roadmap.interview_prep)
        lines.append("")
    if roadmap.next_steps:
        lines.append("## Suggested Next Steps")
        lines.extend(f"- {item}" for item in roadmap.next_steps)
    return "\n".join(lines)


def roadmap_to_db_items(
    roadmap: RoadmapVisualSpec,
    *,
    vocab_skills: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Convert AI visual roadmap into `learning_roadmap_items` rows (always starting not_started)."""
    items: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    vocab_map = {s.casefold(): s for s in vocab_skills if s}

    for ph in roadmap.phases:
        raw_skills = list(ph.skills) or list(ph.technologies) or [ph.title]
        for idx_s, raw_name in enumerate(raw_skills[:4]):
            clean_name = sanitize_visual_text(raw_name, 80)
            if not clean_name or clean_name.casefold() in seen_names:
                continue
            seen_names.add(clean_name.casefold())
            matched_name = vocab_map.get(clean_name.casefold(), clean_name)
            guidance_parts = [f"Phase {ph.phase_number} ({ph.duration_label}): {ph.title}."]
            if ph.projects and idx_s == 0:
                guidance_parts.append(f"Project: {ph.projects[0]}")
            elif ph.exercises:
                guidance_parts.append(f"Practice: {ph.exercises[0]}")
            elif ph.milestones:
                guidance_parts.append(f"Milestone: {ph.milestones[0]}")

            items.append(
                {
                    "skill_code": None,
                    "skill_name": matched_name,
                    "skill_type": "tool_tech" if raw_name in ph.technologies else "knowledge",
                    "priority_tier": "essential" if idx_s < 2 else "optional",
                    "phase_order": max(1, int(ph.phase_number)),
                    "estimated_hours": 10 if idx_s == 0 else 8,
                    "guidance_text": " ".join(guidance_parts)[:420],
                    "status": "not_started",  # Strictly never pre-completed
                    "notes": "",
                }
            )
    return items
