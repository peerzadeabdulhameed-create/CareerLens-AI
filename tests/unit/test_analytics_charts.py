"""Unit tests for dark-navy Plotly chart builders and strict empty/salary gates."""

from __future__ import annotations

from careerlens.analytics.charts import (
    build_category_distribution_figure,
    build_score_decomposition_figure,
    build_skill_gap_comparison_figure,
    build_vacancy_city_distribution_figure,
    build_verified_salary_range_figure,
)
from careerlens.providers.base import NormalizedVacancy


def _vac(*, verified: bool, currency: str | None = "INR") -> NormalizedVacancy:
    return NormalizedVacancy(
        provider_name="adzuna",
        external_job_id="id-1" if verified else "id-2",
        dedup_hash="h1" if verified else "h2",
        title="Senior Python Backend Engineer in Bengaluru Financial Systems",
        company_name="TechIndia",
        location_raw="Bengaluru, Karnataka",
        city="Bengaluru",
        state="Karnataka",
        country="India",
        is_remote=False,
        category_tag="it-jobs",
        description_snippet="FastAPI PostgreSQL",
        salary_min=1200000.0,
        salary_max=1800000.0,
        salary_currency=currency,
        salary_period="annual" if currency == "INR" else None,
        salary_is_predicted=0 if verified else 1,
        salary_verified=verified,
        redirect_url="https://www.adzuna.in/land/ad/1",
        raw_payload_hash="p1",
    )


def test_chart_builders_return_none_on_empty_or_unverified_data() -> None:
    """Empty datasets and predicted/unverified salaries must return None (never fake plots)."""
    assert build_skill_gap_comparison_figure([]) is None
    assert build_score_decomposition_figure([]) is None
    assert build_category_distribution_figure([]) is None
    assert build_vacancy_city_distribution_figure([]) is None
    assert build_verified_salary_range_figure([]) is None
    assert build_verified_salary_range_figure([_vac(verified=False, currency=None)]) is None
    assert build_verified_salary_range_figure([_vac(verified=True, currency="USD")]) is None


def test_chart_builders_generate_themed_figures_for_real_records() -> None:
    """Valid recommendations, taxonomy counts, cities, and verified INR pay produce charts."""
    recs = [
        {
            "occupation_title": "Python Backend Developer with Distributed Systems Architecture",
            "essential_coverage": 0.75,
            "optional_coverage": 0.5,
            "tfidf_similarity": 0.4,
            "matched_skills": ["Python", "SQL"],
            "missing_essential_skills": ["Docker"],
            "missing_optional_skills": ["Redis"],
            "explanation": {
                "matched_essential": ["Python", "SQL"],
                "matched_optional": [],
                "score_breakdown": {
                    "essential_component": 41.25,
                    "optional_component": 10.0,
                    "tfidf_component": 10.0,
                },
            },
        }
    ]
    fig_gap = build_skill_gap_comparison_figure(recs)
    assert fig_gap is not None
    assert len(fig_gap.data) == 4
    assert fig_gap.layout.paper_bgcolor == "rgba(0,0,0,0)"

    fig_score = build_score_decomposition_figure(recs)
    assert fig_score is not None
    assert list(fig_score.layout.xaxis.range) == [0, 100]

    fig_cat = build_category_distribution_figure(
        [{"category_name": "Python Development"}, {"category_name": "DevOps"}]
    )
    assert fig_cat is not None

    fig_city = build_vacancy_city_distribution_figure([{"city": "Bengaluru", "vacancy_count": 4}])
    assert fig_city is not None

    fig_sal = build_verified_salary_range_figure(
        [_vac(verified=True, currency="INR"), _vac(verified=False, currency=None)]
    )
    assert fig_sal is not None
    assert len(fig_sal.data) == 2
    assert list(fig_sal.data[0].x) == [12.0]
    assert list(fig_sal.data[1].x) == [18.0]


def test_refined_career_analytics_charts_deduplication_and_exact_math() -> None:
    """Verify Top-5 potential bars, unique skill donut/radar math, 55/20/25 weights, and real milestones."""
    from careerlens.analytics.career_analytics_charts import (
        BRAND_LAVENDER,
        BRAND_PURPLE,
        build_algorithm_contribution_figure,
        build_career_potential_figure,
        build_learning_progress_figure,
        build_skill_coverage_donut_figure,
        build_technical_skill_radar_figure,
        classify_technical_axis,
    )

    assert classify_technical_axis("MySQL") == "Databases"
    assert classify_technical_axis("PostgreSQL") == "Databases"
    assert classify_technical_axis("Pytest") == "Testing"
    assert classify_technical_axis("Docker") == "Cloud & DevOps"
    assert classify_technical_axis("FastAPI") == "APIs & Frameworks"
    assert classify_technical_axis("Python (computer programming)") == "Programming"

    recs = [
        {"occupation_title": "Cloud Engineer", "overall_match_score": 42.0, "matched_essential_count": 2, "total_essential_count": 6},
        {"occupation_title": "Backend Developer", "overall_match_score": 85.0, "matched_essential_count": 5, "total_essential_count": 6},
        {"occupation_title": "Full Stack Developer", "overall_match_score": 76.0, "matched_essential_count": 4, "total_essential_count": 6},
        {"occupation_title": "Java Developer", "overall_match_score": 68.0, "matched_essential_count": 4, "total_essential_count": 6},
        {"occupation_title": "Python Developer", "overall_match_score": 59.0, "matched_essential_count": 3, "total_essential_count": 6},
        {"occupation_title": "QA Engineer", "overall_match_score": 30.0, "matched_essential_count": 1, "total_essential_count": 6},
    ]
    fig_pot, pot_meta = build_career_potential_figure(recs, max_roles=5)
    assert fig_pot is not None
    assert pot_meta["count"] == 5
    assert pot_meta["top_title"] == "Backend Developer"
    assert pot_meta["top_score"] == 85.0
    assert "not job selection probability" in pot_meta["insight"]
    assert list(fig_pot.data[1].x) == [85.0, 76.0, 68.0, 59.0, 42.0]
    assert fig_pot.data[1].marker.color[0] == BRAND_PURPLE
    assert fig_pot.data[1].marker.color[1] == BRAND_LAVENDER

    # Duplicate skill code/label in requirements must count only once cleanly
    occ_detail = {
        "title": "Backend Developer",
        "essential_skills": [
            {"skill_code": "sk-py", "preferred_label": "Python"},
            {"skill_code": "sk-sql", "preferred_label": "PostgreSQL"},
            {"skill_code": "sk-api", "preferred_label": "FastAPI"},
        ],
        "optional_skills": [
            {"skill_code": "sk-py", "preferred_label": "Python"},
            {"skill_code": "sk-dk", "preferred_label": "Docker"},
            {"skill_code": "sk-tst", "preferred_label": "Pytest"},
        ],
    }
    fig_donut, donut_meta = build_skill_coverage_donut_figure(
        occ_detail,
        ["Python", "FastAPI", "PostgreSQL"],
    )
    assert fig_donut is not None
    assert donut_meta["total"] == 5
    assert donut_meta["matched_count"] == 3
    assert donut_meta["missing_count"] == 2
    assert donut_meta["matched_pct"] == 60.0

    fig_radar, radar_df = build_technical_skill_radar_figure(
        occ_detail,
        ["Python", "FastAPI", "PostgreSQL"],
    )
    assert fig_radar is not None
    cov_map = dict(zip(radar_df["Category"], radar_df["Coverage (%)"], strict=False))
    assert cov_map["Programming"] == 100.0
    assert cov_map["Databases"] == 100.0
    assert cov_map["APIs & Frameworks"] == 100.0
    assert cov_map["Cloud & DevOps"] == 0.0
    assert cov_map["Testing"] == 0.0

    # Empty requirement guard
    assert build_skill_coverage_donut_figure({"title": "Empty", "essential_skills": []}, ["Python"])[0] is None

    # Algorithm weights verification (55/20/25)
    fig_algo, stats = build_algorithm_contribution_figure(
        {
            "essential_coverage": 0.8,
            "optional_coverage": 0.5,
            "tfidf_similarity": 0.4,
            "overall_match_score": 64.0,
            "explanation": {
                "score_breakdown": {
                    "essential_component": 44.0,
                    "optional_component": 10.0,
                    "tfidf_component": 10.0,
                }
            },
        }
    )
    assert fig_algo is not None
    assert stats["ess_earned"] == 44.0
    assert stats["opt_earned"] == 10.0
    assert stats["tfidf_earned"] == 10.0
    assert stats["final_score"] == 64.0

    # Learning milestones: empty roadmap & 0 completions never fabricate fake curves
    assert build_learning_progress_figure([])[0] is None
    none_done = [
        {"occupation_id": 1, "occupation_title": "Backend", "skill_name": "Docker", "status": "in_progress", "created_at": "2026-12-01T10:00:00Z", "updated_at": "2026-12-02T10:00:00Z"}
    ]
    fig_nd, nd_meta = build_learning_progress_figure(none_done, target_occupation_id=1)
    assert fig_nd is None and nd_meta["state"] == "no_completions"

    real_done = [
        {"occupation_id": 1, "occupation_title": "Backend", "skill_name": "Python", "status": "completed", "created_at": "2026-12-01T10:00:00Z", "updated_at": "2026-12-02T10:00:00Z"},
        {"occupation_id": 1, "occupation_title": "Backend", "skill_name": "PostgreSQL", "status": "completed", "created_at": "2026-12-01T10:00:00Z", "updated_at": "2026-12-04T10:00:00Z"},
        {"occupation_id": 1, "occupation_title": "Backend", "skill_name": "Docker", "status": "in_progress", "created_at": "2026-12-01T10:00:00Z", "updated_at": "2026-12-04T10:00:00Z"},
        {"occupation_id": 1, "occupation_title": "Backend", "skill_name": "Pytest", "status": "not_started", "created_at": "2026-12-01T10:00:00Z", "updated_at": "2026-12-04T10:00:00Z"},
    ]
    fig_lp, lp_meta = build_learning_progress_figure(real_done, target_occupation_id=1)
    assert fig_lp is not None
    assert lp_meta["state"] == "active"
    assert lp_meta["completed_count"] == 2
    assert lp_meta["total_items"] == 4
    assert list(fig_lp.data[0].x) == ["2026-12-01", "2026-12-02", "2026-12-04"]
    assert list(fig_lp.data[0].y) == [0.0, 25.0, 50.0]
