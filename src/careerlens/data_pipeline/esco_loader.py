"""ESCO v1.2.1 public API fetcher and India IT taxonomy mapper (immutable raw source)."""

from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from careerlens.data_pipeline.validators import (
    ValidatedDatasetBundle,
    validate_and_deduplicate_bundle,
)

ESCO_API_BASE = "https://ec.europa.eu/esco/api"
ESCO_VERSION = "v1.2.1"
ESCO_SOURCE_URL = "https://esco.ec.europa.eu/en/use-esco/download"
ESCO_LICENSE = "CC BY 4.0 (European Union / ESCO)"

# ICT root ISCO-08 nodes in ESCO
_ISCO_ROOT_URIS: tuple[str, ...] = (
    "http://data.europa.eu/esco/isco/C133",
    "http://data.europa.eu/esco/isco/C25",
    "http://data.europa.eu/esco/isco/C35",
    "http://data.europa.eu/esco/isco/C2166",
)

# Within ISCO 2166 (Graphic & Multimedia Designers), keep ONLY digital/web UI roles
_ALLOWED_2166_TITLES: frozenset[str] = frozenset(
    {
        "web designer",
        "digital media designer",
    }
)

# Exclude hardware/broadcast/aviation non-IT-software roles under 3521/3513
_EXCLUDED_ICT_TITLES: frozenset[str] = frozenset(
    {
        "audio-visual technician",
        "broadcast technician",
        "aviation data communications manager",
    }
)

# NCO-2015 is directly aligned with ISCO-08 at the 4-digit unit group level
ISCO_TO_NCO_2015: dict[str, str] = {
    "1330": "1330",
    "2166": "2166",
    "2511": "2511",
    "2512": "2512",
    "2513": "2513",
    "2514": "2514",
    "2519": "2519",
    "2521": "2521",
    "2522": "2522",
    "2523": "2523",
    "2529": "2529",
    "3511": "3511",
    "3512": "3512",
    "3513": "3513",
    "3514": "3514",
    "3522": "3522",
}

# Deterministic mapping from ESCO preferred labels to CareerLens's 18 India IT Categories
ESCO_TITLE_TO_CATEGORY: dict[str, str] = {
    # Software Development
    "software developer": "Software Development",
    "software analyst": "Software Development",
    "software architect": "Software Development",
    "ict application developer": "Software Development",
    "ict application configurator": "Software Development",
    "ict system developer": "Software Development",
    "embedded system designer": "Software Development",
    "iot developer": "Software Development",
    "computer scientist": "Software Development",
    "industrial mobile devices software developer": "Software Development",
    "numerical tool and process control programmer": "Software Development",
    "ict consultant": "Software Development",
    "enterprise architect": "Software Development",
    "ict system analyst": "Software Development",
    "ict system architect": "Software Development",
    "ict system integration consultant": "Software Development",
    "ict research consultant": "Software Development",
    "green ict consultant": "Software Development",
    "ict project manager": "Software Development",
    "ict product manager": "Software Development",
    "ict operations manager": "Software Development",
    "ict vendor relationship manager": "Software Development",
    "ict environmental manager": "Software Development",
    "ict documentation manager": "Software Development",
    "chief technology officer": "Software Development",
    "chief information officer": "Software Development",
    # Frontend & Web Development
    "user interface developer": "Frontend Development",
    "web developer": "Web Development",
    "webmaster": "Web Development",
    "web content manager": "Web Development",
    "search engine optimisation expert": "Web Development",
    "digital games developer": "Software Development",
    # UI/UX Design
    "user interface designer": "UI/UX Design",
    "user experience analyst": "UI/UX Design",
    "web designer": "UI/UX Design",
    "digital media designer": "UI/UX Design",
    # Data Analytics
    "data analyst": "Data Analytics",
    "ict business analyst": "Data Analytics",
    "ict business analysis manager": "Data Analytics",
    "data quality specialist": "Data Analytics",
    # Data Science
    "data scientist": "Data Science",
    "data engineer": "Data Science",
    "data warehouse designer": "Data Science",
    "chief data officer": "Data Science",
    # Artificial Intelligence
    "artificial intelligence engineer": "Artificial Intelligence",
    "computer vision engineer": "Artificial Intelligence",
    "knowledge engineer": "Artificial Intelligence",
    # Cloud Computing
    "cloud engineer": "Cloud Computing",
    "cloud architect": "Cloud Computing",
    "cloud software developer": "Cloud Computing",
    "cloud identity manager": "Cloud Computing",
    # DevOps
    "integration engineer": "DevOps",
    "ict system administrator": "DevOps",
    "ict change and configuration manager": "DevOps",
    "data centre operator": "DevOps",
    # Cybersecurity
    "chief ict security officer": "Cybersecurity",
    "ethical hacker": "Cybersecurity",
    "cybersecurity risk manager": "Cybersecurity",
    "digital forensics expert": "Cybersecurity",
    "ict security administrator": "Cybersecurity",
    "cyber incident responder": "Cybersecurity",
    "embedded systems security engineer": "Cybersecurity",
    "ict security technician": "Cybersecurity",
    "it auditor": "Cybersecurity",
    "ict auditor manager": "Cybersecurity",
    "ict resilience manager": "Cybersecurity",
    "ict disaster recovery analyst": "Cybersecurity",
    # Database Administration
    "database administrator": "Database Administration",
    "database developer": "Database Administration",
    "database designer": "Database Administration",
    "database integrator": "Database Administration",
    # Networking
    "ict network engineer": "Networking",
    "ict network architect": "Networking",
    "ict network technician": "Networking",
    "ict capacity planner": "Networking",
    "ict technician": "Networking",
    "ict help desk manager": "Networking",
    "ict help desk agent": "Networking",
    "telecommunications manager": "Networking",
    "telecommunications engineering technician": "Networking",
    # Software Testing and QA
    "software tester": "Software Testing and QA",
    "ict test analyst": "Software Testing and QA",
    "ict quality assurance manager": "Software Testing and QA",
}

# Supplementary ESCO skill search keywords to ensure key IT technologies in ESCO
# (e.g., Python, Java, React, Docker, Kubernetes, SQL, Git, etc.) have real ESCO URIs.
_EXTRA_SKILL_QUERIES: tuple[str, ...] = (
    "Python",
    "Java",
    "JavaScript",
    "TypeScript",
    "React",
    "Angular",
    "Django",
    "Spring",
    "Node.js",
    "SQL",
    "PostgreSQL",
    "NoSQL",
    "MongoDB",
    "Docker",
    "Kubernetes",
    "cloud computing",
    "Linux",
    "Git",
    "DevOps",
    "machine learning",
    "deep learning",
    "TensorFlow",
    "PyTorch",
    "HTML",
    "CSS",
    "software testing",
    "Selenium",
    "cybersecurity",
    "computer networking",
    "user experience",
)

# India IT Specialization Track profiles grounded in ESCO skill concepts + NCO-2015
# Ensures specialized Indian market tracks (Python, Java, Full Stack, Backend, ML)
# have distinct, transparent role representations alongside canonical ESCO titles.
_INDIA_SPECIALIZATION_TRACKS: tuple[dict[str, Any], ...] = (
    {
        "occupation_code": "india-it::python-developer",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": "Python Developer (India IT Track)",
        "alt_labels": ["Python Software Engineer", "Python Backend Developer", "Django Developer"],
        "description": (
            "Develops backend services, REST APIs, automation workflows, and data-driven "
            "applications using Python, web frameworks, SQL databases, Git, and automated tests."
        ),
        "category_name": "Python Development",
        "essential_skill_terms": [
            "Python (computer programming)",
            "computer programming",
            "SQL",
            "Django",
            "develop software prototype",
            "software design",
            "debug software",
            "use version control",
        ],
        "optional_skill_terms": [
            "Docker",
            "Linux",
            "cloud computing",
            "JavaScript",
            "NoSQL",
            "use software testing tools",
        ],
    },
    {
        "occupation_code": "india-it::java-developer",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": "Java Developer (India IT Track)",
        "alt_labels": ["Java Software Engineer", "Spring Boot Developer", "J2EE Developer"],
        "description": (
            "Builds enterprise JVM applications, microservices, and backend APIs in Java using "
            "Spring ecosystems, relational databases, software design patterns, and unit testing."
        ),
        "category_name": "Java Development",
        "essential_skill_terms": [
            "Java (computer programming)",
            "computer programming",
            "SQL",
            "object-oriented programming",
            "software design",
            "debug software",
            "use version control",
        ],
        "optional_skill_terms": [
            "Docker",
            "Kubernetes",
            "cloud computing",
            "NoSQL",
            "use software testing tools",
            "agile development",
        ],
    },
    {
        "occupation_code": "india-it::full-stack-developer",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": "Full Stack Developer (India IT Track)",
        "alt_labels": ["Full Stack Web Developer", "MERN Stack Developer", "Full Stack Engineer"],
        "description": (
            "Designs and delivers end-to-end web applications spanning frontend interfaces, "
            "backend APIs, database persistence, authentication, and cloud deployment."
        ),
        "category_name": "Full Stack Development",
        "essential_skill_terms": [
            "JavaScript",
            "HTML",
            "CSS",
            "SQL",
            "computer programming",
            "web programming",
            "use version control",
        ],
        "optional_skill_terms": [
            "TypeScript",
            "React",
            "Python (computer programming)",
            "Java (computer programming)",
            "Docker",
            "NoSQL",
            "cloud computing",
        ],
    },
    {
        "occupation_code": "india-it::backend-developer",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": "Backend Developer (India IT Track)",
        "alt_labels": ["Backend Engineer", "API Developer", "Server-Side Developer"],
        "description": (
            "Architects scalable server-side systems, APIs, database schemas, caching, and "
            "security controls powering web and mobile software products."
        ),
        "category_name": "Backend Development",
        "essential_skill_terms": [
            "computer programming",
            "SQL",
            "database management systems",
            "software architecture",
            "web programming",
            "use version control",
        ],
        "optional_skill_terms": [
            "Python (computer programming)",
            "Java (computer programming)",
            "Docker",
            "Kubernetes",
            "Linux",
            "NoSQL",
            "cloud computing",
        ],
    },
    {
        "occupation_code": "india-it::machine-learning-engineer",
        "isco_group": "2511",
        "nco_2015_code": "2511",
        "title": "Machine Learning Engineer (India IT Track)",
        "alt_labels": ["ML Engineer", "Applied Machine Learning Engineer", "MLOps Engineer"],
        "description": (
            "Trains, evaluates, and deploys predictive machine learning models, feature "
            "pipelines, and scalable inference services using Python and statistical methods."
        ),
        "category_name": "Machine Learning",
        "essential_skill_terms": [
            "machine learning",
            "Python (computer programming)",
            "data science",
            "algorithms",
            "data mining",
            "computer programming",
        ],
        "optional_skill_terms": [
            "deep learning",
            "artificial neural networks",
            "analyse big data",
            "SQL",
            "Docker",
            "cloud computing",
        ],
    },
)


def _extract_en_text(field_obj: Any) -> str:
    if isinstance(field_obj, str):
        return " ".join(field_obj.split())
    if isinstance(field_obj, dict):
        for lang in ("en", "en-us"):
            val = field_obj.get(lang)
            if isinstance(val, str) and val.strip():
                return " ".join(val.split())
            if isinstance(val, dict) and isinstance(val.get("literal"), str):
                return " ".join(val["literal"].split())
    return ""


def _extract_en_list(field_obj: Any) -> list[str]:
    if isinstance(field_obj, dict):
        vals = field_obj.get("en") or field_obj.get("en-us") or []
        if isinstance(vals, list):
            return [" ".join(str(x).split()) for x in vals if str(x).strip()]
    return []


def _map_skill_type(raw_type_uri: str | None) -> str:
    uri = str(raw_type_uri or "").lower()
    if "knowledge" in uri:
        return "knowledge"
    return "skill/competence"


def _is_retained_it_occupation(isco_code: str, title: str) -> bool:
    norm_title = " ".join(title.lower().split())
    if norm_title in _EXCLUDED_ICT_TITLES:
        return False
    if isco_code == "2166":
        return norm_title in _ALLOWED_2166_TITLES
    return isco_code.startswith(("133", "25", "35"))


def fetch_esco_ict_snapshot(
    output_raw_path: Path,
    *,
    overwrite: bool = False,
    timeout_seconds: float = 20.0,
) -> Path:
    """Fetch real ESCO v1.2.1 ICT occupations & skills and persist immutable raw JSON."""
    if output_raw_path.exists() and not overwrite:
        return output_raw_path

    output_raw_path.parent.mkdir(parents=True, exist_ok=True)
    limits = httpx.Limits(max_connections=16, max_keepalive_connections=12)

    with httpx.Client(timeout=timeout_seconds, limits=limits) as client:
        # 1. Walk ICT ISCO tree to collect occupation URIs
        queue = list(_ISCO_ROOT_URIS)
        seen_concepts: set[str] = set()
        occ_index: dict[str, dict[str, str]] = {}

        while queue:
            concept_uri = queue.pop(0)
            if concept_uri in seen_concepts:
                continue
            seen_concepts.add(concept_uri)
            resp = client.get(
                f"{ESCO_API_BASE}/resource/concept",
                params={"uri": concept_uri, "language": "en", "selectedVersion": ESCO_VERSION},
            )
            resp.raise_for_status()
            payload = resp.json()
            links = payload.get("_links", {})
            for child in links.get("narrowerConcept", []):
                queue.append(child["uri"])
            isco_code = concept_uri.rsplit("/", 1)[-1].lstrip("C")
            for occ_ref in links.get("narrowerOccupation", []):
                occ_uri = occ_ref["uri"]
                occ_title = occ_ref.get("title", "")
                if _is_retained_it_occupation(isco_code, occ_title):
                    occ_index[occ_uri] = {
                        "uri": occ_uri,
                        "isco_group": isco_code,
                        "title": occ_title,
                    }

        # 2. Fetch detailed ESCO occupation records concurrently
        def _fetch_occ(entry: dict[str, str]) -> dict[str, Any]:
            r = client.get(
                f"{ESCO_API_BASE}/resource/occupation",
                params={"uri": entry["uri"], "language": "en", "selectedVersion": ESCO_VERSION},
            )
            r.raise_for_status()
            data = r.json()
            links = data.get("_links", {})
            broader = links.get("broaderIscoGroup") or []
            isco_code = (
                str(broader[0].get("code", entry["isco_group"]))
                if broader
                else entry["isco_group"]
            )

            essential = [
                {
                    "uri": s["uri"],
                    "title": s["title"],
                    "skill_type": _map_skill_type(s.get("skillType")),
                }
                for s in links.get("hasEssentialSkill", [])
                if s.get("uri") and s.get("title")
            ]
            optional = [
                {
                    "uri": s["uri"],
                    "title": s["title"],
                    "skill_type": _map_skill_type(s.get("skillType")),
                }
                for s in links.get("hasOptionalSkill", [])
                if s.get("uri") and s.get("title")
            ]

            resolved_title = (
                data.get("title")
                or _extract_en_text(data.get("preferredLabel"))
                or entry["title"]
            )
            return {
                "uri": data["uri"],
                "code": data.get("code", ""),
                "isco_group": isco_code,
                "title": resolved_title,
                "alt_labels": _extract_en_list(data.get("alternativeLabel")),
                "description": _extract_en_text(data.get("description")),
                "essential_skills": essential,
                "optional_skills": optional,
            }

        occupations: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=10) as pool:
            futures = [pool.submit(_fetch_occ, entry) for entry in occ_index.values()]
            for fut in as_completed(futures):
                occupations.append(fut.result())

        # 3. Query extra IT skill terms via ESCO search to capture canonical URIs
        skill_stubs: dict[str, dict[str, str]] = {}
        for occ in occupations:
            for s in (*occ["essential_skills"], *occ["optional_skills"]):
                skill_stubs[s["uri"]] = {
                    "uri": s["uri"],
                    "title": s["title"],
                    "skill_type": s["skill_type"],
                }

        for term in _EXTRA_SKILL_QUERIES:
            sr = client.get(
                f"{ESCO_API_BASE}/search",
                params={
                    "text": term,
                    "type": "skill",
                    "language": "en",
                    "selectedVersion": ESCO_VERSION,
                    "limit": 5,
                },
            )
            sr.raise_for_status()
            for res in sr.json().get("_embedded", {}).get("results", []):
                uri = res.get("uri")
                title = res.get("title")
                if uri and title and uri not in skill_stubs:
                    skill_stubs[uri] = {
                        "uri": uri,
                        "title": title,
                        "skill_type": _map_skill_type(res.get("skillType")),
                    }

        # 4. Fetch full skill metadata (alt_labels, reuseLevel, description) concurrently
        def _fetch_skill(stub: dict[str, str]) -> dict[str, Any]:
            r = client.get(
                f"{ESCO_API_BASE}/resource/skill",
                params={"uri": stub["uri"], "language": "en", "selectedVersion": ESCO_VERSION},
            )
            r.raise_for_status()
            sdata = r.json()
            reuse_raw = sdata.get("_links", {}).get("hasReuseLevel") or []
            reuse_level = reuse_raw[0].get("title") if reuse_raw else None
            return {
                "uri": sdata["uri"],
                "preferred_label": (
                    sdata.get("title")
                    or _extract_en_text(sdata.get("preferredLabel"))
                    or stub["title"]
                ),
                "alt_labels": _extract_en_list(sdata.get("alternativeLabel")),
                "skill_type": stub["skill_type"],
                "reuse_level": reuse_level,
                "description": _extract_en_text(sdata.get("description")) or None,
            }

        skills: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=12) as pool:
            futures = [pool.submit(_fetch_skill, stub) for stub in skill_stubs.values()]
            for fut in as_completed(futures):
                skills.append(fut.result())

    occupations.sort(key=lambda o: (o["isco_group"], o["title"].lower()))
    skills.sort(key=lambda s: s["preferred_label"].lower())

    snapshot = {
        "metadata": {
            "dataset_name": "ESCO ICT + India IT Alignment",
            "source_name": "European Commission ESCO Web Services API",
            "source_url": ESCO_SOURCE_URL,
            "api_base": ESCO_API_BASE,
            "license_name": ESCO_LICENSE,
            "version_tag": ESCO_VERSION,
            "published_at": "2025-12-01",
            "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
        },
        "occupations": occupations,
        "skills": skills,
    }
    encoded = json.dumps(snapshot, indent=2, ensure_ascii=False).encode("utf-8")
    output_raw_path.write_bytes(encoded)
    return output_raw_path


def _fallback_category_for_isco(isco_group: str) -> str:
    mapping = {
        "1330": "Software Development",
        "2166": "UI/UX Design",
        "2511": "Data Analytics",
        "2512": "Software Development",
        "2513": "Web Development",
        "2514": "Software Development",
        "2519": "Software Testing and QA",
        "2521": "Database Administration",
        "2522": "DevOps",
        "2523": "Networking",
        "2529": "Cybersecurity",
        "3511": "DevOps",
        "3512": "Networking",
        "3513": "Networking",
        "3514": "Web Development",
        "3522": "Networking",
    }
    return mapping.get(isco_group, "Software Development")


def load_and_validate_esco_snapshot(
    raw_snapshot_path: Path,
    *,
    processed_out_path: Path | None = None,
    strict_mode: bool = False,
) -> ValidatedDatasetBundle:
    """Transform an immutable raw ESCO snapshot into a validated India IT dataset bundle."""
    payload = json.loads(raw_snapshot_path.read_text(encoding="utf-8"))
    meta = payload["metadata"]
    raw_occs = payload.get("occupations", [])
    raw_skills_input = payload.get("skills", [])

    skill_label_to_uri: dict[str, str] = {
        " ".join(str(s["preferred_label"]).lower().split()): s["uri"]
        for s in raw_skills_input
        if s.get("uri") and s.get("preferred_label")
    }

    formatted_skills: list[dict[str, Any]] = [
        {
            "skill_code": s["uri"],
            "preferred_label": s["preferred_label"],
            "alt_labels": s.get("alt_labels", []),
            "skill_type": s.get("skill_type", "skill/competence"),
            "reuse_level": s.get("reuse_level"),
            "description": s.get("description"),
            "source_attribution": "ESCO v1.2.1 (CC BY 4.0)",
        }
        for s in raw_skills_input
    ]

    formatted_occs: list[dict[str, Any]] = []
    formatted_rels: list[dict[str, Any]] = []

    for occ in raw_occs:
        isco = str(occ.get("isco_group", "")).strip()
        title = " ".join(str(occ.get("title", "")).split())
        if not _is_retained_it_occupation(isco, title):
            continue

        category = ESCO_TITLE_TO_CATEGORY.get(title.lower()) or _fallback_category_for_isco(isco)
        nco_code = ISCO_TO_NCO_2015.get(isco)
        formatted_occs.append(
            {
                "occupation_code": occ["uri"],
                "isco_group": isco,
                "nco_2015_code": nco_code,
                "title": title,
                "alt_labels": occ.get("alt_labels", []),
                "description": occ.get("description") or f"{title} IT sector occupation.",
                "category_name": category,
                "source_attribution": "ESCO v1.2.1 (CC BY 4.0) + NCO-2015 Crosswalk",
            }
        )
        for s in occ.get("essential_skills", []):
            formatted_rels.append(
                {
                    "occupation_code": occ["uri"],
                    "skill_code": s["uri"],
                    "relation_type": "essential",
                    "weight": 1.0,
                }
            )
        for s in occ.get("optional_skills", []):
            formatted_rels.append(
                {
                    "occupation_code": occ["uri"],
                    "skill_code": s["uri"],
                    "relation_type": "optional",
                    "weight": 0.5,
                }
            )

    # Append transparent India IT Specialization Tracks using existing verified ESCO skill URIs
    for track in _INDIA_SPECIALIZATION_TRACKS:
        track_rels: list[dict[str, Any]] = []
        for term in track["essential_skill_terms"]:
            uri = skill_label_to_uri.get(term.lower())
            if uri:
                track_rels.append(
                    {
                        "occupation_code": track["occupation_code"],
                        "skill_code": uri,
                        "relation_type": "essential",
                        "weight": 1.0,
                    }
                )
        for term in track["optional_skill_terms"]:
            uri = skill_label_to_uri.get(term.lower())
            if uri:
                track_rels.append(
                    {
                        "occupation_code": track["occupation_code"],
                        "skill_code": uri,
                        "relation_type": "optional",
                        "weight": 0.5,
                    }
                )
        if track_rels:
            formatted_occs.append(
                {
                    "occupation_code": track["occupation_code"],
                    "isco_group": track["isco_group"],
                    "nco_2015_code": track["nco_2015_code"],
                    "title": track["title"],
                    "alt_labels": track["alt_labels"],
                    "description": track["description"],
                    "category_name": track["category_name"],
                    "source_attribution": (
                        "India IT Track Alignment (ESCO v1.2.1 Skills + NCO-2015)"
                    ),
                }
            )
            formatted_rels.extend(track_rels)

    bundle = validate_and_deduplicate_bundle(
        dataset_name=meta["dataset_name"],
        source_name=meta["source_name"],
        source_url=meta["source_url"],
        license_name=meta["license_name"],
        version_tag=meta["version_tag"],
        published_at=meta.get("published_at"),
        raw_occupations=formatted_occs,
        raw_skills=formatted_skills,
        raw_relations=formatted_rels,
        strict_mode=strict_mode,
    )

    if processed_out_path is not None:
        processed_out_path.parent.mkdir(parents=True, exist_ok=True)
        raw_bytes = hashlib.sha256(raw_snapshot_path.read_bytes()).hexdigest()
        processed_payload = {
            "raw_snapshot_sha256": raw_bytes,
            "processed_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "bundle": bundle.model_dump(),
        }
        processed_out_path.write_text(
            json.dumps(processed_payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    return bundle
