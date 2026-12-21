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
PASSWORD_RESET_OTP_LENGTH: int = 6
PASSWORD_RESET_OTP_TTL_MINUTES: int = 5
PASSWORD_RESET_OTP_MAX_ATTEMPTS: int = 5
PASSWORD_RESET_OTP_RESEND_COOLDOWN_SECONDS: int = 60
PASSWORD_RESET_OTP_HOURLY_LIMIT: int = 5
PASSWORD_RESET_OTP_GLOBAL_HOURLY_LIMIT: int = 50

# Reference Indian IT hubs for UI location filter dropdowns & geo analytics (not synthetic vacancies)
INDIAN_IT_HUBS: tuple[str, ...] = (
    "Bengaluru",
    "Hyderabad",
    "Pune",
    "Chennai",
    "Mumbai",
    "Delhi NCR",
    "Gurugram",
    "Noida",
    "Kolkata",
    "Ahmedabad",
    "Kochi",
    "Thiruvananthapuram",
    "Coimbatore",
    "Mysuru",
    "Mangaluru",
    "Bhubaneswar",
    "Visakhapatnam",
    "Jaipur",
    "Indore",
    "Chandigarh",
    "Nagpur",
)

# Verified WGS-84 city coordinates for observed India IT market Plotly Geo maps
INDIA_CITY_COORDINATES: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9716, 77.5946),
    "Hyderabad": (17.3850, 78.4867),
    "Pune": (18.5204, 73.8567),
    "Chennai": (13.0827, 80.2707),
    "Mumbai": (19.0760, 72.8777),
    "Delhi NCR": (28.6139, 77.2090),
    "Gurugram": (28.4595, 77.0266),
    "Noida": (28.5355, 77.3910),
    "Kolkata": (22.5726, 88.3639),
    "Ahmedabad": (23.0225, 72.5714),
    "Kochi": (9.9312, 76.2673),
    "Thiruvananthapuram": (8.5241, 76.9366),
    "Coimbatore": (11.0168, 76.9558),
    "Mysuru": (12.2958, 76.6394),
    "Mangaluru": (12.9141, 74.8560),
    "Bhubaneswar": (20.2961, 85.8245),
    "Visakhapatnam": (17.6868, 83.2185),
    "Jaipur": (26.9124, 75.7873),
    "Indore": (22.7196, 75.8577),
    "Chandigarh": (30.7333, 76.7794),
    "Nagpur": (21.1458, 79.0882),
    "Vadodara": (22.3072, 73.1812),
    "Surat": (21.1702, 72.8311),
    "Lucknow": (26.8467, 80.9462),
    "Bhopal": (23.2599, 77.4126),
    "Patna": (25.5941, 85.1376),
    "Guwahati": (26.1445, 91.7362),
    "Dehradun": (30.3165, 78.0322),
    "Nashik": (19.9975, 73.7898),
}

EXPERIENCE_LEVELS: tuple[str, ...] = ("student", "fresher", "junior", "mid", "senior")

# Strict feature verification statuses mandated by project workflow
VERIFICATION_STATUSES: tuple[str, ...] = (
    "IMPLEMENTED AND VERIFIED",
    "IMPLEMENTED BUT NEEDS VERIFICATION",
    "PARTIALLY IMPLEMENTED",
    "NOT IMPLEMENTED",
    "BLOCKED BY EXTERNAL DEPENDENCY",
)
