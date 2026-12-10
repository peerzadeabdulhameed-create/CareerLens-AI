"""Unit tests for modular UI HTML components, XSS escaping, and strict salary rendering."""

from __future__ import annotations

from pathlib import Path

from careerlens.providers.base import NormalizedVacancy
from careerlens.ui.components import (
    KpiCardSpec,
    build_careerlens_logo_svg,
    build_hero_html,
    build_inline_loader_html,
    build_kpi_grid_html,
    build_recommendation_card_html,
    build_reference_dataset_badge_html,
    build_vacancy_card_html,
    format_verified_salary,
)


def _sample_vacancy(*, salary_verified: bool, url: str) -> NormalizedVacancy:
    return NormalizedVacancy(
        provider_name="adzuna",
        external_job_id="ad-99",
        dedup_hash="abc123",
        title="Backend <script>Python</script> Engineer",
        company_name="Bengaluru Labs",
        location_raw="Bengaluru, Karnataka",
        city="Bengaluru",
        state="Karnataka",
        country="India",
        is_remote=False,
        category_tag="it-jobs",
        description_snippet="FastAPI & PostgreSQL microservices.",
        salary_min=1000000.0 if salary_verified else 900000.0,
        salary_max=1500000.0 if salary_verified else 1200000.0,
        salary_currency="INR" if salary_verified else None,
        salary_period="annual" if salary_verified else None,
        salary_is_predicted=0 if salary_verified else 1,
        salary_verified=salary_verified,
        contract_type="full_time",
        posted_at="2026-11-30T10:00:00Z",
        redirect_url=url,
        raw_payload_hash="deadbeef",
    )


def test_html_builders_escape_xss_and_render_kpi_cards() -> None:
    """Hero, KPI cards, and recommendation cards strictly escape untrusted markup."""
    hero = build_hero_html(
        title='Hello <img src=x onerror="alert(1)">',
        subtitle="Safe & clean description",
        badge_text="<script>x</script>",
    )
    assert "<script>" not in hero
    assert "&lt;script&gt;x&lt;/script&gt;" in hero
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in hero

    grid = build_kpi_grid_html(
        [
            KpiCardSpec(label="Matches", value="3", note="<b>Top roles</b>", tone="cyan"),
            KpiCardSpec(label="Other", value="1", tone="unknown_tone"),
        ]
    )
    assert "tone-cyan" in grid
    assert "tone-unknown_tone" not in grid
    assert "&lt;b&gt;Top roles&lt;/b&gt;" in grid

    rec_html = build_recommendation_card_html(
        {
            "occupation_title": "Python <Developer>",
            "category_name": "Python Development",
            "overall_match_score": 42.5,
            "essential_coverage": 0.5,
            "optional_coverage": 0.25,
            "tfidf_similarity": 0.3,
            "matched_skills": ["Python", "SQL"],
            "missing_essential_skills": ["Docker", "Git", "Linux", "Redis", "Kubernetes"],
        },
        rank=1,
    )
    assert "#1" in rec_html
    assert "42.5% Alignment" in rec_html
    assert "Python &lt;Developer&gt;" in rec_html
    assert "(+1 more)" in rec_html
    assert "not a hiring probability" in rec_html


def test_vacancy_card_enforces_salary_gate_and_safe_links() -> None:
    """Verified INR salaries render cleanly while predicted salaries & bad URLs are suppressed."""
    verified_vac = _sample_vacancy(
        salary_verified=True,
        url="https://www.adzuna.in/land/ad/99",
    )
    predicted_vac = _sample_vacancy(
        salary_verified=False,
        url="javascript:alert(1)",
    )

    assert format_verified_salary(verified_vac) == "INR 1,000,000 - 1,500,000 (annual, verified)"
    assert format_verified_salary(predicted_vac) == "Salary not verified / omitted"

    verified_html = build_vacancy_card_html(verified_vac)
    assert "INR 1,000,000 - 1,500,000 (annual, verified)" in verified_html
    assert "Backend &lt;script&gt;Python&lt;/script&gt; Engineer" in verified_html
    assert 'href="https://www.adzuna.in/land/ad/99"' in verified_html

    predicted_html = build_vacancy_card_html(predicted_vac)
    assert "900,000" not in predicted_html
    assert "Salary not verified / omitted" in predicted_html
    assert "javascript:" not in predicted_html
    assert "External link unavailable" in predicted_html


def test_reference_badge_and_css_file_integrity() -> None:
    """Reference badge differentiates taxonomy from live jobs and styles.css is loadable."""
    empty_badge = build_reference_dataset_badge_html(None, {"occupations": 0})
    assert "No active taxonomy dataset" in empty_badge

    active_badge = build_reference_dataset_badge_html(
        {
            "dataset_name": "ESCO ICT + India IT Alignment",
            "version_tag": "v1.2.1",
            "license_name": "CC BY 4.0",
        },
        {"occupations": 88, "skills": 979, "categories": 18},
    )
    assert "Reference Taxonomy (Not Job Listings)" in active_badge
    assert "88 active India IT occupations" in active_badge

    css_path = Path(__file__).resolve().parents[2] / "assets" / "styles.css"
    assert css_path.is_file()
    css_text = css_path.read_text(encoding="utf-8")
    assert "#f8f7fc" in css_text.lower()
    assert "#7c3aed" in css_text.lower()
    assert "@media (max-width: 640px)" in css_text

    from careerlens.ui.components import (
        build_circular_progress_svg,
        build_skill_bar_list_html,
    )

    ring = build_circular_progress_svg(78.0, "Good Progress", "Python Developer")
    assert "78%" in ring and "Good Progress" in ring
    bars = build_skill_bar_list_html([("Python Development", 85.0)])
    assert "Python Development" in bars and "85%" in bars


def test_brand_assets_and_splash_loader_integrity() -> None:
    """Reference SVG/PNG brand assets and Uiverse Pink Deer loaders exist and escape cleanly."""
    root = Path(__file__).resolve().parents[2]
    for rel in (
        "assets/careerlens_logo_mark.svg",
        "assets/careerlens_logo_wordmark.svg",
        "assets/careerlens_favicon.svg",
        "assets/careerlens_favicon.png",
    ):
        asset_path = root / rel
        assert asset_path.is_file() and asset_path.stat().st_size > 250

    logo_svg = build_careerlens_logo_svg(48)
    assert 'viewBox="0 0 120 120"' in logo_svg
    assert "clMarkClip" in logo_svg

    loader_html = build_inline_loader_html('Searching <script>x</script> IT jobs...')
    assert "<script>" not in loader_html
    assert "&lt;script&gt;x&lt;/script&gt;" in loader_html
    assert "cl-inline-loader-bar" in loader_html

    auth_dir = root / "src" / "careerlens" / "ui" / "auth_component"
    auth_html = (auth_dir / "index.html").read_text(encoding="utf-8")
    auth_js = (auth_dir / "app.js").read_text(encoding="utf-8")
    auth_css = (auth_dir / "styles.css").read_text(encoding="utf-8")

    assert 'id="cl-boot-splash"' in auth_html
    assert 'id="wifi-loader"' in auth_html
    assert 'class="circle-outer"' in auth_html
    assert 'class="circle-middle"' in auth_html
    assert 'class="circle-inner"' in auth_html
    assert 'data-text="Searching"' in auth_html
    assert "pink-deer-76" in auth_html
    assert "btn-spinner" not in auth_html
    assert "clSplashProgressGlide" not in auth_css
    assert "circle-outer135" in auth_css
    assert "text-animation76" in auth_css
    assert "cl_boot_splash_done" not in auth_js
    assert "@media (prefers-reduced-motion: reduce)" in auth_css

    from careerlens.ui.components import build_post_login_brand_reveal_html

    reveal_html = build_post_login_brand_reveal_html()
    assert 'id="cl-post-login-brand-reveal"' in reveal_html
    assert "cl-pl-logo-svg" in reveal_html
    assert "CareerLens AI" in reveal_html
    assert 'fill="#FFFFFF"' in reveal_html
    assert "#000000" not in reveal_html
