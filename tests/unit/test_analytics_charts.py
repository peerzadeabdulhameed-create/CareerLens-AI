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
