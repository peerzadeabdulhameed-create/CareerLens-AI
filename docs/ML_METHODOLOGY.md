# CareerLens AI — ML & Recommendation Methodology

## 1. Pipeline Overview (Explainable Lexical + Set Coverage Hybrid)
CareerLens AI uses an auditable, deterministic pipeline (`src/careerlens/nlp/skill_extractor.py`, `src/careerlens/nlp/matcher.py`) — **no deep learning, neural embeddings, or opaque black-box classifiers** are claimed or used.

1. **Skill Extraction & Normalization:**
   - Parses text from selectable PDFs (`pypdf` + `pdfplumber`) or `.txt` resumes; flags image-only PDFs cleanly (`empty_or_scanned`).
   - Compiles canonical ESCO skills, `altLabels`, and curated India IT aliases (`sdlc`, `dbms`, `pyspark`, `generative ai`, `llm`, `rag`, `microservices`, `soc`, `siem`, etc.) using token-boundary regexes preventing short-token false positives (`C`, `R`, `Go`, `ML`).
   - Optionally blends self-assessed skills via `merge_self_assessed_skills()` while retaining provenance (`self_assessed` vs. resume extraction).

2. **TF-IDF + Cosine Similarity Validation (`CareerMatcher`):**
   - Fits `TfidfVectorizer` across the active IT occupations' combined `(title, alt_labels, description, skills)` corpus.
   - `compute_pairwise_cosine_similarity` + `validate_tfidf_and_cosine_invariants` verify:
     - L2 unit vector norms (`~1.0` for non-zero rows)
     - Diagonal self-similarity identity (`~1.0`)
     - Symmetry (`abs(S - S.T) <= 1e-6`)
     - Cosine bounds within `[-1e-6, 1.0 + 1e-6]`

3. **Composite Occupation Alignment Score (`0–100`):**
   $$\text{Score} = 100 \times \left(0.55 \cdot \text{EssentialCoverage} + 0.20 \cdot \text{OptionalCoverage} + 0.25 \cdot \text{CosineTFIDF}\right)$$
   - Ties break deterministically using `preferred_category` alignment (`matches_preferred_category`), then title order.
   - **Interpretation:** Measures overlap against ESCO occupational reference profiles; explicitly labeled **NOT a hiring probability**.

4. **Skill Gap & Phased Learning Roadmap (`nlp/roadmap.py`):**
   - Separates matched skills, missing `essential` skills (`Phase 1`), and missing `optional` skills (`Phase 2`).
   - Estimates study effort (`estimated_hours`, `estimated_weeks`) using experience stage and `weekly_study_hours`, attaching strictly separated official documentation links where verified.

## 2. Analytics Lab Calculations (`analytics/charts.py` & `analytics/advanced_charts.py`)
- **Alignment Waterfall & Decomposition:** Reconciles exact points `0.55 * 100 * ess_cov + 0.20 * 100 * opt_cov + 0.25 * 100 * tfidf_sim = overall_match_score`.
- **Category Coverage Radar (%):** Computes `100 * detected_in_category / required_and_optional_in_category` per technical domain; explicitly distinguishes keyword coverage from verified skill proficiency.
- **Career-Skill Matrix & Sankey:** Uses verified ESCO `occupation_skill_map` edges (`essential` vs `optional`) joined with detected user skills (`Weighted = 1` per matched edge).
- **Readiness Timeline & Learning Sunburst:** Derived strictly from saved `readiness_history`, `skill_assessments`, and `learning_roadmap_items` rows — zero synthetic trend curves.
- **Opportunity Matrix & Skill Demand Treemap:** Uses genuine `job_vacancies` only (`X = alignment`, `Y = % matching genuine listings`, `Size = listing count`), keeping ESCO reference data separate from live job counts.
