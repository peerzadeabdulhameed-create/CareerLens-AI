"""Structured domain-organized IT skill self-assessment engine."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict


@dataclass(frozen=True, slots=True)
class AssessmentQuestion:
    """Single skill self-rating item linked to a standardized ESCO IT skill label."""

    qid: str
    skill_label: str
    prompt: str


ASSESSMENT_TRACKS: dict[str, tuple[AssessmentQuestion, ...]] = {
    "Python & Backend Engineering": (
        AssessmentQuestion(
            "py_lang",
            "Python (computer programming)",
            "Building modular Python applications, OOP classes, and backend APIs.",
        ),
        AssessmentQuestion(
            "py_sql",
            "SQL",
            "Writing normalized schemas, joins, indexes, and parameterized queries.",
        ),
        AssessmentQuestion(
            "py_git",
            "Git",
            "Branching, pull requests, merge conflict resolution, and release workflows.",
        ),
        AssessmentQuestion(
            "py_debug",
            "debug software",
            "Diagnosing runtime errors, reading tracebacks, and writing unit tests.",
        ),
        AssessmentQuestion(
            "py_patterns",
            "use software design patterns",
            "Applying clean separation of concerns, REST API layering, and error handling.",
        ),
    ),
    "Web, Frontend & Full Stack": (
        AssessmentQuestion(
            "web_js",
            "JavaScript",
            "DOM interaction, async/await requests, and modern ES6+ application logic.",
        ),
        AssessmentQuestion(
            "web_html_css",
            "HTML",
            "Semantic accessible markup, responsive grids, and cross-browser styling.",
        ),
        AssessmentQuestion(
            "web_react",
            "React",
            "Component state management, hooks, routing, and API integration.",
        ),
        AssessmentQuestion(
            "web_api",
            "design application user interface",
            "Designing responsive layouts and integrating REST endpoints securely.",
        ),
        AssessmentQuestion(
            "web_sdlc",
            "systems development life-cycle",
            "Planning, testing, and deploying web applications end to end.",
        ),
    ),
    "Data Analytics, AI & ML": (
        AssessmentQuestion(
            "ai_py",
            "Python (computer programming)",
            "Data cleaning and analytical scripting with structured datasets.",
        ),
        AssessmentQuestion(
            "ai_ds",
            "data science",
            "Exploratory data analysis, visualization, and statistical reasoning.",
        ),
        AssessmentQuestion(
            "ai_ml",
            "machine learning",
            "Training, cross-validating, and evaluating classical ML models responsibly.",
        ),
        AssessmentQuestion(
            "ai_nlp",
            "principles of artificial intelligence",
            "Applying TF-IDF, similarity metrics, or AI pipelines with clear limitations.",
        ),
        AssessmentQuestion(
            "ai_etl",
            "data extraction, transformation and loading tools",
            "Validating messy CSV/JSON feeds, deduplicating rows, and handling missing data.",
        ),
    ),
    "Cloud, DevOps & Databases": (
        AssessmentQuestion(
            "ops_cloud",
            "cloud computing",
            "Configuring cloud compute/storage, environment variables, and secrets safely.",
        ),
        AssessmentQuestion(
            "ops_docker",
            "Docker",
            "Containerizing services and writing reproducible runtime configurations.",
        ),
        AssessmentQuestion(
            "ops_linux",
            "Linux",
            "Navigating Linux shells, permissions, processes, and service logs.",
        ),
        AssessmentQuestion(
            "ops_dbms",
            "database management systems",
            "Managing relational databases, integrity checks, and verified backups.",
        ),
        AssessmentQuestion(
            "ops_cicd",
            "continuous integration",
            "Automating linting, pytest suites, and deployment verification gates.",
        ),
    ),
    "Cybersecurity, Networking & QA": (
        AssessmentQuestion(
            "sec_net",
            "computer networking",
            "Understanding TCP/IP, DNS, TLS, HTTP status codes, and firewall rules.",
        ),
        AssessmentQuestion(
            "sec_cyber",
            "cyber security",
            "Mitigating SQL injection, XSS, broken access control (IDOR), and secret leaks.",
        ),
        AssessmentQuestion(
            "sec_qa",
            "software testing",
            "Designing automated unit, integration, and regression test suites.",
        ),
        AssessmentQuestion(
            "sec_auth",
            "manage user access",
            "Implementing password hashing, RBAC boundaries, and session invalidation.",
        ),
        AssessmentQuestion(
            "sec_audit",
            "audit security compliance",
            "Reviewing logs, dependency risks, and input validation boundaries.",
        ),
    ),
}

SELF_ASSESSMENT_DISCLAIMER = (
    "Self-reported skill familiarity rating (1–5 scale). Represents candidate self-evaluation "
    "only and is NOT an objectively proctored exam or verified proficiency credential."
)


class AssessmentEvaluation(BaseModel):
    """Structured explainable summary of one completed IT skill self-assessment."""

    model_config = ConfigDict(frozen=True)

    category_name: str
    average_score: float
    readiness_percent: float
    responses: dict[str, int]
    strengths: tuple[str, ...]
    improvement_areas: tuple[str, ...]
    assessed_skills: tuple[str, ...]
    disclaimer_note: str = SELF_ASSESSMENT_DISCLAIMER


def evaluate_skill_assessment(
    category_name: str,
    ratings: Mapping[str, int],
) -> AssessmentEvaluation:
    """Compute transparent average score, strengths (>=4), and focus areas (<=2)."""
    if category_name not in ASSESSMENT_TRACKS:
        raise ValueError(f"Unsupported assessment track: {category_name}")

    questions = ASSESSMENT_TRACKS[category_name]
    cleaned: dict[str, int] = {}
    strengths: list[str] = []
    improvements: list[str] = []
    assessed: list[str] = []

    for q in questions:
        raw_val = ratings.get(q.qid, ratings.get(q.skill_label, 1))
        score = int(raw_val)
        if score < 1 or score > 5:
            raise ValueError(f"Rating for '{q.skill_label}' must be between 1 and 5.")
        cleaned[q.skill_label] = score
        if score >= 4:
            strengths.append(q.skill_label)
        elif score <= 2:
            improvements.append(q.skill_label)
        if score >= 3:
            assessed.append(q.skill_label)

    avg = round(sum(cleaned.values()) / len(cleaned), 2)
    pct = round(((avg - 1.0) / 4.0) * 100.0, 1)

    return AssessmentEvaluation(
        category_name=category_name,
        average_score=avg,
        readiness_percent=pct,
        responses=cleaned,
        strengths=tuple(strengths),
        improvement_areas=tuple(improvements),
        assessed_skills=tuple(dict.fromkeys(assessed)),
    )
