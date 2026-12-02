"""Immutable domain constants, strict India IT taxonomy categories, and security limits."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ITCategorySpec:
    """Definition of one permitted CareerLens AI India IT sector category."""

    slug: str
    name: str
    description: str
    display_order: int


IT_CATEGORIES: tuple[ITCategorySpec, ...] = (
    ITCategorySpec(
        slug="software-development",
        name="Software Development",
        description="General software engineering, application design, and systems programming.",
        display_order=1,
    ),
    ITCategorySpec(
        slug="python-development",
        name="Python Development",
        description="Python application, API, automation, and backend services development.",
        display_order=2,
    ),
    ITCategorySpec(
        slug="java-development",
        name="Java Development",
        description="Enterprise Java, Spring ecosystem, and JVM application development.",
        display_order=3,
    ),
    ITCategorySpec(
        slug="web-development",
        name="Web Development",
        description="Web standards, browser applications, CMS, and modern web engineering.",
        display_order=4,
    ),
    ITCategorySpec(
        slug="full-stack-development",
        name="Full Stack Development",
        description="End-to-end frontend, backend API, and database web engineering.",
        display_order=5,
    ),
    ITCategorySpec(
        slug="frontend-development",
        name="Frontend Development",
        description=(
            "Client-side UI architecture, JavaScript/TypeScript frameworks, and accessibility."
        ),
        display_order=6,
    ),
    ITCategorySpec(
        slug="backend-development",
        name="Backend Development",
        description="Server-side APIs, distributed services, microservices, and data persistence.",
        display_order=7,
    ),
    ITCategorySpec(
        slug="data-analytics",
        name="Data Analytics",
        description=(
            "Business intelligence, SQL querying, reporting, dashboards, and trend analysis."
        ),
        display_order=8,
    ),
    ITCategorySpec(
        slug="data-science",
        name="Data Science",
        description=(
            "Statistical modeling, experimentation, predictive analytics, and data pipelines."
        ),
        display_order=9,
    ),
    ITCategorySpec(
        slug="artificial-intelligence",
        name="Artificial Intelligence",
        description="Applied AI systems, NLP, computer vision, and intelligent automation.",
        display_order=10,
    ),
    ITCategorySpec(
        slug="machine-learning",
        name="Machine Learning",
        description="ML model training, evaluation, feature engineering, and MLOps workflows.",
        display_order=11,
    ),
    ITCategorySpec(
        slug="cloud-computing",
        name="Cloud Computing",
        description="Cloud architecture, IaaS/PaaS platforms, serverless, and cloud security.",
        display_order=12,
    ),
    ITCategorySpec(
        slug="devops",
        name="DevOps",
        description="CI/CD automation, containers, orchestration, observability, and SRE.",
        display_order=13,
    ),
    ITCategorySpec(
        slug="cybersecurity",
        name="Cybersecurity",
        description=(
            "Application/network security, SOC operations, vulnerability assessment, and IAM."
        ),
        display_order=14,
    ),
    ITCategorySpec(
        slug="database-administration",
        name="Database Administration",
        description="RDBMS/NoSQL administration, query tuning, backup, and data integrity.",
        display_order=15,
    ),
    ITCategorySpec(
        slug="networking",
        name="Networking",
        description="Enterprise routing/switching, network protocols, cloud networking, and NOC.",
        display_order=16,
    ),
    ITCategorySpec(
        slug="software-testing-qa",
        name="Software Testing and QA",
        description="Manual testing, test automation, API/performance QA, and release quality.",
        display_order=17,
    ),
    ITCategorySpec(
        slug="ui-ux-design",
        name="UI/UX Design",
        description="User research, wireframing, prototyping, design systems, and usability.",
        display_order=18,
    ),
)

IT_CATEGORY_NAMES: tuple[str, ...] = tuple(cat.name for cat in IT_CATEGORIES)
IT_CATEGORY_SLUGS: tuple[str, ...] = tuple(cat.slug for cat in IT_CATEGORIES)
IT_CATEGORY_BY_SLUG: dict[str, ITCategorySpec] = {cat.slug: cat for cat in IT_CATEGORIES}
IT_CATEGORY_BY_NAME: dict[str, ITCategorySpec] = {cat.name: cat for cat in IT_CATEGORIES}

# Strict ISCO-08 / NCO-2015 ICT Allowlist (prevents unrelated non-IT datasets)
ALLOWED_ISCO_PREFIXES: tuple[str, ...] = ("133", "25", "35")
# Graphic & multimedia designers (2166) allowed only when mapped to UI/UX roles
ALLOWED_SPECIAL_ISCO_CODES: frozenset[str] = frozenset({"2166"})

# Resume upload & parsing guards
ALLOWED_RESUME_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".txt"})
MAX_RESUME_SIZE_BYTES: int = 5 * 1024 * 1024  # 5 MB
PDF_MAGIC_BYTES: bytes = b"%PDF-"
MIN_EXTRACTABLE_WORDS: int = 10

# Authentication & security limits
MIN_PASSWORD_LENGTH: int = 8
MAX_FAILED_LOGIN_ATTEMPTS: int = 5
ACCOUNT_LOCKOUT_MINUTES: int = 15
DEFAULT_RETENTION_DAYS: int = 90
USER_ROLES: frozenset[str] = frozenset({"user", "admin"})
ACCOUNT_APPROVAL_STATUSES: frozenset[str] = frozenset(
    {"pending", "approved", "rejected", "suspended"}
)
DEFAULT_SESSION_TIMEOUT_MINUTES: int = 60
DEFAULT_ACTIVE_USER_WINDOW_DAYS: int = 30
PASSWORD_RESET_TOKEN_TTL_MINUTES: int = 30

# Reference Indian IT hubs for UI location filter dropdowns (not synthetic vacancies)
INDIAN_IT_HUBS: tuple[str, ...] = (
    "Bengaluru",
    "Hyderabad",
    "Pune",
    "Chennai",
    "Mumbai",
    "Delhi NCR",
    "Noida",
    "Gurugram",
    "Kolkata",
    "Ahmedabad",
)

EXPERIENCE_LEVELS: tuple[str, ...] = ("student", "fresher", "junior", "mid", "senior")

# Strict feature verification statuses mandated by project workflow
VERIFICATION_STATUSES: tuple[str, ...] = (
    "IMPLEMENTED AND VERIFIED",
    "IMPLEMENTED BUT NEEDS VERIFICATION",
    "PARTIALLY IMPLEMENTED",
    "NOT IMPLEMENTED",
    "BLOCKED BY EXTERNAL DEPENDENCY",
)
