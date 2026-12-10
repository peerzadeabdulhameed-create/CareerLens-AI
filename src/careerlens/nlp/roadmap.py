"""Deterministic ESCO-grounded personalized learning roadmap generator."""

from __future__ import annotations

import math
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from careerlens.db.connection import get_connection
from careerlens.nlp.matcher import OccupationRecommendation

# Verified official documentation URLs (never fabricated course fees or certificates)
_OFFICIAL_DOC_LINKS: tuple[tuple[str, tuple[str, str]], ...] = (
    ("fastapi", ("FastAPI Official Documentation", "https://fastapi.tiangolo.com/")),
    ("django", ("Django Official Documentation", "https://docs.djangoproject.com/en/stable/")),
    ("flask", ("Flask Official Documentation", "https://flask.palletsprojects.com/")),
    ("spring boot", ("Spring Boot Reference Documentation", "https://docs.spring.io/spring-boot/index.html")),
    ("asp.net", ("ASP.NET Core Documentation", "https://learn.microsoft.com/en-us/aspnet/core/")),
    ("nestjs", ("NestJS Official Documentation", "https://docs.nestjs.com/")),
    ("express", ("Express.js Official Guide", "https://expressjs.com/")),
    ("next.js", ("Next.js Official Documentation", "https://nextjs.org/docs")),
    ("react three fiber", ("React Three Fiber Docs", "https://r3f.docs.pmnd.rs/")),
    ("react native", ("React Native Documentation", "https://reactnative.dev/docs/getting-started")),
    ("react", ("React Official Documentation", "https://react.dev/learn")),
    ("vue", ("Vue.js Official Guide", "https://vuejs.org/guide/introduction.html")),
    ("angular", ("Angular Official Documentation", "https://angular.dev/")),
    ("tailwind", ("Tailwind CSS Documentation", "https://tailwindcss.com/docs")),
    ("three.js", ("Three.js Official Documentation", "https://threejs.org/docs/")),
    ("webgl", ("MDN WebGL API Guide", "https://developer.mozilla.org/en-US/docs/Web/API/WebGL_API")),
    ("gsap", ("GSAP Official Documentation", "https://gsap.com/docs/v3/")),
    ("typescript", ("TypeScript Handbook", "https://www.typescriptlang.org/docs/handbook/intro.html")),
    ("javascript", ("MDN Web Docs — JavaScript", "https://developer.mozilla.org/en-US/docs/Web/JavaScript")),
    ("node.js", ("Node.js Official Documentation", "https://nodejs.org/docs/latest/api/")),
    ("python", ("Python Official Documentation", "https://docs.python.org/3/tutorial/")),
    ("rust", ("The Rust Programming Language", "https://doc.rust-lang.org/book/")),
    ("kotlin", ("Kotlin Official Documentation", "https://kotlinlang.org/docs/home.html")),
    ("swift", ("Swift.org Documentation", "https://www.swift.org/documentation/")),
    ("flutter", ("Flutter Official Documentation", "https://docs.flutter.dev/")),
    ("dart", ("Dart Language Tour", "https://dart.dev/language")),
    ("java", ("Oracle Java Documentation", "https://docs.oracle.com/en/java/")),
    ("postgresql", ("PostgreSQL Official Documentation", "https://www.postgresql.org/docs/current/")),
    ("mongodb", ("MongoDB Official Manual", "https://www.mongodb.com/docs/manual/")),
    ("redis", ("Redis Official Documentation", "https://redis.io/docs/latest/")),
    ("elasticsearch", ("Elasticsearch Official Guide", "https://www.elastic.co/guide/index.html")),
    ("sqlite", ("SQLite Official Documentation", "https://sqlite.org/docs.html")),
    ("sql", ("PostgreSQL Official SQL Docs", "https://www.postgresql.org/docs/current/tutorial.html")),
    ("database", ("PostgreSQL Database Design & SQL Docs", "https://www.postgresql.org/docs/current/tutorial.html")),
    ("graphql", ("GraphQL Official Learn", "https://graphql.org/learn/")),
    ("html", ("MDN Web Docs — HTML", "https://developer.mozilla.org/en-US/docs/Web/HTML")),
    ("css", ("MDN Web Docs — CSS", "https://developer.mozilla.org/en-US/docs/Web/CSS")),
    ("pytorch", ("PyTorch Official Tutorials", "https://pytorch.org/tutorials/")),
    ("tensorflow", ("TensorFlow Official Guide", "https://www.tensorflow.org/guide")),
    ("hugging face", ("Hugging Face Transformers Docs", "https://huggingface.co/docs/transformers/index")),
    ("opencv", ("OpenCV Official Documentation", "https://docs.opencv.org/")),
    ("scikit-learn", ("scikit-learn User Guide", "https://scikit-learn.org/stable/user_guide.html")),
    ("pandas", ("pandas User Guide", "https://pandas.pydata.org/docs/user_guide/index.html")),
    ("numpy", ("NumPy Official Documentation", "https://numpy.org/doc/stable/user/index.html")),
    ("apache spark", ("Apache Spark Documentation", "https://spark.apache.org/docs/latest/")),
    ("kafka", ("Apache Kafka Documentation", "https://kafka.apache.org/documentation/")),
    ("airflow", ("Apache Airflow Documentation", "https://airflow.apache.org/docs/apache-airflow/stable/")),
    ("llms", ("OpenAI / LLM Prompt Engineering Guide", "https://platform.openai.com/docs/guides/prompt-engineering")),
    ("rag", ("Hugging Face RAG Documentation", "https://huggingface.co/docs/transformers/model_doc/rag")),
    ("vector database", ("PostgreSQL pgvector Documentation", "https://github.com/pgvector/pgvector")),
    ("docker", ("Docker Official Docs", "https://docs.docker.com/get-started/")),
    ("kubernetes", ("Kubernetes Official Docs", "https://kubernetes.io/docs/home/")),
    ("terraform", ("Terraform Official Documentation", "https://developer.hashicorp.com/terraform/docs")),
    ("github actions", ("GitHub Actions Documentation", "https://docs.github.com/en/actions")),
    ("jenkins", ("Jenkins User Documentation", "https://www.jenkins.io/doc/")),
    ("azure", ("Microsoft Azure Documentation", "https://learn.microsoft.com/en-us/azure/")),
    ("google cloud", ("Google Cloud Documentation", "https://cloud.google.com/docs")),
    ("aws", ("AWS Cloud Documentation", "https://docs.aws.amazon.com/")),
    ("cloud computing", ("AWS Cloud Documentation", "https://docs.aws.amazon.com/")),
    ("playwright", ("Playwright Official Documentation", "https://playwright.dev/python/docs/intro")),
    ("selenium", ("Selenium Official Documentation", "https://www.selenium.dev/documentation/")),
    ("pytest", ("pytest Official Documentation", "https://docs.pytest.org/en/stable/")),
    ("junit", ("JUnit 5 User Guide", "https://junit.org/junit5/docs/current/user-guide/")),
    ("postman", ("Postman Learning Center", "https://learning.postman.com/docs/getting-started/overview/")),
    ("figma", ("Figma Help Center", "https://help.figma.com/hc/en-us")),
    ("git", ("Git Official Documentation", "https://git-scm.com/doc")),
    ("machine learning", ("scikit-learn User Guide", "https://scikit-learn.org/stable/user_guide.html")),
    ("data science", ("pandas User Guide", "https://pandas.pydata.org/docs/user_guide/index.html")),
    ("artificial intelligence", ("scikit-learn Supervised Learning", "https://scikit-learn.org/stable/supervised_learning.html")),
    ("owasp", ("OWASP Top Ten & Cheat Sheets", "https://cheatsheetseries.owasp.org/")),
    ("cyber security", ("OWASP Top Ten & Cheat Sheets", "https://cheatsheetseries.owasp.org/")),
    ("network security", ("NIST Cybersecurity Framework", "https://www.nist.gov/cyberframework")),
    ("software testing", ("pytest Official Documentation", "https://docs.pytest.org/en/stable/")),
    ("linux", ("The Linux Kernel / Man Pages", "https://www.kernel.org/doc/html/latest/")),
)


def lookup_official_learning_resource(
    skill_name: str,
    *,
    db_path: Path | None = None,
) -> tuple[str, str] | None:
    """Return a verified official documentation (label, URL) from DB or built-in map."""
    low = " ".join(skill_name.lower().split())
    if db_path is not None and db_path.is_file():
        conn = get_connection(db_path, read_only=True)
        try:
            rows = conn.execute(
                "SELECT skill_keyword, resource_label, resource_url "
                "FROM learning_resources ORDER BY LENGTH(skill_keyword) DESC;"
            ).fetchall()
            for r in rows:
                kw = str(r["skill_keyword"] or "").strip().lower()
                if kw and kw in low:
                    return str(r["resource_label"]), str(r["resource_url"])
        finally:
            conn.close()
    for kw, target in _OFFICIAL_DOC_LINKS:
        if kw in low:
            return target
    return None


class RoadmapItemSpec(BaseModel):
    """Single actionable milestone generated from an essential or optional skill gap."""

    model_config = ConfigDict(frozen=True)

    skill_code: str | None = None
    skill_name: str
    skill_type: str = "knowledge"
    priority_tier: str
    phase_order: int
    estimated_hours: int
    guidance_text: str
    official_resource_label: str | None = None
    official_resource_url: str | None = None


class RoadmapPlanSummary(BaseModel):
    """Complete phased learning roadmap for one target India IT occupation."""

    model_config = ConfigDict(frozen=True)

    occupation_id: int
    occupation_title: str
    category_name: str
    items: tuple[RoadmapItemSpec, ...]
    essential_count: int
    optional_count: int
    total_hours: int
    estimated_weeks: int


def load_skill_metadata_map(db_path: Path) -> dict[str, dict[str, Any]]:
    """Load canonical ESCO skill metadata indexed by lowercase preferred_label."""
    conn = get_connection(db_path, read_only=True)
    try:
        rows = conn.execute(
            """
            SELECT s.skill_code, s.preferred_label, s.skill_type, s.reuse_level, s.description
            FROM skills s
            INNER JOIN dataset_versions dv ON dv.id = s.dataset_version_id
            WHERE dv.validation_status = 'active';
            """
        ).fetchall()
        return {str(r["preferred_label"]).casefold(): dict(r) for r in rows}
    finally:
        conn.close()


def _estimate_hours(priority_tier: str, skill_type: str, experience_level: str) -> int:
    base = 12 if priority_tier == "essential" else 7
    if skill_type == "skill/competence" or skill_type == "tool_tech":
        base += 2
    if experience_level in {"student", "fresher"}:
        base += 2
    elif experience_level in {"mid", "senior"}:
        base = max(4, base - 3)
    return base


def _build_skill_guidance(
    *,
    skill_name: str,
    priority_tier: str,
    skill_type: str,
    description: str | None,
) -> str:
    clean_desc = " ".join(str(description or "").split())
    if len(clean_desc) > 180:
        clean_desc = clean_desc[:177].rstrip() + "..."

    if skill_type == "knowledge":
        practice = (
            f"Study core fundamentals of '{skill_name}', summarize architecture patterns, "
            "and solve applied technical exercises."
        )
    else:
        practice = (
            f"Build a small verifiable project or test suite demonstrating '{skill_name}' "
            "in a real India IT production scenario."
        )

    prefix = "Core requirement" if priority_tier == "essential" else "Growth specialization"
    if clean_desc:
        return f"{prefix}: {clean_desc} Action plan: {practice}"
    return f"{prefix}. Action plan: {practice}"


def generate_roadmap_plan(
    *,
    target_gap: OccupationRecommendation,
    skill_metadata: dict[str, dict[str, Any]],
    experience_level: str = "fresher",
    weekly_study_hours: int = 10,
    max_optional_items: int = 8,
    already_known_skills: Iterable[str] = (),
) -> RoadmapPlanSummary:
    """Build a deterministic 2-phase learning roadmap directly from missing ESCO skills."""
    known_low = {str(s).strip().casefold() for s in already_known_skills if str(s).strip()}
    items: list[RoadmapItemSpec] = []

    essential_gaps = [
        sk for sk in target_gap.missing_essential_skills if sk.casefold() not in known_low
    ]
    optional_gaps = [
        sk for sk in target_gap.missing_optional_skills if sk.casefold() not in known_low
    ][: max(0, int(max_optional_items))]

    for sk in essential_gaps:
        meta = skill_metadata.get(sk.casefold()) or {}
        st_type = str(meta.get("skill_type") or "knowledge")
        hrs = _estimate_hours("essential", st_type, experience_level)
        ref = lookup_official_learning_resource(sk)
        items.append(
            RoadmapItemSpec(
                skill_code=meta.get("skill_code"),
                skill_name=sk,
                skill_type=st_type,
                priority_tier="essential",
                phase_order=1,
                estimated_hours=hrs,
                guidance_text=_build_skill_guidance(
                    skill_name=sk,
                    priority_tier="essential",
                    skill_type=st_type,
                    description=meta.get("description"),
                ),
                official_resource_label=ref[0] if ref else None,
                official_resource_url=ref[1] if ref else None,
            )
        )

    for sk in optional_gaps:
        meta = skill_metadata.get(sk.casefold()) or {}
        st_type = str(meta.get("skill_type") or "knowledge")
        hrs = _estimate_hours("optional", st_type, experience_level)
        ref = lookup_official_learning_resource(sk)
        items.append(
            RoadmapItemSpec(
                skill_code=meta.get("skill_code"),
                skill_name=sk,
                skill_type=st_type,
                priority_tier="optional",
                phase_order=2,
                estimated_hours=hrs,
                guidance_text=_build_skill_guidance(
                    skill_name=sk,
                    priority_tier="optional",
                    skill_type=st_type,
                    description=meta.get("description"),
                ),
                official_resource_label=ref[0] if ref else None,
                official_resource_url=ref[1] if ref else None,
            )
        )

    total_hours = sum(i.estimated_hours for i in items)
    safe_weekly = max(1, min(int(weekly_study_hours), 60))
    est_weeks = math.ceil(total_hours / safe_weekly) if total_hours > 0 else 0

    return RoadmapPlanSummary(
        occupation_id=target_gap.occupation_id,
        occupation_title=target_gap.title,
        category_name=target_gap.category_name,
        items=tuple(items),
        essential_count=len(essential_gaps),
        optional_count=len(optional_gaps),
        total_hours=total_hours,
        estimated_weeks=est_weeks,
    )
