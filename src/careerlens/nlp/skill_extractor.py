"""Deterministic section-aware skill, experience, and education extraction."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from careerlens.db.connection import get_connection

EXTRACTOR_VERSION = "careerlens-extractor-v1.0"

ConfidenceLevel = Literal["high", "medium", "low"]
OverallConfidence = Literal["high", "medium", "low", "none"]
MatchType = Literal["exact", "esco_alt_label", "it_alias", "user_confirmed"]

# Unambiguous ESCO parenthetical suffixes safe to strip for resume matching.
# Explicitly excludes "ML (computer programming)" so "ML" maps to Machine Learning, not Standard ML.
_SAFE_STEM_LABELS: frozenset[str] = frozenset(
    {
        "python (computer programming)",
        "java (computer programming)",
        "ruby (computer programming)",
        "assembly (computer programming)",
        "scratch (computer programming)",
        "haskell (computer programming)",
        "rust (computer programming)",
        "swift (computer programming)",
        "kotlin (computer programming)",
        "dart (computer programming)",
        "go (computer programming)",
        "aircrack (penetration testing tool)",
        "backbox (penetration testing tool)",
        "metasploit (penetration testing tool)",
    }
)

# Case-sensitive exact tokens to prevent false positives in prose
_CASE_SENSITIVE_TERMS: frozenset[str] = frozenset(
    {
        "c",
        "r",
        "go",
        "ai",
        "ml",
        "dl",
        "ui",
        "ux",
        "qa",
        "nn",
        "ann",
        "it",
        "ios",
        "aws",
        "gcp",
        "sql",
        "css",
        "php",
        "api",
        "ci/cd",
        "ui/ux",
        "bi",
        "ros",
        "sre",
        "sdet",
        "sap",
    }
)

# Short ambiguous ESCO alt-labels that cause noisy matches on normal resumes
_BLOCKED_ALT_LABELS: frozenset[str] = frozenset(
    {
        "noc",
        "nn",
        "laws",
        "ux",
        "it",
        "go",
        "or",
        "at",
        "in",
        "as",
        "is",
    }
)

# Verified mapping from common Indian IT resume terms -> canonical ESCO skill labels in active DB
_IT_RESUME_ALIASES: tuple[tuple[str, str, str], ...] = (
    # (resume_term, display_name, canonical_esco_label)
    ("python", "Python", "Python (computer programming)"),
    ("python3", "Python", "Python (computer programming)"),
    ("java", "Java", "Java (computer programming)"),
    ("ruby", "Ruby", "Ruby (computer programming)"),
    ("javascript", "JavaScript", "JavaScript"),
    ("js", "JavaScript", "JavaScript"),
    ("typescript", "TypeScript", "TypeScript"),
    ("ts", "TypeScript", "TypeScript"),
    ("c", "C", "C"),
    ("c++", "C++", "C++"),
    ("cpp", "C++", "C++"),
    ("c#", "C#", "C#"),
    ("csharp", "C#", "C#"),
    ("golang", "Go", "computer programming"),
    ("rust", "Rust", "computer programming"),
    ("kotlin", "Kotlin", "computer programming"),
    ("swift", "Swift", "Swift (computer programming)"),
    ("dart", "Dart", "computer programming"),
    ("r programming", "R", "R"),
    ("html", "HTML", "use markup languages"),
    ("html5", "HTML", "use markup languages"),
    ("css", "CSS", "CSS"),
    ("css3", "CSS", "style sheet languages"),
    ("tailwind", "Tailwind CSS", "style sheet languages"),
    ("tailwindcss", "Tailwind CSS", "style sheet languages"),
    ("bootstrap", "Bootstrap", "style sheet languages"),
    ("react", "React", "JavaScript Framework"),
    ("reactjs", "React", "JavaScript Framework"),
    ("react.js", "React", "JavaScript Framework"),
    ("next.js", "Next.js", "JavaScript Framework"),
    ("nextjs", "Next.js", "JavaScript Framework"),
    ("angular", "Angular", "Angular"),
    ("vue", "Vue.js", "JavaScript Framework"),
    ("vuejs", "Vue.js", "JavaScript Framework"),
    ("vue.js", "Vue.js", "JavaScript Framework"),
    ("gsap", "GSAP", "JavaScript Framework"),
    ("three.js", "Three.js", "JavaScript Framework"),
    ("threejs", "Three.js", "JavaScript Framework"),
    ("webgl", "WebGL", "JavaScript"),
    ("react three fiber", "React Three Fiber", "JavaScript Framework"),
    ("node.js", "Node.js", "JavaScript"),
    ("nodejs", "Node.js", "JavaScript"),
    ("express", "Express.js", "web programming"),
    ("express.js", "Express.js", "web programming"),
    ("expressjs", "Express.js", "web programming"),
    ("nestjs", "NestJS", "TypeScript"),
    ("asp.net core", "ASP.NET Core", "C#"),
    ("dotnet core", "ASP.NET Core", "C#"),
    ("django", "Django", "Python (computer programming)"),
    ("flask", "Flask", "Python (computer programming)"),
    ("fastapi", "FastAPI", "Python (computer programming)"),
    ("spring boot", "Spring Boot", "Java (computer programming)"),
    ("spring", "Spring Framework", "Java (computer programming)"),
    ("flutter", "Flutter", "mobile application development"),
    ("react native", "React Native", "mobile application development"),
    ("sql", "SQL", "SQL"),
    ("sqlite", "SQLite", "use databases"),
    ("postgres", "PostgreSQL", "PostgreSQL"),
    ("postgresql", "PostgreSQL", "PostgreSQL"),
    ("mysql", "MySQL", "MySQL"),
    ("mongodb", "MongoDB", "NoSQL"),
    ("nosql", "NoSQL", "NoSQL"),
    ("redis", "Redis", "NoSQL"),
    ("elasticsearch", "Elasticsearch", "NoSQL"),
    ("database design", "Database Design", "database design and structure"),
    ("rest api", "REST APIs", "design application interfaces"),
    ("rest apis", "REST APIs", "design application interfaces"),
    ("restful api", "REST APIs", "design application interfaces"),
    ("restful", "REST APIs", "design application interfaces"),
    ("graphql", "GraphQL", "design application interfaces"),
    ("websockets", "WebSockets", "design application interfaces"),
    ("websocket", "WebSockets", "design application interfaces"),
    ("git", "Git", "tools for software configuration management"),
    ("github", "GitHub", "tools for software configuration management"),
    ("gitlab", "GitLab", "tools for software configuration management"),
    ("docker", "Docker", "manage ICT virtualisation environments"),
    ("kubernetes", "Kubernetes", "manage ICT virtualisation environments"),
    ("k8s", "Kubernetes", "manage ICT virtualisation environments"),
    ("ci/cd", "CI/CD", "DevOps"),
    ("cicd", "CI/CD", "DevOps"),
    ("jenkins", "Jenkins", "DevOps"),
    ("github actions", "GitHub Actions", "DevOps"),
    ("terraform", "Terraform", "automate cloud tasks"),
    ("ansible", "Ansible", "automate cloud tasks"),
    ("aws", "AWS", "cloud technologies"),
    ("amazon web services", "AWS", "cloud technologies"),
    ("azure", "Azure", "cloud technologies"),
    ("microsoft azure", "Azure", "cloud technologies"),
    ("gcp", "Google Cloud", "cloud technologies"),
    ("google cloud", "Google Cloud", "cloud technologies"),
    ("google cloud platform", "Google Cloud", "cloud technologies"),
    ("cloud computing", "Cloud Computing", "cloud technologies"),
    ("monitoring", "Monitoring", "administer ICT system"),
    ("prometheus", "Monitoring", "administer ICT system"),
    ("grafana", "Monitoring", "administer ICT system"),
    ("linux", "Linux", "administer ICT system"),
    ("selenium", "Selenium", "tools for ICT test automation"),
    ("playwright", "Playwright", "tools for ICT test automation"),
    ("pytest", "Pytest", "execute software tests"),
    ("junit", "JUnit", "perform software unit testing"),
    ("unit testing", "Unit Testing", "perform software unit testing"),
    ("integration testing", "Integration Testing", "execute software tests"),
    ("performance testing", "Performance Testing", "execute software tests"),
    ("api testing", "API Testing", "execute software tests"),
    ("software testing", "Software Testing", "execute software tests"),
    ("postman", "Postman", "execute software tests"),
    ("machine learning", "Machine Learning", "machine learning"),
    ("ml", "Machine Learning", "machine learning"),
    ("deep learning", "Deep Learning", "deep learning"),
    ("dl", "Deep Learning", "deep learning"),
    ("artificial intelligence", "Artificial Intelligence", "principles of artificial intelligence"),
    ("ai", "Artificial Intelligence", "principles of artificial intelligence"),
    ("nlp", "NLP", "natural language processing"),
    ("natural language processing", "NLP", "natural language processing"),
    ("computer vision", "Computer Vision", "computer vision"),
    ("opencv", "OpenCV", "computer vision"),
    ("tensorflow", "TensorFlow", "deep learning"),
    ("pytorch", "PyTorch", "deep learning"),
    ("hugging face", "Hugging Face Transformers", "natural language processing"),
    ("huggingface", "Hugging Face Transformers", "natural language processing"),
    ("transformers", "Hugging Face Transformers", "natural language processing"),
    ("scikit-learn", "Scikit-learn", "machine learning"),
    ("sklearn", "Scikit-learn", "machine learning"),
    ("pandas", "Pandas", "data science"),
    ("numpy", "NumPy", "data science"),
    ("data science", "Data Science", "data science"),
    ("data analytics", "Data Analytics", "business analytics"),
    ("power bi", "Power BI", "data visualisation software"),
    ("tableau", "Tableau", "data visualisation software"),
    ("business intelligence", "Business Intelligence", "business intelligence"),
    ("bi", "Business Intelligence", "business intelligence"),
    ("etl", "ETL", "data extraction, transformation and loading tools"),
    ("data warehouse", "Data Warehouses", "data warehouse"),
    ("data warehouses", "Data Warehouses", "data warehouse"),
    ("snowflake", "Data Warehouses", "data warehouse"),
    ("bigquery", "Data Warehouses", "data warehouse"),
    ("kafka", "Kafka", "distributed computing"),
    ("apache kafka", "Kafka", "distributed computing"),
    ("distributed processing", "Distributed Processing", "distributed computing"),
    ("cybersecurity", "Cybersecurity", "cyber security"),
    ("cyber security", "Cyber Security", "cyber security"),
    ("network security", "Network Security", "ICT network security risks"),
    ("secure coding", "Secure Coding", "ICT security standards"),
    ("vulnerability assessment", "Vulnerability Assessment", "ICT security auditing tools"),
    ("cryptography", "Cryptography", "cryptography"),
    ("incident response", "Incident Response", "respond to cyber security incidents"),
    ("penetration testing", "Penetration Testing", "ethical hacking principles"),
    ("ethical hacking", "Ethical Hacking", "ethical hacking principles"),
    ("owasp", "OWASP", "ICT security standards"),
    ("wireshark", "Wireshark", "ICT network security risks"),
    ("nmap", "Nmap", "ICT network security risks"),
    ("tcp/ip", "TCP/IP", "ICT network security risks"),
    ("figma", "Figma", "create prototype of user experience solutions"),
    ("wireframing", "Wireframing", "create website wireframe"),
    ("wireframes", "Wireframing", "create website wireframe"),
    ("ui/ux", "UI/UX Design", "design user interface"),
    ("ui design", "UI Design", "design user interface"),
    ("ux design", "UX Design", "create prototype of user experience solutions"),
    ("agile", "Agile", "Agile project management"),
    ("scrum", "Scrum", "Agile project management"),
    ("oop", "Object-Oriented Programming", "object-oriented programming"),
    ("object oriented programming", "Object-Oriented Programming", "object-oriented programming"),
    ("microservices", "Microservices", "use an application-specific interface"),
    ("api", "API Design", "use an application-specific interface"),
    ("sdlc", "SDLC", "systems development life-cycle"),
    ("software development lifecycle", "SDLC", "systems development life-cycle"),
    ("dbms", "DBMS", "database management systems"),
    ("rdbms", "RDBMS", "database management systems"),
    ("debugging", "Debugging", "debug software"),
    ("troubleshooting", "Troubleshooting", "debug software"),
    ("design patterns", "Design Patterns", "use software design patterns"),
    ("vs code", "VS Code", "integrated development environment software"),
    ("vscode", "VS Code", "integrated development environment software"),
    ("pycharm", "PyCharm", "integrated development environment software"),
    ("intellij", "IntelliJ IDEA", "integrated development environment software"),
    ("prototyping", "Prototyping", "develop software prototype"),
    ("pyspark", "Apache Spark", "data science"),
    ("apache spark", "Apache Spark", "data science"),
    ("spark", "Apache Spark", "data science"),
    ("airflow", "Airflow", "data extraction, transformation and loading tools"),
    ("apache airflow", "Airflow", "data extraction, transformation and loading tools"),
    ("generative ai", "Generative AI", "principles of artificial intelligence"),
    ("genai", "Generative AI", "principles of artificial intelligence"),
    ("llm", "LLMs", "natural language processing"),
    ("llms", "LLMs", "natural language processing"),
    ("large language models", "LLMs", "natural language processing"),
    ("rag", "RAG", "natural language processing"),
    ("retrieval augmented generation", "RAG", "natural language processing"),
    ("embeddings", "Embeddings", "natural language processing"),
    ("vector database", "Vector Databases", "natural language processing"),
    ("vector databases", "Vector Databases", "natural language processing"),
    ("pinecone", "Vector Databases", "natural language processing"),
    ("faiss", "Vector Databases", "natural language processing"),
    ("ai agents", "AI Agents", "principles of artificial intelligence"),
    ("langchain", "AI Agents", "natural language processing"),
    ("langgraph", "AI Agents", "natural language processing"),
    ("model evaluation", "Model Evaluation", "machine learning"),
    ("mlops", "MLOps", "machine learning"),
    ("bash", "Bash", "administer ICT system"),
    ("powershell", "PowerShell", "administer ICT system"),
    ("serverless", "Serverless", "cloud technologies"),
    ("soc", "SOC Operations", "cyber security"),
    ("siem", "SIEM", "cyber security"),
    ("iam", "Identity Management", "cyber security"),
    ("identity management", "Identity Management", "cyber security"),
    ("unity", "Unity", "3D modelling"),
    ("unreal engine", "Unreal Engine", "3D modelling"),
    ("ros", "ROS", "robotics"),
    ("ros2", "ROS", "robotics"),
    ("rtos", "RTOS", "embedded systems"),
    ("sap", "SAP ABAP", "enterprise application integration"),
    ("sap abap", "SAP ABAP", "enterprise application integration"),
    ("salesforce", "Salesforce", "customer relationship management software"),
    ("servicenow", "ServiceNow", "IT service management"),
)

_SECTION_HEADERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "skills",
        re.compile(
            r"^(?:technical\s+skills|core\s+skills|skills|key\s+skills|tech\s+stack|"
            r"technologies|core\s+competencies|competencies|tools\s*(?:&|and)\s*technologies|"
            r"programming\s+languages(?:\s*(?:&|and)\s*(?:frameworks|tools))?|it\s+skills)"
            r"\s*[:\-–|]?$",
            re.IGNORECASE,
        ),
    ),
    (
        "internships",
        re.compile(
            r"^(?:internships?|internship\s+experience|industrial\s+training)\s*[:\-–|]?$",
            re.IGNORECASE,
        ),
    ),
    (
        "experience",
        re.compile(
            r"^(?:work\s+experience|professional\s+experience|experience|"
            r"relevant\s+experience|industry\s+experience|employment\s+history|"
            r"career\s+history|work\s+experience\s*(?:&|and)\s*internships?|"
            r"experience\s*(?:&|and)\s*internships?)\s*[:\-–|]?$",
            re.IGNORECASE,
        ),
    ),
    (
        "projects",
        re.compile(
            r"^(?:projects?|academic\s+projects?|personal\s+projects?|key\s+projects?|"
            r"selected\s+projects?|notable\s+projects?|mini\s+projects?|major\s+projects?|"
            r"capstone\s+projects?|project\s+work|"
            r"academic\s*(?:&|and)\s*personal\s+projects?|"
            r"projects?\s*(?:&|and)\s*hackathons?)\s*[:\-–|]?$",
            re.IGNORECASE,
        ),
    ),
    (
        "education",
        re.compile(
            r"^(?:education|academic\s+qualifications?|qualifications?|"
            r"academic\s+background|education\s*(?:&|and)\s*academic\s+background|"
            r"educational\s+details|academics)\s*[:\-–|]?$",
            re.IGNORECASE,
        ),
    ),
    (
        "certifications",
        re.compile(
            r"^(?:certifications?|licenses?\s*(?:&|and)\s*certifications?|"
            r"training\s*(?:&|and)\s*certifications?|"
            r"courses?\s*(?:&|and)\s*certifications?|"
            r"honors?\s*(?:&|and)\s*certifications?|"
            r"awards?\s*(?:&|and)\s*certifications?|certificates?)\s*[:\-–|]?$",
            re.IGNORECASE,
        ),
    ),
    (
        "summary",
        re.compile(
            r"^(?:summary|professional\s+summary|career\s+summary|executive\s+summary|"
            r"profile|personal\s+profile|objective|career\s+objective|about\s+me)\s*[:\-–|]?$",
            re.IGNORECASE,
        ),
    ),
    (
        "achievements",
        re.compile(
            r"^(?:achievements?|honors?\s*(?:&|and)\s*awards?|awards?|extracurriculars?)\s*[:\-–|]?$",
            re.IGNORECASE,
        ),
    ),
)

_INLINE_PREFIX_SECTIONS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "skills",
        re.compile(
            r"^(?:skills|technical\s+skills|core\s+skills|tech\s+stack|technologies)\s*[:\-–]\s*(.+)$",
            re.IGNORECASE,
        ),
    ),
    (
        "education",
        re.compile(r"^(?:education|qualification|degree)\s*[:\-–]\s*(.+)$", re.IGNORECASE),
    ),
    (
        "experience",
        re.compile(r"^(?:experience|work\s+experience)\s*[:\-–]\s*(.+)$", re.IGNORECASE),
    ),
    ("internships", re.compile(r"^internships?\s*[:\-–]\s*(.+)$", re.IGNORECASE)),
    (
        "projects",
        re.compile(
            r"^(?:projects|key\s+projects|academic\s+projects)\s*[:\-–]\s*(.+)$",
            re.IGNORECASE,
        ),
    ),
    (
        "certifications",
        re.compile(r"^(?:certifications?|certificates?)\s*[:\-–]\s*(.+)$", re.IGNORECASE),
    ),
    ("summary", re.compile(r"^(?:summary|profile|objective)\s*[:\-–]\s*(.+)$", re.IGNORECASE)),
)

_EXPERIENCE_DURATION_RE = re.compile(
    r"\b(?P<min>\d+(?:\.\d+)?)\s*(?:\+|plus)?\s*(?:(?:-|to|–)\s*(?P<max>\d+(?:\.\d+)?))?\s*"
    r"(?P<unit>years?|yrs?|months?|mos?)\b",
    re.IGNORECASE,
)

_MONTH_MAP: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_DATE_RANGE_RE = re.compile(
    r"\b(?:(?P<m1>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"\s+)?(?P<y1>(?:19|20)\d{2})\s*(?:-|–|to)\s*"
    r"(?:(?P<present>present|current|till\s+date|now)|"
    r"(?:(?P<m2>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"\s+)?(?P<y2>(?:19|20)\d{2}))\b",
    re.IGNORECASE,
)

_DEGREE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("B.Tech", re.compile(r"\b(?:B\.?\s*Tech|Bachelor\s+of\s+Technology)\b", re.IGNORECASE)),
    ("B.E.", re.compile(r"\b(?:B\.E\.?|BE)\b|\b(?i:Bachelor\s+of\s+Engineering)\b")),
    ("M.Tech", re.compile(r"\b(?:M\.?\s*Tech|Master\s+of\s+Technology)\b", re.IGNORECASE)),
    ("M.E.", re.compile(r"\b(?:M\.E\.?|ME)\b|\b(?i:Master\s+of\s+Engineering)\b")),
    (
        "MCA",
        re.compile(r"\b(?:M\.?\s*C\.?\s*A\.?|Master\s+of\s+Computer\s+Applications?)\b", re.I),
    ),
    (
        "BCA",
        re.compile(r"\b(?:B\.?\s*C\.?\s*A\.?|Bachelor\s+of\s+Computer\s+Applications?)\b", re.I),
    ),
    ("M.Sc", re.compile(r"\b(?:M\.?\s*Sc\.?|Master\s+of\s+Science)\b", re.IGNORECASE)),
    ("B.Sc", re.compile(r"\b(?:B\.?\s*Sc\.?|Bachelor\s+of\s+Science)\b", re.IGNORECASE)),
    ("Diploma", re.compile(r"\b(?:PG\s+Diploma|Post\s+Graduate\s+Diploma|Diploma)\b", re.I)),
    ("Ph.D", re.compile(r"\b(?:Ph\.?\s*D\.?|Doctor\s+of\s+Philosophy)\b", re.IGNORECASE)),
)

_FIELD_RE = re.compile(
    r"\b(?:Computer\s+Science(?:\s*(?:&|and)\s*Engineering)?|Information\s+Technology|"
    r"Computer\s+Applications|Data\s+Science|Artificial\s+Intelligence|"
    r"Software\s+Engineering|Electronics\s*(?:&|and)\s*Communication|CSE|IT|ECE)\b",
    re.IGNORECASE,
)

_YEAR_RE = re.compile(r"\b((?:199\d|20[0-3]\d))\b")


class ExtractedSkill(BaseModel):
    """Single skill matched against the active ESCO-backed IT taxonomy."""

    model_config = ConfigDict(frozen=True)

    skill_code: str
    canonical_label: str
    display_name: str
    skill_type: str
    match_type: MatchType
    confidence: ConfidenceLevel
    section: str
    evidence_snippet: str
    matched_terms: tuple[str, ...] = ()


class ExtractedEducation(BaseModel):
    """Structured degree/qualification extracted from resume text."""

    model_config = ConfigDict(frozen=True)

    degree: str
    field_of_study: str | None = None
    year: int | None = None
    snippet: str
    confidence: Literal["high", "medium"]


class ExperienceEntry(BaseModel):
    """Structured career experience entry separated by engagement type."""

    model_config = ConfigDict(frozen=True)

    title: str
    kind: Literal["full_time", "internship", "freelance"]
    period_text: str = ""
    months: int = 0
    snippet: str = ""


class ExtractedProject(BaseModel):
    """Structured project parsed cleanly from resume project sections."""

    model_config = ConfigDict(frozen=True)

    title: str
    technologies: tuple[str, ...] = ()
    summary: str = ""
    has_metrics: bool = False
    period_text: str = ""


class ExtractedContactSignals(BaseModel):
    """Privacy-safe boolean contact and portfolio presence signals (no raw PII stored)."""

    model_config = ConfigDict(frozen=True)

    has_email: bool = False
    has_phone: bool = False
    has_linkedin: bool = False
    has_github: bool = False
    has_portfolio: bool = False


class ExtractedExperience(BaseModel):
    """Conservative experience duration separated cleanly across full-time, intern & freelance."""

    model_config = ConfigDict(frozen=True)

    years_min: float | None = None
    years_max: float | None = None
    is_fresher_or_intern_only: bool = False
    snippets: tuple[str, ...] = ()
    confidence: OverallConfidence = "none"
    full_time_months: int = 0
    internship_months: int = 0
    freelance_months: int = 0
    entries: tuple[ExperienceEntry, ...] = ()
    uncertain_snippets: tuple[str, ...] = ()


class ResumeExtractionResult(BaseModel):
    """Complete structured resume extraction output with confidence indicators."""

    model_config = ConfigDict(frozen=True)

    skills: tuple[ExtractedSkill, ...]
    experience: ExtractedExperience
    education: tuple[ExtractedEducation, ...]
    overall_confidence: OverallConfidence
    extractor_version: str = EXTRACTOR_VERSION
    sections_detected: tuple[str, ...] = ()
    certifications: tuple[str, ...] = ()
    projects: tuple[str, ...] = ()
    structured_projects: tuple[ExtractedProject, ...] = ()
    contact_signals: ExtractedContactSignals = ExtractedContactSignals()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SkillMatchRule:
    """Compiled matching rule mapping a surface pattern to an active taxonomy skill."""

    skill_code: str
    canonical_label: str
    display_name: str
    skill_type: str
    match_type: MatchType
    pattern: re.Pattern[str]
    case_sensitive: bool
    requires_tech_section: bool = False


def _compile_term_pattern(term: str, *, case_sensitive: bool) -> re.Pattern[str]:
    escaped = re.escape(term.strip())
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.compile(rf"(?<![A-Za-z0-9_+#.]){escaped}(?![A-Za-z0-9_+#])", flags)


def build_skill_vocabulary_from_records(
    skill_records: list[dict[str, Any]],
) -> tuple[SkillMatchRule, ...]:
    """Compile boundary-safe skill rules from active IT taxonomy skill dictionaries."""
    by_label_lower: dict[str, dict[str, Any]] = {}
    for rec in skill_records:
        label = " ".join(str(rec.get("preferred_label", "")).split())
        if label:
            by_label_lower[label.casefold()] = rec

    rules: list[SkillMatchRule] = []
    seen_rules: set[tuple[str, str, MatchType]] = set()

    def _add_rule(
        *,
        rec: dict[str, Any],
        surface: str,
        display_name: str,
        match_type: MatchType,
    ) -> None:
        cleaned = " ".join(surface.split())
        if len(cleaned) < 1:
            return
        lower = cleaned.casefold()
        if match_type == "esco_alt_label" and (len(cleaned) <= 2 or lower in _BLOCKED_ALT_LABELS):
            return

        case_sensitive = lower in _CASE_SENSITIVE_TERMS
        requires_tech_section = lower in {"go", "r", "c", "nn", "ann"}
        key = (str(rec["skill_code"]), lower, match_type)
        if key in seen_rules:
            return
        seen_rules.add(key)

        pattern_text = cleaned.upper() if case_sensitive and len(cleaned) <= 4 else cleaned
        if lower == "go":
            pattern_text = "Go"
        elif lower == "r":
            pattern_text = "R"
        elif lower == "c":
            pattern_text = "C"

        rules.append(
            SkillMatchRule(
                skill_code=str(rec["skill_code"]),
                canonical_label=str(rec["preferred_label"]),
                display_name=display_name,
                skill_type=str(rec.get("skill_type", "skill/competence")),
                match_type=match_type,
                pattern=_compile_term_pattern(pattern_text, case_sensitive=case_sensitive),
                case_sensitive=case_sensitive,
                requires_tech_section=requires_tech_section,
            )
        )

    for rec in skill_records:
        pref = " ".join(str(rec.get("preferred_label", "")).split())
        if not pref:
            continue
        pref_lower = pref.casefold()
        clean_display = pref
        if pref_lower in _SAFE_STEM_LABELS:
            clean_display = re.sub(r"\s*\([^)]*\)$", "", pref).strip()

        _add_rule(
            rec=rec,
            surface=pref,
            display_name=clean_display,
            match_type="exact",
        )
        if clean_display.casefold() != pref_lower:
            _add_rule(
                rec=rec,
                surface=clean_display,
                display_name=clean_display,
                match_type="exact",
            )

        alts = rec.get("alt_labels") or []
        if isinstance(alts, str):
            alts = json.loads(alts or "[]")
        for alt in alts:
            alt_str = " ".join(str(alt).split())
            if alt_str:
                _add_rule(
                    rec=rec,
                    surface=alt_str,
                    display_name=clean_display,
                    match_type="esco_alt_label",
                )

    for term, display_name, target_esco_label in _IT_RESUME_ALIASES:
        # Prefer exact concrete canonical skill in active DB when available;
        # fall back to ESCO parent label so minimal unit-test vocabularies also resolve.
        disp_low = display_name.casefold()
        target_rec = (
            by_label_lower.get(disp_low)
            or by_label_lower.get(f"{disp_low} (computer programming)")
            or by_label_lower.get(target_esco_label.casefold())
        )
        if target_rec is not None:
            _add_rule(
                rec=target_rec,
                surface=term,
                display_name=display_name,
                match_type="it_alias",
            )

    return tuple(rules)


def load_active_skill_vocabulary(db_path: Path) -> tuple[SkillMatchRule, ...]:
    """Load skills actively linked to active IT occupations in SQLite."""
    conn = get_connection(db_path, read_only=True)
    try:
        rows = conn.execute(
            """
            SELECT DISTINCT
                s.skill_code,
                s.preferred_label,
                s.alt_labels_json,
                s.skill_type
            FROM skills s
            INNER JOIN dataset_versions dv ON dv.id = s.dataset_version_id
            INNER JOIN occupation_skill_map osm ON osm.skill_id = s.id
            INNER JOIN occupations o ON o.id = osm.occupation_id
            WHERE dv.validation_status = 'active' AND o.is_active = 1
            ORDER BY s.preferred_label ASC;
            """
        ).fetchall()
        records = [
            {
                "skill_code": row["skill_code"],
                "preferred_label": row["preferred_label"],
                "alt_labels": json.loads(row["alt_labels_json"] or "[]"),
                "skill_type": row["skill_type"],
            }
            for row in rows
        ]
    finally:
        conn.close()

    return build_skill_vocabulary_from_records(records)


_HEADING_DECOR_RE = re.compile(r"^(?:[#*•▪▸\-–—]+|\d+[.)])\s*")


def _clean_heading_candidate(line: str) -> str:
    stripped = _HEADING_DECOR_RE.sub("", line.strip())
    return stripped.strip(" \t|-–—")


def segment_resume_lines(text: str) -> list[tuple[str, str]]:
    """Tag each non-empty resume line with its detected section label."""
    current_section = "body"
    tagged: list[tuple[str, str]] = []

    for raw_line in text.splitlines():
        line = " ".join(raw_line.split())
        if not line:
            continue

        heading_candidate = _clean_heading_candidate(line)
        matched_header = False
        if heading_candidate and len(heading_candidate) <= 65:
            for sec_name, header_re in _SECTION_HEADERS:
                if header_re.fullmatch(heading_candidate):
                    current_section = sec_name
                    matched_header = True
                    break
        if matched_header:
            continue

        inline_matched = False
        for sec_name, inline_re in _INLINE_PREFIX_SECTIONS:
            m = inline_re.match(heading_candidate or line)
            if m:
                tagged.append((sec_name, line))
                inline_matched = True
                break
        if not inline_matched:
            tagged.append((current_section, line))

    return tagged


def _snippet_around(line: str, start: int, end: int, radius: int = 45) -> str:
    left = max(0, start - radius)
    right = min(len(line), end + radius)
    snippet = line[left:right].strip()
    if left > 0:
        snippet = "..." + snippet
    if right < len(line):
        snippet = snippet + "..."
    return snippet


def _score_skill_confidence(match_type: MatchType, section: str) -> ConfidenceLevel:
    if match_type == "exact" and section in {"skills", "projects", "experience", "internships"}:
        return "high"
    if match_type in {"exact", "esco_alt_label", "it_alias"} and section == "skills":
        return "high"
    if match_type in {"exact", "it_alias"}:
        return "medium"
    return "low"


_CONF_RANK: dict[ConfidenceLevel, int] = {"high": 3, "medium": 2, "low": 1}
_MATCH_RANK: dict[MatchType, int] = {"exact": 3, "esco_alt_label": 2, "it_alias": 1}


def extract_skills(
    tagged_lines: list[tuple[str, str]],
    vocabulary: tuple[SkillMatchRule, ...],
) -> tuple[ExtractedSkill, ...]:
    """Match active taxonomy skills across section-tagged resume lines."""
    best_by_code: dict[str, ExtractedSkill] = {}
    terms_by_code: dict[str, list[str]] = {}

    for section, line in tagged_lines:
        for rule in vocabulary:
            if rule.requires_tech_section and section not in {
                "skills",
                "projects",
                "experience",
                "internships",
            }:
                continue
            if rule.display_name == "Go" and rule.match_type == "exact" and section != "skills":
                continue
            match = rule.pattern.search(line)
            if match is None:
                continue

            # Guard against "C" followed by "++" / "#" or single-initial names like "A. C. Rao"
            if rule.display_name == "C":
                after = line[match.end() : match.end() + 2]
                before = line[max(0, match.start() - 2) : match.start()]
                if after.startswith(("++", "#")) or "." in before or after.startswith("."):
                    continue

            # Guard against "R" inside "R&D" or initials like "J. R."
            if rule.display_name == "R":
                after = line[match.end() : match.end() + 2]
                before = line[max(0, match.start() - 2) : match.start()]
                if after.startswith(("&", ".")) or "." in before:
                    continue

            matched_surface = (
                rule.display_name if rule.match_type == "it_alias" else match.group(0).strip()
            )
            term_list = terms_by_code.setdefault(rule.skill_code, [])
            if matched_surface.casefold() not in {t.casefold() for t in term_list}:
                term_list.append(matched_surface)

            conf = _score_skill_confidence(rule.match_type, section)
            candidate = ExtractedSkill(
                skill_code=rule.skill_code,
                canonical_label=rule.canonical_label,
                display_name=rule.display_name,
                skill_type=rule.skill_type,
                match_type=rule.match_type,
                confidence=conf,
                section=section,
                evidence_snippet=_snippet_around(line, match.start(), match.end()),
                matched_terms=tuple(term_list),
            )
            existing = best_by_code.get(rule.skill_code)
            if existing is None:
                best_by_code[rule.skill_code] = candidate
                continue

            cand_rank = (_CONF_RANK[candidate.confidence], _MATCH_RANK[candidate.match_type])
            exist_rank = (_CONF_RANK[existing.confidence], _MATCH_RANK[existing.match_type])
            if cand_rank > exist_rank:
                best_by_code[rule.skill_code] = candidate
            else:
                best_by_code[rule.skill_code] = existing.model_copy(
                    update={"matched_terms": tuple(term_list)}
                )

    return tuple(
        sorted(
            best_by_code.values(),
            key=lambda s: (-_CONF_RANK[s.confidence], s.display_name.casefold()),
        )
    )


def _merge_month_intervals(intervals: list[tuple[int, int]]) -> int:
    """Merge overlapping [start_ym, end_ym) month intervals to avoid double-counting."""
    if not intervals:
        return 0
    ordered = sorted(intervals)
    merged: list[tuple[int, int]] = [ordered[0]]
    for start_m, end_m in ordered[1:]:
        prev_s, prev_e = merged[-1]
        if start_m <= prev_e:
            merged[-1] = (prev_s, max(prev_e, end_m))
        else:
            merged.append((start_m, end_m))
    return sum(max(0, e - s) for s, e in merged)


_EDU_NOISE_RE = re.compile(
    r"\b(?:b\.?\s*tech|m\.?\s*tech|b\.?\s*e\.?|m\.?\s*e\.?|bca|mca|b\.?\s*sc|m\.?\s*sc|"
    r"bachelor|master|diploma|ph\.?\s*d|university|college|institute|school|cgpa|gpa|"
    r"semester|high\s+school|class\s+x)\b",
    re.IGNORECASE,
)
_PROJECT_NOISE_RE = re.compile(
    r"\b(?:academic\s+project|personal\s+project|capstone|mini\s+project|hackathon)\b",
    re.IGNORECASE,
)
_INTERN_RE = re.compile(r"\b(?:intern|internship|trainee|apprentice)\b", re.IGNORECASE)
_FREELANCE_RE = re.compile(
    r"\b(?:freelance|freelancer|contractor|consultant|self-employed)\b", re.IGNORECASE
)


def extract_experience(tagged_lines: list[tuple[str, str]]) -> ExtractedExperience:
    """Extract non-overlapping work tenure separated from education and projects."""
    now_dt = datetime.now(UTC)
    current_ym = now_dt.year * 12 + now_dt.month

    explicit_mins: list[float] = []
    explicit_maxs: list[float] = []
    full_time_intervals: list[tuple[int, int]] = []
    intern_intervals: list[tuple[int, int]] = []
    freelance_intervals: list[tuple[int, int]] = []
    entries: list[ExperienceEntry] = []
    snippets: list[str] = []
    uncertain: list[str] = []
    saw_fresher_or_intern = False

    for section, line in tagged_lines:
        lower = line.casefold()
        if any(tok in lower for tok in ("fresher", "intern", "internship", "entry level")):
            saw_fresher_or_intern = True
            if section in {"experience", "internships", "summary", "body"} and line not in snippets:
                snippets.append(line[:160])

        if section in {"education", "projects", "certifications"}:
            continue
        if _EDU_NOISE_RE.search(line) or _PROJECT_NOISE_RE.search(line):
            continue

        if section in {"experience", "internships", "summary", "body"}:
            for m in _EXPERIENCE_DURATION_RE.finditer(line):
                ctx = lower[max(0, m.start() - 35) : min(len(lower), m.end() + 35)]
                if any(bad in ctx for bad in ("b.tech", "degree", "bachelor", "master", "old")):
                    continue
                if section not in {"experience", "internships"} and not any(
                    kw in ctx for kw in ("experience", "exp", "work", "industry", "intern")
                ):
                    continue

                v_min = float(m.group("min"))
                v_max = float(m.group("max")) if m.group("max") else v_min
                if m.group("unit").lower().startswith("m"):
                    v_min = round(v_min / 12.0, 2)
                    v_max = round(v_max / 12.0, 2)
                if 0.0 <= v_min <= 45.0 and v_max <= 45.0:
                    explicit_mins.append(v_min)
                    explicit_maxs.append(max(v_min, v_max))
                    if line not in snippets:
                        snippets.append(line[:160])

        if section in {"experience", "internships"}:
            for dm in _DATE_RANGE_RE.finditer(line):
                y1 = int(dm.group("y1"))
                m1 = _MONTH_MAP.get((dm.group("m1") or "").lower(), 1)
                start_ym = y1 * 12 + m1
                if dm.group("present"):
                    end_ym = current_ym
                else:
                    y2 = int(dm.group("y2"))
                    m2 = _MONTH_MAP.get((dm.group("m2") or "").lower(), 12)
                    end_ym = y2 * 12 + m2
                span = end_ym - start_ym
                if span <= 0 or span > 45 * 12:
                    if line[:140] not in uncertain:
                        uncertain.append(line[:140])
                    continue

                if section == "internships" or _INTERN_RE.search(line):
                    kind: Literal["full_time", "internship", "freelance"] = "internship"
                    intern_intervals.append((start_ym, end_ym))
                elif _FREELANCE_RE.search(line):
                    kind = "freelance"
                    freelance_intervals.append((start_ym, end_ym))
                else:
                    kind = "full_time"
                    full_time_intervals.append((start_ym, end_ym))

                role_head = line[: dm.start()].strip(" -–—,|·:(")[:80] or (
                    "Internship" if kind == "internship" else "Software Role"
                )
                entries.append(
                    ExperienceEntry(
                        title=role_head,
                        kind=kind,
                        period_text=dm.group(0),
                        months=span,
                        snippet=line[:160],
                    )
                )
                if line not in snippets:
                    snippets.append(line[:160])

    ft_months = _merge_month_intervals(full_time_intervals)
    int_months = _merge_month_intervals(intern_intervals)
    fr_months = _merge_month_intervals(freelance_intervals)
    combined_work_months = _merge_month_intervals(
        [*full_time_intervals, *freelance_intervals]
    )

    if explicit_mins:
        min_years = min(explicit_mins) if len(explicit_mins) > 1 else explicit_mins[0]
        return ExtractedExperience(
            years_min=round(min_years, 1),
            years_max=round(max(explicit_maxs), 1),
            is_fresher_or_intern_only=saw_fresher_or_intern and max(explicit_maxs) <= 1.0,
            snippets=tuple(snippets[:6]),
            confidence="high",
            full_time_months=ft_months,
            internship_months=int_months,
            freelance_months=fr_months,
            entries=tuple(entries[:8]),
            uncertain_snippets=tuple(uncertain[:4]),
        )

    if combined_work_months > 0:
        approx_years = round(combined_work_months / 12.0, 1)
        return ExtractedExperience(
            years_min=approx_years,
            years_max=approx_years,
            is_fresher_or_intern_only=False,
            snippets=tuple(snippets[:6]),
            confidence="medium",
            full_time_months=ft_months,
            internship_months=int_months,
            freelance_months=fr_months,
            entries=tuple(entries[:8]),
            uncertain_snippets=tuple(uncertain[:4]),
        )

    if int_months > 0:
        intern_years = round(int_months / 12.0, 1)
        return ExtractedExperience(
            years_min=intern_years,
            years_max=intern_years,
            is_fresher_or_intern_only=True,
            snippets=tuple(snippets[:6]),
            confidence="medium",
            full_time_months=0,
            internship_months=int_months,
            freelance_months=0,
            entries=tuple(entries[:8]),
            uncertain_snippets=tuple(uncertain[:4]),
        )

    if saw_fresher_or_intern:
        return ExtractedExperience(
            years_min=0.0,
            years_max=0.5,
            is_fresher_or_intern_only=True,
            snippets=tuple(snippets[:6]),
            confidence="low",
            full_time_months=0,
            internship_months=0,
            freelance_months=0,
            entries=tuple(entries[:8]),
            uncertain_snippets=tuple(uncertain[:4]),
        )

    return ExtractedExperience(
        years_min=None,
        years_max=None,
        is_fresher_or_intern_only=False,
        snippets=(),
        confidence="none",
        uncertain_snippets=tuple(uncertain[:4]),
    )


def extract_education(tagged_lines: list[tuple[str, str]]) -> tuple[ExtractedEducation, ...]:
    """Extract degree, IT discipline, and year from resume text."""
    results: list[ExtractedEducation] = []
    seen: set[tuple[str, int | None]] = set()

    for section, line in tagged_lines:
        for degree_name, deg_re in _DEGREE_PATTERNS:
            if not deg_re.search(line):
                continue
            field_match = _FIELD_RE.search(line)
            field_val = " ".join(field_match.group(0).split()) if field_match else None
            years = [int(y) for y in _YEAR_RE.findall(line)]
            grad_year = max(years) if years else None
            key = (degree_name, grad_year)
            if key in seen:
                continue
            seen.add(key)
            results.append(
                ExtractedEducation(
                    degree=degree_name,
                    field_of_study=field_val,
                    year=grad_year,
                    snippet=line[:160],
                    confidence="high" if section == "education" else "medium",
                )
            )
            break

    return tuple(results)


_CERT_ISSUER_SPLIT_RE = re.compile(
    r",\s+(?=(?:AWS|Azure|Microsoft|Google|GCP|Oracle|Cisco|IBM|Meta|NPTEL|Coursera|"
    r"Udemy|HackerRank|LeetCode|edX|CompTIA|Postman|Databricks|Snowflake|Salesforce|"
    r"DeepLearning|Red\s+Hat|Kubernetes|CKA|CKAD|Certified)\b)",
    re.IGNORECASE,
)
_TECH_HINT_RE = re.compile(
    r"\b(?:Python|Java|JavaScript|TypeScript|React|Next\.js|Node\.js|Express\.js|"
    r"FastAPI|Django|Flask|Spring Boot|SQL|PostgreSQL|MySQL|MongoDB|SQLite|Redis|"
    r"Docker|Kubernetes|AWS|Azure|GCP|TensorFlow|PyTorch|Scikit-learn|Pandas|Git|HTML5?|CSS3?)\b",
    re.IGNORECASE,
)
_EMAIL_SIG_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE_SIG_RE = re.compile(r"(?:\+?\d[\d\s\-().]{8,14}\d)")
_LINKEDIN_SIG_RE = re.compile(r"linkedin\.com/(?:in|pub)/", re.IGNORECASE)
_GITHUB_SIG_RE = re.compile(r"github\.com/[A-Za-z0-9_.\-]+", re.IGNORECASE)
_URL_SIG_RE = re.compile(r"https?://[A-Za-z0-9.\-]+", re.IGNORECASE)


def extract_contact_signals(text: str) -> ExtractedContactSignals:
    """Detect contact and portfolio presence booleans strictly without exposing PII."""
    if not text:
        return ExtractedContactSignals()
    return ExtractedContactSignals(
        has_email=bool(_EMAIL_SIG_RE.search(text)),
        has_phone=bool(_PHONE_SIG_RE.search(text)),
        has_linkedin=bool(_LINKEDIN_SIG_RE.search(text)),
        has_github=bool(_GITHUB_SIG_RE.search(text)),
        has_portfolio=bool(_URL_SIG_RE.search(text)),
    )


def _split_certification_entries(raw_line: str) -> list[str]:
    """Split combined certification strings into individual clean certification names."""
    stripped = re.sub(r"^(?:certifications?|certificates?)\s*[:\-–]\s*", "", raw_line, flags=re.I)
    chunks: list[str] = []
    # Split first on hard separators: pipe, semicolon, middot, bullets, numbered dividers
    for part in re.split(r"\s*[|;·•▪▸]\s*|\s+\-\s+(?=[A-Z])|\s*\(\d+\)\s*", stripped):
        part = part.strip(" ,.-")
        if not part:
            continue
        # Then split on comma ONLY before recognized certification/issuer prefixes
        for sub in _CERT_ISSUER_SPLIT_RE.split(part):
            cleaned = " ".join(sub.strip(" ,.-").split())[:150]
            if cleaned and len(cleaned) >= 4:
                chunks.append(cleaned)
    return chunks


def extract_structured_projects(
    tagged_lines: list[tuple[str, str]],
) -> tuple[ExtractedProject, ...]:
    """Group resume project headings, tech stacks, and impact bullets into structured cards."""
    raw_lines = [
        line for sec, line in tagged_lines if sec == "projects"
    ]
    if not raw_lines:
        return ()

    projects: list[ExtractedProject] = []
    cur_title = ""
    cur_bullets: list[str] = []
    cur_period = ""

    def _flush() -> None:
        nonlocal cur_title, cur_bullets, cur_period
        if not cur_title and not cur_bullets:
            return
        title = cur_title or (cur_bullets[0][:75] if cur_bullets else "Project")
        joined = " ".join([title, *cur_bullets])
        techs = tuple(dict.fromkeys(m.group(0) for m in _TECH_HINT_RE.finditer(joined)))[:8]
        has_num = any(ch.isdigit() for ch in joined)
        summary = " ".join(cur_bullets[:2])[:220] if cur_bullets else ""
        projects.append(
            ExtractedProject(
                title=title[:100],
                technologies=techs,
                summary=summary,
                has_metrics=has_num,
                period_text=cur_period,
            )
        )
        cur_title = ""
        cur_bullets = []
        cur_period = ""

    for raw in raw_lines:
        line = re.sub(
            r"^(?:projects?|key\s+projects?|academic\s+projects?)\s*[:\-–]\s*",
            "",
            raw,
            flags=re.IGNORECASE,
        ).strip()
        if not line:
            continue
        is_bullet = raw.lstrip().startswith(("-", "*", "•", "▪", "▸"))
        period_match = _DATE_RANGE_RE.search(line)
        looks_like_header = (
            not is_bullet
            and len(line) <= 110
            and (
                "|" in line
                or "—" in line
                or " - " in line
                or period_match is not None
                or (not cur_title)
            )
        )
        action_verbs = ("built ", "developed ", "created ", "implemented ", "designed ")
        if looks_like_header and not line.lower().startswith(action_verbs):
            _flush()
            dm_txt = period_match.group(0) if period_match else ""
            title_part = line.replace(dm_txt, "").strip(" |–—,-") if dm_txt else line
            title_head = re.split(r"\s+[|—]\s+", title_part)[0].strip()
            cur_title = title_head[:90] or title_part[:90]
            cur_period = dm_txt
            # Preserve inline stack text after pipe as initial context
            if "|" in title_part or "—" in title_part:
                rest = title_part[len(title_head) :].strip(" |—-")
                if rest:
                    cur_bullets.append(rest)
        else:
            clean_b = line.lstrip("-*•▪▸ ").strip()
            if clean_b:
                cur_bullets.append(clean_b)

    _flush()
    return tuple(projects[:8])


def extract_certifications_and_projects(
    tagged_lines: list[tuple[str, str]],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Extract individually split certification strings and grouped project summaries."""
    cert_re = re.compile(
        r"\b(?:aws\s+certified|azure|google\s+cloud|cka|ckad|comptia|oracle\s+certified|"
        r"cisco\s+ccna|certified|nptel|coursera|udemy|certification|certificate)\b",
        re.IGNORECASE,
    )
    certs: list[str] = []
    seen_c: set[str] = set()

    for section, line in tagged_lines:
        clean = " ".join(line.lstrip("-*•▪▸ ").strip().split())
        if not clean:
            continue
        if section == "certifications" or (
            section not in {"projects", "education"} and cert_re.search(clean)
        ):
            for item in _split_certification_entries(clean):
                low = item.casefold()
                if low not in seen_c:
                    seen_c.add(low)
                    certs.append(item)

    structured_projs = extract_structured_projects(tagged_lines)
    projects: list[str] = []
    for sp in structured_projs:
        line = f"{sp.title} — {sp.summary}" if sp.summary else sp.title
        projects.append(line[:180])

    return tuple(certs[:12]), tuple(projects[:10])


def extract_resume_profile(
    text: str,
    vocabulary: tuple[SkillMatchRule, ...],
) -> ResumeExtractionResult:
    """Run complete structured skill, experience, education, project & contact extraction."""
    if not text or not text.strip():
        return ResumeExtractionResult(
            skills=(),
            experience=ExtractedExperience(),
            education=(),
            overall_confidence="none",
            warnings=("No text available for structured extraction.",),
        )

    tagged_lines = segment_resume_lines(text)
    sections_detected = tuple(dict.fromkeys(sec for sec, _ in tagged_lines))
    skills = extract_skills(tagged_lines, vocabulary)
    experience = extract_experience(tagged_lines)
    education = extract_education(tagged_lines)
    certifications, projects = extract_certifications_and_projects(tagged_lines)
    structured_projects = extract_structured_projects(tagged_lines)
    contact_signals = extract_contact_signals(text)

    warnings: list[str] = []
    high_or_med_skills = [s for s in skills if s.confidence in {"high", "medium"}]

    if not skills and experience.confidence == "none" and not education:
        overall: OverallConfidence = "none"
        warnings.append(
            "No recognized IT skills, experience durations, or degrees were identified."
        )
    elif len(high_or_med_skills) >= 3 or (
        len(high_or_med_skills) >= 1 and (experience.confidence == "high" or len(education) >= 1)
    ):
        overall = "high"
    elif len(skills) >= 1 or experience.confidence in {"high", "medium"} or len(education) >= 1:
        overall = "medium"
    else:
        overall = "low"

    if not skills:
        warnings.append("No matching IT skills from the active taxonomy were found.")
    if experience.confidence == "none":
        warnings.append("Work experience duration was not explicitly stated.")

    return ResumeExtractionResult(
        skills=skills,
        experience=experience,
        education=education,
        overall_confidence=overall,
        sections_detected=sections_detected,
        certifications=certifications,
        projects=projects,
        structured_projects=structured_projects,
        contact_signals=contact_signals,
        warnings=tuple(warnings),
    )


def classify_skill_category(
    display_name: str,
    canonical_label: str = "",
    skill_type: str = "",
) -> str:
    """Group an IT skill cleanly into a dashboard skill domain category."""
    low = f"{display_name} {canonical_label}".lower()
    if any(
        k in low
        for k in (
            "python",
            "java ",
            "java(",
            "javascript",
            "typescript",
            "c++",
            "c#",
            "ruby",
            "php",
            "scala",
            "golang",
            "rust",
            "kotlin",
            "swift",
            "r (",
            "sql",
        )
    ):
        if "sql" in low and "mysql" not in low and "postgres" not in low:
            return "Databases"
        return "Programming Languages"
    if any(
        k in low
        for k in (
            "react",
            "angular",
            "vue",
            "django",
            "flask",
            "fastapi",
            "spring",
            "next.js",
            "express",
            "pytorch",
            "tensorflow",
            "scikit",
            "pandas",
            "numpy",
            "node.js",
        )
    ):
        return "Frameworks & Libraries"
    if any(
        k in low
        for k in (
            "database",
            "mysql",
            "postgresql",
            "sqlite",
            "mongodb",
            "redis",
            "oracle",
            "rdbms",
            "dbms",
            "nosql",
        )
    ):
        return "Databases"
    if any(
        k in low
        for k in (
            "cloud",
            "aws",
            "azure",
            "gcp",
            "docker",
            "kubernetes",
            "terraform",
            "ansible",
            "devops",
            "ci/cd",
            "continuous integration",
            "serverless",
            "jenkins",
        )
    ):
        return "Cloud & DevOps"
    if (
        any(
            k in low
            for k in (
                "git",
                "linux",
                "vs code",
                "pycharm",
                "intellij",
                "postman",
                "jira",
                "figma",
                "pytest",
            )
        )
        or skill_type == "tool_tech"
    ):
        return "Developer Tools"
    return "Core IT & Domain Skills"


RESUME_SKILL_CATEGORIES: tuple[str, ...] = (
    "Programming Languages",
    "Frontend Development",
    "Backend Development",
    "Databases",
    "AI and Machine Learning",
    "Cloud and DevOps",
    "Developer Tools",
    "Core Computer Science",
    "Professional Skills",
)


def classify_resume_skill_category(
    display_name: str,
    canonical_label: str = "",
    skill_type: str = "",
) -> str:
    """Classify a resume skill into student-friendly UI category cards."""
    low = f" {display_name} {canonical_label} ".lower()

    # Check Databases before Programming Languages so SQL / PostgreSQL don't collide
    if any(
        k in low
        for k in (
            " sql ",
            "sql(",
            "mysql",
            "postgresql",
            "postgres",
            "sqlite",
            "mongodb",
            "redis",
            "oracle",
            "rdbms",
            "dbms",
            "nosql",
            "database",
            "dynamodb",
            "cassandra",
        )
    ):
        return "Databases"

    if any(
        k in low
        for k in (
            "python",
            "java ",
            "java(",
            " c++",
            " c#",
            " c ",
            "javascript",
            "typescript",
            "golang",
            " go ",
            "rust",
            "kotlin",
            "swift",
            "php",
            "ruby",
            "scala",
            "r (",
            "computer programming",
        )
    ):
        return "Programming Languages"

    if any(
        k in low
        for k in (
            "machine learning",
            "deep learning",
            "artificial intelligence",
            "ai ",
            " ai",
            "nlp",
            "natural language",
            "computer vision",
            "pytorch",
            "tensorflow",
            "keras",
            "scikit",
            "pandas",
            "numpy",
            "data science",
            "data analysis",
            "llm",
            "rag",
            "generative",
        )
    ):
        return "AI and Machine Learning"

    if any(
        k in low
        for k in (
            "html",
            "css",
            "react",
            "angular",
            "vue",
            "next.js",
            "tailwind",
            "bootstrap",
            "frontend",
            "front-end",
            "ui/ux",
            "dom",
            "redux",
        )
    ):
        return "Frontend Development"

    if any(
        k in low
        for k in (
            "django",
            "flask",
            "fastapi",
            "spring",
            "node.js",
            "express",
            "rest",
            "graphql",
            "backend",
            "back-end",
            "microservices",
            "api",
            "web programming",
            "web application",
        )
    ):
        return "Backend Development"

    if any(
        k in low
        for k in (
            "aws",
            "azure",
            "gcp",
            "google cloud",
            "cloud",
            "docker",
            "kubernetes",
            "terraform",
            "ansible",
            "devops",
            "ci/cd",
            "continuous integration",
            "jenkins",
            "serverless",
            "nginx",
        )
    ):
        return "Cloud and DevOps"

    if (
        any(
            k in low
            for k in (
                "git",
                "github",
                "gitlab",
                "linux",
                "vs code",
                "pycharm",
                "intellij",
                "postman",
                "jira",
                "figma",
                "pytest",
                "junit",
                "selenium",
                "maven",
                "gradle",
            )
        )
        or skill_type == "tool_tech"
    ):
        return "Developer Tools"

    if any(
        k in low
        for k in (
            "agile",
            "scrum",
            "communication",
            "leadership",
            "teamwork",
            "project management",
            "problem solving",
            "presentation",
            "collaboration",
            "mentoring",
            "critical thinking",
        )
    ):
        return "Professional Skills"

    return "Core Computer Science"


def merge_self_assessed_skills(
    extraction: ResumeExtractionResult | None,
    self_assessed_labels: Sequence[str],
    vocabulary: tuple[SkillMatchRule, ...],
) -> ResumeExtractionResult:
    """Merge resume-extracted skills with self-assessed skills safely without score inflation."""
    base = extraction or ResumeExtractionResult(
        skills=(),
        experience=ExtractedExperience(),
        education=(),
        overall_confidence="none",
    )
    if not self_assessed_labels:
        return base

    by_label_rule: dict[str, SkillMatchRule] = {}
    for rule in vocabulary:
        by_label_rule.setdefault(rule.canonical_label.casefold(), rule)
        by_label_rule.setdefault(rule.display_name.casefold(), rule)

    existing_codes = {s.skill_code for s in base.skills}
    existing_labels = {s.canonical_label.casefold() for s in base.skills}
    merged: list[ExtractedSkill] = list(base.skills)

    for raw in self_assessed_labels:
        cleaned = " ".join(str(raw).strip().split())
        if not cleaned:
            continue
        low = cleaned.casefold()
        rule = by_label_rule.get(low)
        if rule is not None:
            if (
                rule.skill_code in existing_codes
                or rule.canonical_label.casefold() in existing_labels
            ):
                continue
            existing_codes.add(rule.skill_code)
            existing_labels.add(rule.canonical_label.casefold())
            merged.append(
                ExtractedSkill(
                    skill_code=rule.skill_code,
                    canonical_label=rule.canonical_label,
                    display_name=rule.display_name,
                    skill_type=rule.skill_type,
                    match_type="exact",
                    confidence="medium",
                    section="self_assessment",
                    evidence_snippet="Self-assessed in Career Profile",
                    matched_terms=(cleaned,),
                )
            )
        elif low not in existing_labels:
            existing_labels.add(low)
            merged.append(
                ExtractedSkill(
                    skill_code=f"self:{low[:40]}",
                    canonical_label=cleaned,
                    display_name=cleaned,
                    skill_type="knowledge",
                    match_type="exact",
                    confidence="medium",
                    section="self_assessment",
                    evidence_snippet="Self-assessed in Career Profile",
                    matched_terms=(cleaned,),
                )
            )

    new_overall = base.overall_confidence
    if new_overall == "none" and merged:
        new_overall = "medium"

    return ResumeExtractionResult(
        skills=tuple(merged),
        experience=base.experience,
        education=base.education,
        overall_confidence=new_overall,
        sections_detected=base.sections_detected,
        certifications=base.certifications,
        projects=base.projects,
        structured_projects=base.structured_projects,
        contact_signals=base.contact_signals,
        warnings=base.warnings,
        extractor_version=base.extractor_version,
    )
