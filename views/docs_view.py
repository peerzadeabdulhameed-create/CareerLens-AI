"""Module 13: Built-in Methodology, Licensing Attribution, API Limits & Troubleshooting."""

from __future__ import annotations

import streamlit as st

from careerlens.constants import IT_CATEGORIES
from careerlens.nlp.matcher import (
    MODEL_VERSION,
    SCORE_DISCLAIMER,
    WEIGHT_ESSENTIAL,
    WEIGHT_OPTIONAL,
    WEIGHT_TFIDF,
)
from careerlens.ui.components import render_hero
from careerlens.ui.runtime import get_db_target, get_runtime_settings, require_page_access


def render_docs_page() -> None:
    """Render Module 13 transparent methodology, sources, and troubleshooting docs."""
    settings = get_runtime_settings()
    user = require_page_access(
        get_db_target(settings),
        allowed_roles=("user", "admin"),
        resource="ui:docs",
    )
    if user is None:
        return

    render_hero(
        title="CareerLens AI Documentation & Methodology",
        subtitle=(
            "Understand how CareerLens extracts technical skills, scores India IT occupation "
            "alignment transparently, separates reference taxonomies from live vacancies, and "
            "protects candidate privacy."
        ),
        badge_text="Module 13 · Platform Guide & Sources",
    )

    tab_method, tab_data, tab_api, tab_faq = st.tabs(
        [
            "Matching Methodology",
            "Data Sources & Categories",
            "Job API Policy & Limits",
            "Troubleshooting",
        ]
    )

    with tab_method:
        st.subheader(f"Explainable Scoring Formula (`{MODEL_VERSION}`)")
        st.latex(
            r"\text{Alignment Score} = 100 \times \left("
            rf"{WEIGHT_ESSENTIAL:.2f} \cdot S_{{\text{{essential}}}} + "
            rf"{WEIGHT_OPTIONAL:.2f} \cdot S_{{\text{{optional}}}} + "
            rf"{WEIGHT_TFIDF:.2f} \cdot S_{{\text{{tfidf}}}}"
            r"\right)"
        )
        ess_pct = f"{WEIGHT_ESSENTIAL * 100:.0f}%"
        opt_pct = f"{WEIGHT_OPTIONAL * 100:.0f}%"
        tfidf_pct = f"{WEIGHT_TFIDF * 100:.0f}%"
        st.markdown(
            f"- **Essential Skill Coverage ($S_{{\\text{{essential}}}}$):** Fraction of the "
            f"target role's mandatory core skills matched (`{ess_pct}` weight).\n"
            f"- **Optional Skill Coverage ($S_{{\\text{{optional}}}}$):** Fraction of "
            f"supplementary/growth skills matched (`{opt_pct}` weight).\n"
            f"- **TF-IDF Text Overlap ($S_{{\\text{{tfidf}}}}$):** Unigram/bigram cosine "
            f"similarity between resume text and occupation profiles (`{tfidf_pct}` weight).\n"
            "- **Career Readiness Score (`0–100`):** Combines Required Skill Coverage (`50%`), "
            "Optional Skills (`15%`), Project Evidence (`15%`), Experience / Student Parity "
            "(`10%`), and Resume Completeness (`10%`) — never presented as a hiring guarantee.\n"
            f"- **Important Scope Note:** {SCORE_DISCLAIMER}"
        )

    with tab_data:
        st.subheader("Authoritative Data Sources & Attribution")
        st.markdown(
            "1. **ESCO v1.2.1 (European Skills, Competences, Qualifications & Occupations):**\n"
            "   Filtered strictly to ICT ISCO-08 groups (`133x`, `25xx`, `35xx`, plus `2166` "
            "UI/UX digital design roles). Licensed under **CC BY 4.0**.\n"
            "2. **NCO-2015 Crosswalk (India):** Aligns ISCO-08 groups with India's National "
            "Classification of Occupations.\n"
            "3. **Strict Entity Separation:** Standardized occupation graphs reside in "
            "`occupations` / `skills` (`Reference Taxonomy`) and are never mixed with live "
            "`job_vacancies`."
        )
        st.subheader("The 18 Permitted India IT Categories")
        for idx, cat in enumerate(IT_CATEGORIES, start=1):
            st.markdown(f"{idx}. **{cat.name}** — {cat.description}")

    with tab_api:
        st.subheader("External Vacancy Provider Policy & Verified Salary Gate")
        st.markdown(
            "- **JobsForce India (`jobsforceindia.com/api/public/v1`):** Zero-key public IT "
            "listings (`category=IT`), preserving confidential agency disclosures & INR pay.\n"
            "- **Adzuna India (`api.adzuna.com/v1/api/jobs/in`):** Primary Indian hub feed "
            "(`category=it-jobs`). Requires `ADZUNA_APP_ID` + `ADZUNA_APP_KEY` in `.env` or "
            "`.streamlit/secrets.toml`. Local guard caps calls at `240/day`.\n"
            "- **Jooble India (`in.jooble.org/api`):** Secondary REST adapter requiring "
            "`JOOBLE_API_KEY`. Local guard caps calls at `95/day`.\n"
            "- **Remotive Remote IT (`remotive.com/api/remote-jobs`):** Zero-key remote feed "
            "filtered to IT categories & India/APAC/Worldwide roles, cached `>= 6 hours` "
            "(`max 4 calls/day`).\n"
            "- **Verified Salary Policy:** Predicted salaries (`salary_is_predicted == 1`) "
            "and unparsed currency strings are suppressed (`Salary not verified / omitted`) "
            "and excluded from salary charts."
        )

    with tab_faq:
        st.subheader("Troubleshooting Guide")
        st.markdown(
            "- **Scanned / Image-Only PDF Shows 0 Skills:** CareerLens avoids fake OCR "
            "guesswork when selectable PDF text is absent (`empty_or_scanned`). Export your "
            "resume as a selectable-text PDF or UTF-8 `.txt` file and re-upload.\n"
            "- **Job Search Shows `Unconfigured Fallback`:** Add real credentials in "
            "`careerlens_app/.env` or `.streamlit/secrets.toml` and restart, or select "
            "`remotive` mode for zero-key India-eligible remote IT search.\n"
            "- **Account Temporarily Locked:** Five consecutive failed logins trigger a "
            "15-minute lockout to resist credential stuffing."
        )
