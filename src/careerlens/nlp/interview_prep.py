"""Role-grounded personalized IT interview preparation, mock interview AI & evaluation engine."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
from google.genai import types as genai_types
from pydantic import BaseModel, ConfigDict, Field

from careerlens.config import AppSettings
from careerlens.nlp.ai_coach import (
    _build_genai_client,
    _candidate_models,
    _classify_gemini_exception,
    _normalize_model_id,
    _record_gemini_usage,
)
from careerlens.security.logging_utils import redact_sensitive_text

INTERVIEW_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("technical", "Technical Interview"),
    ("coding", "Coding Interview"),
    ("hr", "HR Interview"),
    ("behavioral", "Behavioral Interview"),
    ("project", "Project Explanation"),
    ("company", "Company-Based Interview Questions"),
)

EXPERIENCE_TRACKS: tuple[str, ...] = (
    "Student",
    "Fresher",
    "Internship",
    "Experienced",
)

_CATEGORY_LABELS: dict[str, str] = dict(INTERVIEW_CATEGORIES)
_WORD_RE = re.compile(r"[a-zA-Z0-9_+#.]{2,}")
_STOPWORDS: frozenset[str] = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "your",
        "you",
        "are",
        "was",
        "were",
        "have",
        "has",
        "had",
        "not",
        "but",
        "can",
        "could",
        "would",
        "should",
        "how",
        "what",
        "why",
        "when",
        "where",
        "which",
        "will",
        "into",
        "about",
        "than",
        "then",
        "them",
        "they",
        "their",
        "there",
        "here",
        "use",
        "used",
        "using",
        "explain",
        "describe",
        "write",
    }
)


class InterviewQuestionItem(BaseModel):
    """Structured interview preparation prompt with beginner-friendly explanation."""

    model_config = ConfigDict(frozen=True)

    question_type: str  # "technical" | "coding" | "hr" | "behavioral" | "project" | "company"
    focus_skill: str
    question: str
    beginner_explanation: str
    suggested_answer: str
    source_label: str = "Taxonomy & Role-Grounded Practice Bank"
    difficulty: str = "medium"
    category_label: str = ""
    company_style_tag: str = ""


class CandidateInterviewContext(BaseModel):
    """Sanitized candidate workspace context used to personalize interview preparation."""

    model_config = ConfigDict(frozen=True)

    role_title: str
    experience_level: str = "Fresher"
    target_category: str = ""
    preferred_city: str = ""
    matched_skills: tuple[str, ...] = ()
    missing_skills: tuple[str, ...] = ()
    projects: tuple[str, ...] = ()
    roadmap_total: int = 0
    roadmap_completed: int = 0
    next_milestone: str = ""


class MockQuestionDraft(BaseModel):
    """Single generated mock interview prompt with expected evaluation concepts."""

    model_config = ConfigDict(frozen=True)

    category: str
    focus_topic: str
    difficulty: str
    question_text: str
    expected_concepts: tuple[str, ...] = ()
    source_label: str
    used_ai: bool = False
    ai_note: str = ""


class AnswerEvaluationResult(BaseModel):
    """Structured real-answer evaluation across accuracy, relevance, clarity & improvements."""

    model_config = ConfigDict(frozen=True)

    score: float = Field(ge=0.0, le=100.0)
    technical_accuracy: float = Field(ge=0.0, le=100.0)
    relevance_score: float = Field(ge=0.0, le=100.0)
    clarity_score: float = Field(ge=0.0, le=100.0)
    strengths: tuple[str, ...] = ()
    missing_points: tuple[str, ...] = ()
    suggested_answer: str
    improvement_tips: tuple[str, ...] = ()
    evaluation_source: str  # "gemini" | "local_rubric"
    evaluation_note: str = ""
    ai_status: str = "local"


class _GeminiQuestionSchema(BaseModel):
    question_text: str
    focus_topic: str
    difficulty: str = "medium"
    expected_concepts: list[str] = Field(default_factory=list)


class _GeminiEvalSchema(BaseModel):
    score: float = Field(ge=0.0, le=100.0)
    technical_accuracy: float = Field(ge=0.0, le=100.0)
    relevance_score: float = Field(ge=0.0, le=100.0)
    clarity_score: float = Field(ge=0.0, le=100.0)
    strengths: list[str] = Field(default_factory=list)
    missing_points: list[str] = Field(default_factory=list)
    suggested_answer: str
    improvement_tips: list[str] = Field(default_factory=list)


def category_display_label(category_key: str) -> str:
    """Return user-readable display label for an interview category slug."""
    return _CATEGORY_LABELS.get(category_key.strip().lower(), category_key.title())


def build_candidate_interview_context(
    *,
    role_title: str,
    profile: dict[str, Any] | None = None,
    extraction: dict[str, Any] | None = None,
    recommendation: dict[str, Any] | None = None,
    roadmap_items: Sequence[dict[str, Any]] = (),
    experience_override: str | None = None,
) -> CandidateInterviewContext:
    """Assemble personalized skills, gaps, projects & learning status from existing tables."""
    prof = profile or {}
    ext = extraction or {}
    rec = recommendation or {}

    matched: list[str] = []
    if ext.get("extracted_skills"):
        for s in ext["extracted_skills"]:
            name = str(s.get("display_name") or s.get("canonical_label") or "").strip()
            if name and name not in matched:
                matched.append(name)
    for s in prof.get("self_assessed_skills") or []:
        name = str(s or "").strip()
        if name and name not in matched:
            matched.append(name)

    missing: list[str] = [
        str(s).strip() for s in (rec.get("missing_essential_skills") or []) if str(s or "").strip()
    ]
    for s in rec.get("missing_optional_skills") or []:
        clean = str(s or "").strip()
        if clean and clean not in missing:
            missing.append(clean)

    projects: list[str] = []
    for snip in ext.get("experience_snippets") or []:
        txt = " ".join(str(snip or "").split()).strip()
        if txt and txt not in projects:
            projects.append(txt[:160])

    rm_total = len(roadmap_items)
    rm_done = sum(1 for item in roadmap_items if item.get("status") == "completed")
    next_ms = ""
    for item in roadmap_items:
        if item.get("status") != "completed":
            next_ms = str(item.get("skill_label") or item.get("title") or "").strip()
            break

    raw_exp = str(experience_override or prof.get("experience_level") or "Fresher").strip()
    norm_exp = (
        raw_exp.title()
        if raw_exp.lower() in {"student", "fresher", "internship"}
        else (
            "Experienced"
            if raw_exp.lower() in {"experienced", "junior", "mid", "senior"}
            else "Fresher"
        )
    )
    return CandidateInterviewContext(
        role_title=role_title.strip() or "Software Engineer",
        experience_level=norm_exp,
        target_category=str(prof.get("target_category_name") or ""),
        preferred_city=str(prof.get("preferred_city") or ""),
        matched_skills=tuple(matched[:15]),
        missing_skills=tuple(missing[:10]),
        projects=tuple(projects[:4]),
        roadmap_total=rm_total,
        roadmap_completed=rm_done,
        next_milestone=next_ms,
    )


def generate_interview_prep_pack(
    *,
    role_title: str,
    matched_skills: Sequence[str],
    missing_skills: Sequence[str],
    experience_level: str = "fresher",
    opportunity_mode: str = "Full-Time Job",
    projects: Sequence[str] = (),
) -> list[InterviewQuestionItem]:
    """Build targeted prompts across all 6 categories tailored to skills, gaps & experience."""
    items: list[InterviewQuestionItem] = []
    matched = [s.strip() for s in matched_skills if str(s).strip()][:4]
    missing = [s.strip() for s in missing_skills if str(s).strip()][:3]
    exp_low = experience_level.strip().lower()
    is_early = "intern" in opportunity_mode.lower() or exp_low in {
        "student",
        "fresher",
        "internship",
    }
    diff_core = "easy" if is_early else "medium"
    diff_stretch = "medium" if is_early else "hard"

    # 1. Technical Interview
    for sk in matched[:2]:
        items.append(
            InterviewQuestionItem(
                question_type="technical",
                category_label="Technical Interview",
                difficulty=diff_core,
                focus_skill=sk,
                question=(
                    f"How have you applied '{sk}' in a real codebase or project for {role_title}?"
                ),
                beginner_explanation=(
                    f"Interviewers verify whether '{sk}' reflects hands-on implementation, not keywords."
                ),
                suggested_answer=(
                    f"Explain one concrete component using '{sk}', the input/output contract, "
                    "one edge case handled, and how you tested it."
                ),
            )
        )

    for sk in missing[:2]:
        items.append(
            InterviewQuestionItem(
                question_type="technical",
                category_label="Technical Interview",
                difficulty=diff_stretch,
                focus_skill=sk,
                question=(
                    f"What problem does '{sk}' solve in {role_title} systems, "
                    "and how would you adopt it responsibly?"
                ),
                beginner_explanation=(
                    f"'{sk}' is a priority skill gap for {role_title}; structured trade-off clarity "
                    "beats guessing."
                ),
                suggested_answer=(
                    f"Define '{sk}' concisely, explain where it fits in the architecture, and describe "
                    "a focused sandbox task to validate it."
                ),
            )
        )

    if not matched and not missing:
        items.append(
            InterviewQuestionItem(
                question_type="technical",
                category_label="Technical Interview",
                difficulty=diff_core,
                focus_skill="Core Architecture & Debugging",
                question=(
                    f"For a {role_title} role, how do you structure clean modules, validate inputs, "
                    "and troubleshoot slow endpoints or queries?"
                ),
                beginner_explanation=(
                    "Assesses core engineering habits across maintainability, safety, and diagnostics."
                ),
                suggested_answer=(
                    "Cover input validation at boundaries, layered separation of concerns, structured "
                    "logging, and measuring latency/bottlenecks before optimizing."
                ),
            )
        )

    # 2. Coding Interview
    coding_topic = matched[0] if matched else "Python / SQL"
    items.append(
        InterviewQuestionItem(
            question_type="coding",
            category_label="Coding Interview",
            difficulty=diff_core,
            focus_skill=coding_topic,
            question=(
                f"Write and trace a clean function or query for {coding_topic} handling "
                "empty inputs, duplicates, and time/space complexity tradeoffs."
            ),
            beginner_explanation=(
                "Coding rounds prioritize clear edge-case checks and complexity reasoning before "
                "micro-optimizations."
            ),
            suggested_answer=(
                "State clarifying assumptions first, guard empty/null inputs via early returns, "
                "walk through a sample trace, and state Big-O complexity accurately."
            ),
        )
    )
    items.append(
        InterviewQuestionItem(
            question_type="coding",
            category_label="Coding Interview",
            difficulty=diff_stretch,
            focus_skill="Data Structures & Algorithms",
            question=(
                f"How would you choose between a hash map, sorted array, and queue while designing "
                f"a high-throughput workflow for {role_title}?"
            ),
            beginner_explanation=(
                "Demonstrates practical data structure selection grounded in lookup/insert/memory bounds."
            ),
            suggested_answer=(
                "Compare O(1) average lookup of hash maps, O(log n) binary search / ordered iteration "
                "on sorted arrays, and FIFO buffering via deque."
            ),
        )
    )

    # 3. HR Interview
    hr_prompt = (
        f"Why are you interested in this {experience_level.lower()} {role_title} track, and how do "
        "you ramp up quickly on unfamiliar codebases?"
        if is_early
        else (
            f"What motivates your transition into {role_title} at this stage, and how do you "
            "align technical work with team delivery goals?"
        )
    )
    items.append(
        InterviewQuestionItem(
            question_type="hr",
            category_label="HR Interview",
            difficulty="easy",
            focus_skill="Role Alignment & Growth Mindset",
            question=hr_prompt,
            beginner_explanation=(
                "Checks motivation, preparation depth, communication clarity, and realistic expectations."
            ),
            suggested_answer=(
                "Connect your recent projects or skills directly to the role's day-to-day work and "
                "describe your structured 30-day onboarding approach."
            ),
        )
    )

    # 4. Behavioral Interview
    behav_q = (
        f"Tell me about a time a bug, deadline pressure, or conflicting requirement affected your "
        f"work while preparing for {role_title}. How did you resolve it using STAR?"
    )
    items.append(
        InterviewQuestionItem(
            question_type="behavioral",
            category_label="Behavioral Interview",
            difficulty="medium",
            focus_skill="Ownership & Collaboration (STAR)",
            question=behav_q,
            beginner_explanation=(
                "Use Situation -> Task -> Action -> Result focusing clearly on your personal ownership."
            ),
            suggested_answer=(
                "Keep Situation/Task under 30 seconds, detail your root-cause debugging and team "
                "communication steps in Action, and finish with a measurable Result."
            ),
        )
    )

    # 5. Project Explanation
    proj_hint = projects[0] if projects else f"your core {role_title} capstone or portfolio project"
    items.append(
        InterviewQuestionItem(
            question_type="project",
            category_label="Project Explanation",
            difficulty="medium",
            focus_skill="Architecture & Tradeoffs",
            question=(
                f"Walk through the architecture, schema, security boundaries, and hardest tradeoff "
                f"you made in {proj_hint}."
            ),
            beginner_explanation=(
                "Project walkthroughs evaluate real ownership: design choices, failures fixed, and tests."
            ),
            suggested_answer=(
                "Structure cleanly: Problem -> Tech Stack -> Data Flow -> Hardest Bug & Root Cause "
                "-> Verification/Testing."
            ),
        )
    )

    # 6. Company-Based Interview Questions (transparently curated pattern)
    company_focus = matched[0] if matched else role_title
    items.append(
        InterviewQuestionItem(
            question_type="company",
            category_label="Company-Based Interview Questions",
            difficulty=diff_stretch,
            focus_skill=f"Product & GCC Pattern ({company_focus})",
            source_label="Curated Practice Pattern (Unofficial — CareerLens Practice Bank)",
            company_style_tag="India Product & GCC Style",
            question=(
                f"[Product Engineering Pattern] Suppose an API or pipeline built for {role_title} "
                f"suddenly hits 10x traffic spikes or noisy data using {company_focus}. How would "
                "you diagnose bottlenecks and protect reliability?"
            ),
            beginner_explanation=(
                "Product companies & GCCs test production thinking: metrics, caching, retries, and "
                "graceful degradation. Marked explicitly as an unofficial curated pattern."
            ),
            suggested_answer=(
                "Check latency/error telemetry first, inspect slow DB queries/indexes, add timeouts + "
                "bounded retries + caching or pagination, and verify under load tests."
            ),
        )
    )

    return items


def _build_local_mock_question(
    ctx: CandidateInterviewContext,
    *,
    category: str,
    turn_index: int,
    previous_questions: Sequence[str],
    last_weak_points: Sequence[str] = (),
    ai_note: str = "",
) -> MockQuestionDraft:
    """Select an unasked personalized question tailored to role, experience, gaps & turn."""
    cat = category.strip().lower()
    pack = generate_interview_prep_pack(
        role_title=ctx.role_title,
        matched_skills=ctx.matched_skills,
        missing_skills=ctx.missing_skills,
        experience_level=ctx.experience_level,
        opportunity_mode="Internship"
        if ctx.experience_level in {"Student", "Internship"}
        else "Full-Time Job",
        projects=ctx.projects,
    )
    cat_items = [q for q in pack if q.question_type == cat]
    if not cat_items:
        cat_items = pack

    seen = {" ".join(q.lower().split()) for q in previous_questions}
    for item in cat_items:
        norm = " ".join(item.question.lower().split())
        if norm not in seen:
            concepts = tuple(
                c for c in [item.focus_skill, *ctx.matched_skills[:2], *ctx.missing_skills[:1]] if c
            )
            return MockQuestionDraft(
                category=cat,
                focus_topic=item.focus_skill,
                difficulty=item.difficulty,
                question_text=item.question,
                expected_concepts=concepts[:5],
                source_label=item.source_label,
                used_ai=False,
                ai_note=ai_note,
            )

    # Dynamic follow-up synthesis tailored to skills, gaps & experience without repeating
    focus_pool = list(ctx.missing_skills) + list(ctx.matched_skills) or [ctx.role_title]
    focus = focus_pool[(turn_index - 1) % len(focus_pool)]
    weak_hint = last_weak_points[0] if last_weak_points else ""

    if cat == "behavioral":
        q_text = (
            f"Describe a time when constructive feedback changed how you approached '{focus}' "
            f"or debugging during a team milestone for {ctx.role_title}."
        )
        concepts = ("Situation", "Task", "Action", "Result", focus)
    elif cat == "hr":
        q_text = (
            f"As a {ctx.experience_level} candidate targeting {ctx.role_title}, how do you prioritize "
            f"learning '{focus}' alongside deliverables?"
        )
        concepts = ("Motivation", "Learning plan", focus, ctx.role_title)
    elif cat == "project":
        proj = ctx.projects[0] if ctx.projects else f"your recent {ctx.role_title} build"
        q_text = (
            f"If you rebuilt {proj} today for higher scale and reliability, what would you change "
            f"first around '{focus}' and testing?"
        )
        concepts = ("Architecture", "Tradeoffs", "Testing", focus)
    elif cat == "company":
        q_text = (
            f"[Curated GCC / Product Scenario] Design clean error handling, validation, and "
            f"observability for a {ctx.role_title} service relying on '{focus}'."
        )
        concepts = ("Validation", "Error handling", "Observability", focus)
    elif cat == "coding":
        q_text = (
            f"How would you test and optimize an algorithm or data processing step using '{focus}' "
            f"for edge cases like empty collections, duplicates, and large input sizes?"
        )
        concepts = ("Edge cases", "Complexity", "Testing", focus)
    else:
        follow_focus = f" — specifically addressing {weak_hint}" if weak_hint else ""
        q_text = (
            f"At the {ctx.experience_level} level for {ctx.role_title}, compare key design "
            f"tradeoffs and common failure modes when using '{focus}'{follow_focus}."
        )
        concepts = (focus, "Tradeoffs", "Failure modes", "Verification")

    src = (
        "Curated Practice Pattern (Unofficial — CareerLens Personalized Fallback)"
        if cat == "company"
        else "CareerLens Personalized Practice Bank"
    )
    return MockQuestionDraft(
        category=cat,
        focus_topic=focus,
        difficulty="easy" if ctx.experience_level in {"Student", "Internship"} else "medium",
        question_text=q_text,
        expected_concepts=tuple(dict.fromkeys(c for c in concepts if c)),
        source_label=src,
        used_ai=False,
        ai_note=ai_note,
    )


def generate_mock_interview_question(
    *,
    settings: AppSettings,
    consent_external_ai: bool,
    candidate_ctx: CandidateInterviewContext,
    category: str,
    turn_index: int,
    previous_questions: Sequence[str] = (),
    last_weak_points: Sequence[str] = (),
    allow_external_ai: bool = True,
    db_path: Path | None = None,
    transport: httpx.BaseTransport | None = None,
) -> MockQuestionDraft:
    """Generate one tailored interview question via Gemini when enabled, or local fallback."""
    cat = category.strip().lower()
    if cat not in _CATEGORY_LABELS:
        cat = "technical"

    if not allow_external_ai:
        return _build_local_mock_question(
            candidate_ctx,
            category=cat,
            turn_index=turn_index,
            previous_questions=previous_questions,
            last_weak_points=last_weak_points,
            ai_note="External AI disabled for this request; using local personalized question.",
        )

    if not settings.has_gemini_credentials or settings.gemini_api_key is None:
        return _build_local_mock_question(
            candidate_ctx,
            category=cat,
            turn_index=turn_index,
            previous_questions=previous_questions,
            last_weak_points=last_weak_points,
            ai_note="Gemini API key not configured; using local personalized question bank.",
        )

    company_rule = (
        "CRITICAL: For company-based category, frame realistic product/GCC engineering patterns and "
        "NEVER claim any prompt is an official leaked company question."
        if cat == "company"
        else ""
    )
    sys_prompt = (
        "You are an expert technical interviewer for Indian IT careers (CareerLens AI). "
        "Ask ONE clear, realistic interview question tailored to the candidate's target occupation, "
        "experience level, skills, priority gaps, and previous turn performance. "
        f"{company_rule} Do not repeat any previously asked question."
    )
    payload = {
        "target_role": candidate_ctx.role_title,
        "experience_level": candidate_ctx.experience_level,
        "category": category_display_label(cat),
        "turn_index": turn_index,
        "matched_skills": list(candidate_ctx.matched_skills[:8]) if consent_external_ai else [],
        "priority_skill_gaps": (
            list(candidate_ctx.missing_skills[:5]) if consent_external_ai else []
        ),
        "project_snippets": list(candidate_ctx.projects[:2]) if consent_external_ai else [],
        "roadmap_next": candidate_ctx.next_milestone if consent_external_ai else "",
        "previous_questions": [q[:180] for q in previous_questions[-6:]],
        "areas_to_probe_from_last_answer": list(last_weak_points[:3]),
    }

    api_key = settings.gemini_api_key.get_secret_value()
    secrets = settings.secret_values()
    primary_model = _normalize_model_id(settings.gemini_model)
    last_note = "Gemini unavailable; using local personalized question bank."

    for candidate_model in _candidate_models(primary_model, allow_fallback=(transport is None)):
        client, http_client = _build_genai_client(
            api_key=api_key,
            timeout_seconds=settings.http_timeout_seconds,
            transport=transport,
        )
        t0 = time.monotonic()
        try:
            resp = client.models.generate_content(
                model=candidate_model,
                contents=json.dumps(payload, ensure_ascii=False),
                config=genai_types.GenerateContentConfig(
                    system_instruction=sys_prompt,
                    temperature=0.45,
                    max_output_tokens=450,
                    response_mime_type="application/json",
                    response_schema=_GeminiQuestionSchema,
                ),
            )
            latency_ms = int((time.monotonic() - t0) * 1000)
            raw_txt = str(getattr(resp, "text", None) or "").strip()
            parsed = _GeminiQuestionSchema.model_validate_json(raw_txt)
            q_clean = " ".join(parsed.question_text.split()).strip()
            if not q_clean or q_clean.lower() in {q.lower() for q in previous_questions}:
                raise ValueError("Empty or duplicate AI question")
            _record_gemini_usage(
                db_path,
                endpoint=f"models/{candidate_model}:generateContent",
                http_status=200,
                latency_ms=latency_ms,
                success=True,
                status_label="interview_question",
            )
            src_label = (
                f"Curated Pattern via Gemini ({candidate_model})"
                if cat == "company"
                else f"Live AI Interviewer ({candidate_model})"
            )
            return MockQuestionDraft(
                category=cat,
                focus_topic=(parsed.focus_topic or candidate_ctx.role_title)[:80],
                difficulty=parsed.difficulty
                if parsed.difficulty in {"easy", "medium", "hard"}
                else "medium",
                question_text=q_clean[:900],
                expected_concepts=tuple(str(c)[:50] for c in parsed.expected_concepts[:5] if c),
                source_label=src_label,
                used_ai=True,
            )
        except Exception as exc:
            latency_ms = int((time.monotonic() - t0) * 1000)
            err_code, status_code, msg = _classify_gemini_exception(exc, secrets=secrets)
            last_note = redact_sensitive_text(msg, extra_secrets=secrets)
            _record_gemini_usage(
                db_path,
                endpoint=f"models/{candidate_model}:generateContent",
                http_status=status_code,
                latency_ms=latency_ms,
                success=False,
                error_code=err_code,
                status_label="interview_question_error",
            )
            if err_code in {"invalid_key", "free_tier_unavailable"}:
                break
        finally:
            http_client.close()

    return _build_local_mock_question(
        candidate_ctx,
        category=cat,
        turn_index=turn_index,
        previous_questions=previous_questions,
        last_weak_points=last_weak_points,
        ai_note=last_note,
    )


def _tokenize_meaningful(text: str) -> set[str]:
    return {
        tok.lower()
        for tok in _WORD_RE.findall(text or "")
        if tok.lower() not in _STOPWORDS and len(tok) >= 2
    }


def _evaluate_answer_locally(
    *,
    question_text: str,
    answer_text: str,
    role_title: str,
    category: str,
    expected_concepts: Sequence[str],
    ai_status: str,
    evaluation_note: str,
) -> AnswerEvaluationResult:
    """Compute transparent deterministic rubric evaluation strictly from real answer content."""
    clean_ans = " ".join((answer_text or "").strip().split())
    words = [w for w in clean_ans.split(" ") if w]
    word_count = len(words)
    ans_tokens = _tokenize_meaningful(clean_ans)

    if word_count == 0 or not ans_tokens:
        return AnswerEvaluationResult(
            score=0.0,
            technical_accuracy=0.0,
            relevance_score=0.0,
            clarity_score=0.0,
            strengths=(),
            missing_points=(
                "No substantive answer text was provided.",
                "Include the core concept, reasoning, and one concrete example.",
            ),
            suggested_answer=(
                f"For '{question_text[:120]}', start with a clear definition or approach, "
                "explain the main trade-off or step-by-step flow, and end with one concrete example or metric."
            ),
            improvement_tips=(
                "Write at least 3–4 structured sentences rather than submitting blank or placeholder text.",
                "Use the Context -> Approach -> Tradeoff/Edge Case -> Outcome structure.",
            ),
            evaluation_source="local_rubric",
            evaluation_note=evaluation_note or "Evaluated against actual submitted answer text.",
            ai_status=ai_status,
        )

    if word_count < 6 or len(ans_tokens) < 4:
        return AnswerEvaluationResult(
            score=18.0,
            technical_accuracy=15.0,
            relevance_score=25.0,
            clarity_score=20.0,
            strengths=("Submitted an initial short response.",),
            missing_points=(
                "Answer is too brief to demonstrate technical understanding or problem solving.",
                "Missing reasoning, concrete implementation details, and edge cases.",
            ),
            suggested_answer=(
                f"Expand your answer to directly address '{question_text[:120]}': define the core "
                "mechanism, walk through how you apply it in a real project, and mention edge cases or testing."
            ),
            improvement_tips=(
                "Aim for 50–120 clear words explaining *why* as well as *what*.",
                "Add one specific example or complexity/reliability consideration.",
            ),
            evaluation_source="local_rubric",
            evaluation_note=evaluation_note,
            ai_status=ai_status,
        )

    q_tokens = _tokenize_meaningful(question_text + " " + " ".join(expected_concepts))
    overlap = sorted(q_tokens & ans_tokens)
    coverage_ratio = len(overlap) / max(1, min(len(q_tokens), 8))

    low = clean_ans.lower()
    has_reasoning = any(
        kw in low
        for kw in (
            "because",
            "therefore",
            "tradeoff",
            "trade-off",
            "however",
            "instead",
            "for example",
            "such as",
            "when",
            "avoid",
            "prevent",
        )
    )
    has_engineering_depth = any(
        kw in low
        for kw in (
            "test",
            "edge case",
            "error",
            "latency",
            "cache",
            "index",
            "complexity",
            "o(",
            "schema",
            "api",
            "query",
            "security",
            "validate",
            "async",
            "scale",
            "log",
            "metric",
            "situation",
            "action",
            "result",
        )
    )
    sentence_count = max(1, len([s for s in re.split(r"[.!?]+", clean_ans) if s.strip()]))

    relevance = min(
        96.0, round(28.0 + coverage_ratio * 58.0 + (8.0 if word_count >= 25 else 0.0), 1)
    )
    tech_acc = min(
        95.0,
        round(
            24.0
            + coverage_ratio * 38.0
            + (16.0 if has_engineering_depth else 0.0)
            + (10.0 if has_reasoning else 0.0)
            + min(10.0, word_count / 12.0),
            1,
        ),
    )
    clarity = min(
        95.0,
        round(
            30.0
            + min(30.0, word_count * 0.45)
            + min(18.0, sentence_count * 6.0)
            + (12.0 if has_reasoning else 0.0),
            1,
        ),
    )
    overall = round(0.45 * tech_acc + 0.30 * relevance + 0.25 * clarity, 1)

    strengths: list[str] = []
    if overlap:
        strengths.append(f"Addressed relevant concepts directly: {', '.join(overlap[:4])}.")
    if word_count >= 35 and sentence_count >= 2:
        strengths.append("Provided a multi-sentence structured explanation.")
    if has_reasoning:
        strengths.append("Included cause-and-effect or trade-off reasoning.")
    if has_engineering_depth:
        strengths.append("Mentioned practical verification, edge-case, or system considerations.")
    if not strengths:
        strengths.append("Stayed on topic for the role context.")

    missing_pts: list[str] = []
    missed_concepts = [c for c in expected_concepts if not (_tokenize_meaningful(c) & ans_tokens)]
    if missed_concepts:
        missing_pts.append(f"Did not explicitly cover: {', '.join(missed_concepts[:3])}.")
    if not has_engineering_depth:
        missing_pts.append(
            "Missing concrete verification, edge-case, complexity, or measurable outcome details."
        )
    if not has_reasoning:
        missing_pts.append(
            "Explain *why* you chose this approach and compare one alternative/trade-off."
        )
    if word_count < 30:
        missing_pts.append("Expand brevity with a concrete project or implementation example.")

    tips: list[str] = [
        f"Tie your answer explicitly to real {role_title} engineering tradeoffs and failure handling.",
        "Follow Definition/Context -> Step-by-Step Mechanism -> Edge Case/Testing -> Concrete Outcome."
        if category not in {"behavioral", "hr"}
        else "Use strict STAR structure keeping Situation brief and emphasizing measurable Results.",
    ]
    suggested = (
        f"A strong {role_title} answer would cover {', '.join(expected_concepts[:3]) or 'the core mechanism'}, "
        "walk through an example implementation or scenario, note at least one edge case or bottleneck, "
        "and mention how you verified correctness."
    )

    return AnswerEvaluationResult(
        score=overall,
        technical_accuracy=tech_acc,
        relevance_score=relevance,
        clarity_score=clarity,
        strengths=tuple(strengths[:4]),
        missing_points=tuple(missing_pts[:4]),
        suggested_answer=suggested,
        improvement_tips=tuple(tips[:4]),
        evaluation_source="local_rubric",
        evaluation_note=evaluation_note,
        ai_status=ai_status,
    )


def evaluate_interview_answer(
    *,
    settings: AppSettings,
    consent_external_ai: bool,
    role_title: str,
    experience_level: str,
    category: str,
    question_text: str,
    answer_text: str,
    expected_concepts: Sequence[str] = (),
    allow_external_ai: bool = True,
    db_path: Path | None = None,
    transport: httpx.BaseTransport | None = None,
) -> AnswerEvaluationResult:
    """Evaluate the candidate's actual submitted answer cleanly with Gemini or honest local rubric."""
    clean_ans = " ".join((answer_text or "").strip().split())
    words = [w for w in clean_ans.split(" ") if w]
    if len(words) < 6:
        return _evaluate_answer_locally(
            question_text=question_text,
            answer_text=clean_ans,
            role_title=role_title,
            category=category,
            expected_concepts=expected_concepts,
            ai_status="local",
            evaluation_note="Short/empty answer evaluated immediately with deterministic rubric.",
        )

    if not allow_external_ai:
        return _evaluate_answer_locally(
            question_text=question_text,
            answer_text=clean_ans,
            role_title=role_title,
            category=category,
            expected_concepts=expected_concepts,
            ai_status="local",
            evaluation_note="External AI disabled for this evaluation; scored with deterministic rubric.",
        )

    if not settings.has_gemini_credentials or settings.gemini_api_key is None:
        return _evaluate_answer_locally(
            question_text=question_text,
            answer_text=clean_ans,
            role_title=role_title,
            category=category,
            expected_concepts=expected_concepts,
            ai_status="unconfigured",
            evaluation_note=(
                "Gemini API key not configured. Using local deterministic rubric on your actual answer."
            ),
        )

    sys_prompt = (
        "You are a strict, constructive senior technical interviewer evaluating a real candidate response. "
        "Score ONLY what is actually present in the candidate's submitted answer. "
        "NEVER inflate scores for vague, off-topic, or incomplete answers. "
        "Provide factual strengths observed in the answer, concrete missing points/mistakes, "
        "a concise model improved answer, and actionable next-question tips."
    )
    user_payload = {
        "target_role": role_title,
        "experience_level": experience_level,
        "category": category_display_label(category),
        "question": question_text[:900],
        "expected_concepts": list(expected_concepts[:6]),
        "candidate_submitted_answer": clean_ans[:3500],
    }

    api_key = settings.gemini_api_key.get_secret_value()
    secrets = settings.secret_values()
    primary_model = _normalize_model_id(settings.gemini_model)
    last_err = "provider_error"
    last_note = (
        "Gemini evaluation unavailable; scored transparently with local deterministic rubric."
    )

    for candidate_model in _candidate_models(primary_model, allow_fallback=(transport is None)):
        client, http_client = _build_genai_client(
            api_key=api_key,
            timeout_seconds=settings.http_timeout_seconds,
            transport=transport,
        )
        t0 = time.monotonic()
        try:
            resp = client.models.generate_content(
                model=candidate_model,
                contents=json.dumps(user_payload, ensure_ascii=False),
                config=genai_types.GenerateContentConfig(
                    system_instruction=sys_prompt,
                    temperature=0.2,
                    max_output_tokens=750,
                    response_mime_type="application/json",
                    response_schema=_GeminiEvalSchema,
                ),
            )
            latency_ms = int((time.monotonic() - t0) * 1000)
            raw_txt = str(getattr(resp, "text", None) or "").strip()
            parsed = _GeminiEvalSchema.model_validate_json(raw_txt)
            _record_gemini_usage(
                db_path,
                endpoint=f"models/{candidate_model}:generateContent",
                http_status=200,
                latency_ms=latency_ms,
                success=True,
                status_label="interview_eval",
            )
            return AnswerEvaluationResult(
                score=round(max(0.0, min(100.0, parsed.score)), 1),
                technical_accuracy=round(max(0.0, min(100.0, parsed.technical_accuracy)), 1),
                relevance_score=round(max(0.0, min(100.0, parsed.relevance_score)), 1),
                clarity_score=round(max(0.0, min(100.0, parsed.clarity_score)), 1),
                strengths=tuple(str(s).strip() for s in parsed.strengths[:5] if str(s).strip()),
                missing_points=tuple(
                    str(m).strip() for m in parsed.missing_points[:5] if str(m).strip()
                ),
                suggested_answer=parsed.suggested_answer.strip()[:1800],
                improvement_tips=tuple(
                    str(t).strip() for t in parsed.improvement_tips[:5] if str(t).strip()
                ),
                evaluation_source="gemini",
                evaluation_note=f"Evaluated live via {candidate_model} ({latency_ms} ms).",
                ai_status="live_ai",
            )
        except Exception as exc:
            latency_ms = int((time.monotonic() - t0) * 1000)
            err_code, status_code, msg = _classify_gemini_exception(exc, secrets=secrets)
            last_err = err_code
            last_note = redact_sensitive_text(msg, extra_secrets=secrets)
            _record_gemini_usage(
                db_path,
                endpoint=f"models/{candidate_model}:generateContent",
                http_status=status_code,
                latency_ms=latency_ms,
                success=False,
                error_code=err_code,
                status_label="interview_eval_error",
            )
            if err_code in {"invalid_key", "free_tier_unavailable"}:
                break
        finally:
            http_client.close()

    return _evaluate_answer_locally(
        question_text=question_text,
        answer_text=clean_ans,
        role_title=role_title,
        category=category,
        expected_concepts=expected_concepts,
        ai_status=last_err,
        evaluation_note=last_note,
    )


def build_session_final_report(
    *,
    session: dict[str, Any],
    turns: Sequence[dict[str, Any]],
    candidate_ctx: CandidateInterviewContext | None = None,
) -> dict[str, Any]:
    """Compute genuine post-interview report strictly from recorded session turns."""
    if not turns:
        return {
            "session_id": int(session.get("id") or 0),
            "role_title": str(session.get("role_title") or ""),
            "category": str(session.get("category") or "technical"),
            "questions_answered": 0,
            "overall_score": 0.0,
            "avg_technical_accuracy": 0.0,
            "avg_relevance": 0.0,
            "avg_clarity": 0.0,
            "readiness_band": "Incomplete Session",
            "strongest_areas": [],
            "focus_areas": [
                "Complete at least one interview response to generate detailed insights."
            ],
            "recommendations": [
                "Restart a short mock round and focus on concrete examples and edge cases."
            ],
        }

    avg_score = round(sum(float(t["score"]) for t in turns) / len(turns), 1)
    avg_acc = round(sum(float(t["technical_accuracy"]) for t in turns) / len(turns), 1)
    avg_rel = round(sum(float(t["relevance_score"]) for t in turns) / len(turns), 1)
    avg_cla = round(sum(float(t["clarity_score"]) for t in turns) / len(turns), 1)

    if avg_score >= 80.0:
        band = "Strong Interview Readiness"
    elif avg_score >= 60.0:
        band = "Solid Progress — Polish Depth"
    elif avg_score >= 40.0:
        band = "Developing Foundation"
    else:
        band = "Needs Targeted Practice"

    topic_map: dict[str, list[float]] = {}
    missing_accum: list[str] = []
    for t in turns:
        topic = str(t.get("focus_topic") or t.get("category") or "Core").strip()
        topic_map.setdefault(topic, []).append(float(t["score"]))
        for m in t.get("missing_points") or []:
            ms = str(m).strip()
            if ms and ms not in missing_accum:
                missing_accum.append(ms)

    topic_ranked = sorted(
        ((k, round(sum(v) / len(v), 1)) for k, v in topic_map.items()),
        key=lambda x: (-x[1], x[0]),
    )
    strongest = [f"{name} ({sc}/100)" for name, sc in topic_ranked if sc >= 60.0][:3]
    weakest = [f"{name} ({sc}/100)" for name, sc in reversed(topic_ranked) if sc < 70.0][:3]

    recs: list[str] = []
    if avg_acc < avg_cla:
        recs.append(
            "Strengthen concrete technical depth, edge-case coverage, and system trade-offs."
        )
    if avg_rel < 65.0:
        recs.append(
            "Echo the exact constraint or scenario asked before diving into background details."
        )
    if any(int(t.get("timed_out") or 0) == 1 for t in turns):
        recs.append(
            "Practice concise 90-second summaries so answers finish cleanly within the timer."
        )
    if candidate_ctx and candidate_ctx.missing_skills:
        recs.append(
            "Revise priority career skill gaps in Learning Roadmap: "
            + ", ".join(candidate_ctx.missing_skills[:3])
        )
    if not recs:
        recs.append("Keep practicing timed hard/system scenarios to raise consistency above 85%.")

    return {
        "session_id": int(session.get("id") or 0),
        "role_title": str(session.get("role_title") or ""),
        "category": str(session.get("category") or "technical"),
        "questions_answered": len(turns),
        "overall_score": avg_score,
        "avg_technical_accuracy": avg_acc,
        "avg_relevance": avg_rel,
        "avg_clarity": avg_cla,
        "readiness_band": band,
        "strongest_areas": strongest,
        "focus_areas": weakest or missing_accum[:3],
        "key_gaps_observed": missing_accum[:4],
        "recommendations": recs[:4],
    }
