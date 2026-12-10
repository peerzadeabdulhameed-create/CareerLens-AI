"""Transparent TF-IDF + essential/optional skill coverage occupation matching engine."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import BaseModel, ConfigDict
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from careerlens.db.connection import get_connection
from careerlens.nlp.skill_extractor import ResumeExtractionResult

MODEL_VERSION = "tfidf-skill-hybrid-v1.0"
WEIGHT_ESSENTIAL = 0.55
WEIGHT_OPTIONAL = 0.20
WEIGHT_TFIDF = 0.25

SCORE_DISCLAIMER = (
    "Alignment scores reflect skill and textual overlap with standardized IT occupation "
    "profiles, not hiring probability or placement guarantees."
)


class SkillRef(BaseModel):
    """Reference skill attached to an occupation requirement."""

    model_config = ConfigDict(frozen=True)

    skill_code: str
    preferred_label: str
    skill_type: str
    weight: float = 1.0


class OccupationProfile(BaseModel):
    """Active IT occupation reference profile with separated essential/optional skills."""

    model_config = ConfigDict(frozen=True)

    occupation_id: int
    occupation_code: str
    isco_group: str
    nco_2015_code: str | None = None
    title: str
    category_name: str
    career_domain: str = ""
    role_origin: str = "official_occupation"
    profile_metadata: dict[str, Any] = {}
    alt_labels: tuple[str, ...] = ()
    description: str
    source_attribution: str
    essential_skills: tuple[SkillRef, ...] = ()
    optional_skills: tuple[SkillRef, ...] = ()


class OccupationRecommendation(BaseModel):
    """Explainable occupation recommendation and skill-gap breakdown."""

    model_config = ConfigDict(frozen=True)

    occupation_id: int
    occupation_code: str
    title: str
    category_name: str
    career_domain: str = ""
    role_origin: str = "official_occupation"
    profile_metadata: dict[str, Any] = {}
    isco_group: str
    nco_2015_code: str | None = None
    source_attribution: str
    tfidf_similarity: float
    essential_coverage: float
    optional_coverage: float
    overall_match_score: float
    matched_skills: tuple[str, ...]
    matched_essential_count: int
    total_essential_count: int
    matched_optional_count: int
    total_optional_count: int
    missing_essential_skills: tuple[str, ...]
    missing_optional_skills: tuple[str, ...]
    explanation: dict[str, Any]
    model_version: str = MODEL_VERSION


def load_active_occupation_profiles(db_path: Path) -> tuple[OccupationProfile, ...]:
    """Load all active IT occupations and their essential/optional skills from SQLite."""
    conn = get_connection(db_path, read_only=True)
    try:
        occ_cols = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(occupations);").fetchall()
        }
        domain_expr = (
            "o.career_domain" if "career_domain" in occ_cols else "'' AS career_domain"
        )
        origin_expr = (
            "o.role_origin"
            if "role_origin" in occ_cols
            else "'official_occupation' AS role_origin"
        )
        meta_expr = (
            "o.profile_metadata_json"
            if "profile_metadata_json" in occ_cols
            else "'{}' AS profile_metadata_json"
        )
        occ_rows = conn.execute(
            f"""
            SELECT
                o.id, o.occupation_code, o.isco_group, o.nco_2015_code, o.title,
                o.alt_labels_json, o.description, o.source_attribution,
                {domain_expr}, {origin_expr}, {meta_expr},
                c.name AS category_name
            FROM occupations o
            INNER JOIN dataset_versions dv ON dv.id = o.dataset_version_id
            INNER JOIN it_categories c ON c.id = o.category_id
            WHERE dv.validation_status = 'active' AND o.is_active = 1
            ORDER BY o.id ASC;
            """  # noqa: S608 - static PRAGMA-guarded column expressions
        ).fetchall()

        if not occ_rows:
            return ()

        skill_rows = conn.execute(
            """
            SELECT
                osm.occupation_id,
                osm.relation_type,
                osm.weight,
                s.skill_code,
                s.preferred_label,
                s.skill_type
            FROM occupation_skill_map osm
            INNER JOIN occupations o ON o.id = osm.occupation_id
            INNER JOIN dataset_versions dv ON dv.id = o.dataset_version_id
            INNER JOIN skills s ON s.id = osm.skill_id
            WHERE dv.validation_status = 'active' AND o.is_active = 1
            ORDER BY osm.occupation_id ASC, osm.relation_type ASC, s.preferred_label ASC;
            """
        ).fetchall()
    finally:
        conn.close()

    ess_by_occ: dict[int, list[SkillRef]] = {}
    opt_by_occ: dict[int, list[SkillRef]] = {}
    for row in skill_rows:
        oid = int(row["occupation_id"])
        ref = SkillRef(
            skill_code=str(row["skill_code"]),
            preferred_label=str(row["preferred_label"]),
            skill_type=str(row["skill_type"]),
            weight=float(row["weight"]),
        )
        if row["relation_type"] == "essential":
            ess_by_occ.setdefault(oid, []).append(ref)
        else:
            opt_by_occ.setdefault(oid, []).append(ref)

    profiles: list[OccupationProfile] = []
    for row in occ_rows:
        oid = int(row["id"])
        alts = tuple(json.loads(row["alt_labels_json"] or "[]"))
        try:
            meta = json.loads(row["profile_metadata_json"] or "{}")
            if not isinstance(meta, dict):
                meta = {}
        except Exception:
            meta = {}
        profiles.append(
            OccupationProfile(
                occupation_id=oid,
                occupation_code=str(row["occupation_code"]),
                isco_group=str(row["isco_group"]),
                nco_2015_code=row["nco_2015_code"],
                title=str(row["title"]),
                category_name=str(row["category_name"]),
                career_domain=str(row["career_domain"] or row["category_name"]),
                role_origin=str(row["role_origin"] or "official_occupation"),
                profile_metadata=meta,
                alt_labels=alts,
                description=str(row["description"]),
                source_attribution=str(row["source_attribution"]),
                essential_skills=tuple(ess_by_occ.get(oid, [])),
                optional_skills=tuple(opt_by_occ.get(oid, [])),
            )
        )
    return tuple(profiles)


def _occupation_corpus_text(profile: OccupationProfile) -> str:
    ess_text = " ".join(s.preferred_label for s in profile.essential_skills)
    opt_text = " ".join(s.preferred_label for s in profile.optional_skills)
    alt_text = " ".join(profile.alt_labels)
    return (
        f"{profile.title} {profile.title} {profile.category_name} "
        f"{alt_text} {profile.description} {ess_text} {ess_text} {opt_text}"
    )


def _build_candidate_query_text(resume_text: str, extraction: ResumeExtractionResult) -> str:
    canonical_tokens = " ".join(s.canonical_label for s in extraction.skills)
    surface_tokens = " ".join(
        term for s in extraction.skills for term in (s.display_name, *s.matched_terms)
    )
    return f"{canonical_tokens} {canonical_tokens} {surface_tokens} {surface_tokens} {resume_text}"


_HIERARCHY_PARENTS: dict[str, tuple[str, ...]] = {
    "computer programming": (
        "python",
        "python (computer programming)",
        "java",
        "java (computer programming)",
        "javascript",
        "typescript",
        "c++",
        "c#",
        "c",
        "go",
        "go (computer programming)",
        "ruby",
        "ruby (computer programming)",
        "rust",
        "rust (computer programming)",
        "kotlin",
        "kotlin (computer programming)",
        "swift",
        "swift (computer programming)",
        "php",
        "r",
        "dart",
        "scala",
        "bash",
        "object-oriented programming",
        "web programming",
    ),
    "web programming": (
        "html",
        "css",
        "tailwind css",
        "javascript",
        "typescript",
        "react",
        "angular",
        "vue.js",
        "next.js",
        "gsap",
        "three.js",
        "webgl",
        "react three fiber",
        "node.js",
        "express.js",
        "nestjs",
        "fastapi",
        "django",
        "flask",
        "spring boot",
        "asp.net core",
        "rest apis",
        "graphql",
        "websockets",
    ),
    "database management systems": (
        "sql",
        "postgresql",
        "mysql",
        "sqlite",
        "nosql",
        "mongodb",
        "redis",
        "elasticsearch",
        "database design",
        "oracle",
        "dbms",
        "rdbms",
    ),
    "use databases": (
        "sql",
        "postgresql",
        "mysql",
        "sqlite",
        "nosql",
        "mongodb",
        "redis",
        "elasticsearch",
        "database design",
        "database management systems",
    ),
    "cloud technologies": (
        "aws",
        "azure",
        "google cloud",
        "docker",
        "kubernetes",
        "terraform",
        "ci/cd",
        "jenkins",
        "github actions",
        "monitoring",
        "linux",
    ),
    "cyber security": (
        "network security",
        "secure coding",
        "owasp",
        "vulnerability assessment",
        "cryptography",
        "identity management",
        "siem",
        "incident response",
        "penetration testing",
        "ethical hacking",
    ),
    "machine learning": (
        "scikit-learn",
        "tensorflow",
        "pytorch",
        "hugging face transformers",
        "opencv",
        "llms",
        "rag",
        "embeddings",
        "vector databases",
        "ai agents",
        "model evaluation",
    ),
    "natural language processing": (
        "llms",
        "rag",
        "embeddings",
        "vector databases",
        "ai agents",
        "hugging face transformers",
        "nlp",
    ),
    "data science": (
        "pandas",
        "numpy",
        "scikit-learn",
        "apache spark",
        "kafka",
        "airflow",
        "etl",
        "data warehouses",
        "distributed processing",
        "power bi",
        "tableau",
    ),
    "execute software tests": (
        "pytest",
        "junit",
        "selenium",
        "playwright",
        "postman",
        "api testing",
        "unit testing",
        "integration testing",
        "performance testing",
    ),
}


def _skill_matches_with_hierarchy(
    ref: SkillRef,
    extracted_codes: set[str],
    extracted_labels: set[str],
) -> bool:
    """Return True on exact/canonical match or verified parent-child skill implication."""
    pref_low = ref.preferred_label.casefold()
    if ref.skill_code in extracted_codes or pref_low in extracted_labels:
        return True
    children = _HIERARCHY_PARENTS.get(pref_low)
    if children and any(child in extracted_labels for child in children):
        return True
    return False


class CareerMatcher:
    """TF-IDF cosine + weighted essential/optional skill matcher with explainability."""

    def __init__(self, profiles: tuple[OccupationProfile, ...]) -> None:
        if not profiles:
            raise ValueError("CareerMatcher requires at least one active occupation profile.")
        self._profiles = profiles
        self._by_id: dict[int, int] = {p.occupation_id: idx for idx, p in enumerate(profiles)}
        self._vectorizer = TfidfVectorizer(
            ngram_range=(1, 2),
            stop_words="english",
            sublinear_tf=True,
            min_df=1,
        )
        corpus = [_occupation_corpus_text(p) for p in profiles]
        self._occ_matrix = self._vectorizer.fit_transform(corpus)

    @classmethod
    def from_database(cls, db_path: Path) -> CareerMatcher:
        """Instantiate matcher directly from active database taxonomy."""
        profiles = load_active_occupation_profiles(db_path)
        return cls(profiles)

    @property
    def profiles(self) -> tuple[OccupationProfile, ...]:
        """Return indexed occupation profiles."""
        return self._profiles

    def compute_pairwise_cosine_similarity(self, text_a: str, text_b: str) -> float:
        """Compute bounded [0, 1] TF-IDF cosine similarity between two text strings."""
        if not text_a.strip() or not text_b.strip():
            return 0.0
        vecs = self._vectorizer.transform([text_a, text_b])
        sim = float(cosine_similarity(vecs[0:1], vecs[1:2]).ravel()[0])
        return round(max(0.0, min(1.0, sim)), 6)

    def validate_tfidf_and_cosine_invariants(self) -> dict[str, Any]:
        """Verify L2 unit norms, IDF positivity, self-similarity=1, and cosine bounds."""
        dense_norms = np.asarray(
            np.sqrt(self._occ_matrix.multiply(self._occ_matrix).sum(axis=1))
        ).ravel()
        non_empty = dense_norms[dense_norms > 0]
        max_norm_dev = float(np.max(np.abs(non_empty - 1.0))) if len(non_empty) else 0.0
        idf_min = float(np.min(self._vectorizer.idf_))

        sim_matrix = cosine_similarity(self._occ_matrix, self._occ_matrix)
        diag = np.diag(sim_matrix)
        non_zero_diag = diag[dense_norms > 0]
        min_self_sim = float(np.min(non_zero_diag)) if len(non_zero_diag) else 0.0
        min_val = float(np.min(sim_matrix))
        max_val = float(np.max(sim_matrix))
        sym_diff = float(np.max(np.abs(sim_matrix - sim_matrix.T)))

        empty_sim = self.compute_pairwise_cosine_similarity("", "python software developer")
        passed = (
            max_norm_dev <= 1e-5
            and idf_min >= 1.0
            and min_self_sim >= 0.999
            and min_val >= -1e-6
            and max_val <= 1.0 + 1e-6
            and sym_diff <= 1e-6
            and empty_sim == 0.0
        )
        return {
            "passed": passed,
            "profile_count": len(self._profiles),
            "vocab_size": len(self._vectorizer.vocabulary_),
            "max_l2_norm_deviation": round(max_norm_dev, 8),
            "min_idf": round(idf_min, 6),
            "min_self_similarity": round(min_self_sim, 6),
            "cosine_min": round(min_val, 6),
            "cosine_max": round(max_val, 6),
            "symmetry_max_error": round(sym_diff, 8),
            "empty_text_similarity": empty_sim,
        }

    def _score_profile(
        self,
        profile: OccupationProfile,
        *,
        tfidf_sim: float,
        extracted_codes: set[str],
        extracted_labels: set[str],
        preferred_category: str | None = None,
    ) -> OccupationRecommendation:
        def _is_matched(ref: SkillRef) -> bool:
            return _skill_matches_with_hierarchy(ref, extracted_codes, extracted_labels)

        matched_ess = [s.preferred_label for s in profile.essential_skills if _is_matched(s)]
        missing_ess_refs = sorted(
            (s for s in profile.essential_skills if not _is_matched(s)),
            key=lambda s: (-s.weight, s.preferred_label.casefold()),
        )
        missing_ess = [s.preferred_label for s in missing_ess_refs]
        matched_opt = [s.preferred_label for s in profile.optional_skills if _is_matched(s)]
        missing_opt_refs = sorted(
            (s for s in profile.optional_skills if not _is_matched(s)),
            key=lambda s: (-s.weight, s.preferred_label.casefold()),
        )
        missing_opt = [s.preferred_label for s in missing_opt_refs]

        total_ess = len(profile.essential_skills)
        total_opt = len(profile.optional_skills)
        ess_cov = (len(matched_ess) / total_ess) if total_ess > 0 else 0.0
        opt_cov = (len(matched_opt) / total_opt) if total_opt > 0 else 0.0
        clipped_tfidf = max(0.0, min(1.0, float(tfidf_sim)))

        raw_score = 100.0 * (
            WEIGHT_ESSENTIAL * ess_cov
            + WEIGHT_OPTIONAL * opt_cov
            + WEIGHT_TFIDF * clipped_tfidf
        )
        overall_score = round(min(100.0, max(0.0, raw_score)), 2)

        matched_all = tuple(dict.fromkeys([*matched_ess, *matched_opt]))
        top_gaps = ", ".join(missing_ess[:4]) if missing_ess else "None identified"
        matched_preview = ", ".join(matched_all[:5]) if matched_all else "No direct skill overlap"

        summary_text = (
            f"Matches {len(matched_ess)}/{total_ess} essential skills and "
            f"{len(matched_opt)}/{total_opt} optional skills for {profile.title} "
            f"({profile.category_name}), with {clipped_tfidf * 100:.1f}% TF-IDF similarity. "
            f"Key matched skills: {matched_preview}. Priority essential gaps: {top_gaps}."
        )

        explanation = {
            "summary_text": summary_text,
            "score_breakdown": {
                "essential_component": round(100.0 * WEIGHT_ESSENTIAL * ess_cov, 2),
                "optional_component": round(100.0 * WEIGHT_OPTIONAL * opt_cov, 2),
                "tfidf_component": round(100.0 * WEIGHT_TFIDF * clipped_tfidf, 2),
                "weights": {
                    "essential": WEIGHT_ESSENTIAL,
                    "optional": WEIGHT_OPTIONAL,
                    "tfidf": WEIGHT_TFIDF,
                },
            },
            "matched_essential": matched_ess,
            "matched_optional": matched_opt,
            "matches_preferred_category": bool(
                preferred_category and profile.category_name == preferred_category
            ),
            "disclaimer": SCORE_DISCLAIMER,
        }

        return OccupationRecommendation(
            occupation_id=profile.occupation_id,
            occupation_code=profile.occupation_code,
            title=profile.title,
            category_name=profile.category_name,
            career_domain=profile.career_domain or profile.category_name,
            role_origin=profile.role_origin,
            profile_metadata=profile.profile_metadata,
            isco_group=profile.isco_group,
            nco_2015_code=profile.nco_2015_code,
            source_attribution=profile.source_attribution,
            tfidf_similarity=round(clipped_tfidf, 4),
            essential_coverage=round(ess_cov, 4),
            optional_coverage=round(opt_cov, 4),
            overall_match_score=overall_score,
            matched_skills=matched_all,
            matched_essential_count=len(matched_ess),
            total_essential_count=total_ess,
            matched_optional_count=len(matched_opt),
            total_optional_count=total_opt,
            missing_essential_skills=tuple(missing_ess),
            missing_optional_skills=tuple(missing_opt),
            explanation=explanation,
        )

    def recommend(
        self,
        *,
        resume_text: str,
        extraction: ResumeExtractionResult,
        top_k: int = 10,
        category_filter: str | None = None,
        preferred_category: str | None = None,
    ) -> tuple[OccupationRecommendation, ...]:
        """Rank active IT occupations against resume text and extracted skills."""
        if not resume_text or not resume_text.strip():
            return ()
        if not extraction.skills and len(resume_text.split()) < 5:
            return ()

        query_text = _build_candidate_query_text(resume_text, extraction)
        query_vec = self._vectorizer.transform([query_text])
        similarities = cosine_similarity(query_vec, self._occ_matrix).ravel()

        extracted_codes = {s.skill_code for s in extraction.skills}
        extracted_labels = {s.canonical_label.casefold() for s in extraction.skills}

        scored: list[OccupationRecommendation] = []
        active_cat = (
            category_filter.strip()
            if category_filter and category_filter.strip() != "All"
            else None
        )
        pref_cat = (
            preferred_category.strip()
            if preferred_category and preferred_category.strip() != "All"
            else None
        )
        for idx, profile in enumerate(self._profiles):
            if active_cat and profile.category_name != active_cat:
                continue
            scored.append(
                self._score_profile(
                    profile,
                    tfidf_sim=float(similarities[idx]),
                    extracted_codes=extracted_codes,
                    extracted_labels=extracted_labels,
                    preferred_category=pref_cat,
                )
            )

        scored.sort(
            key=lambda r: (
                -r.overall_match_score,
                -int(bool(r.explanation.get("matches_preferred_category"))),
                -r.essential_coverage,
                -r.tfidf_similarity,
                r.title.casefold(),
            )
        )
        safe_k = max(1, min(int(top_k), len(scored))) if scored else 0
        return tuple(scored[:safe_k])

    def analyze_skill_gap(
        self,
        *,
        occupation_id: int,
        resume_text: str,
        extraction: ResumeExtractionResult,
    ) -> OccupationRecommendation | None:
        """Compute exact skill gap and explainability for one specific target occupation."""
        idx = self._by_id.get(occupation_id)
        if idx is None:
            return None
        profile = self._profiles[idx]
        query_text = _build_candidate_query_text(resume_text, extraction)
        query_vec = self._vectorizer.transform([query_text])
        sim = float(cosine_similarity(query_vec, self._occ_matrix[idx]).ravel()[0])
        extracted_codes = {s.skill_code for s in extraction.skills}
        extracted_labels = {s.canonical_label.casefold() for s in extraction.skills}
        return self._score_profile(
            profile,
            tfidf_sim=sim,
            extracted_codes=extracted_codes,
            extracted_labels=extracted_labels,
        )
