"""Verified IT Employer Directory & Dynamic Provider Join for CareerLens AI."""

from __future__ import annotations

import base64
import html
import json
import logging
import re
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict

from careerlens.db.connection import (
    DbTarget,
    database_exists,
    is_operational_error,
    is_postgres_connection,
    transaction,
)
from careerlens.providers.base import ProviderName

EmployerCategory = Literal[
    "Global Tech",
    "Indian IT Services",
    "Product & Fintech",
    "Cloud & Security",
]


class VerifiedEmployer(BaseModel):
    """Standardized verified employer entry (never fabricates unverified ATS feeds)."""

    model_config = ConfigDict(frozen=True)

    slug: str
    company_name: str
    employer_type: EmployerCategory
    official_website: str
    career_portal_url: str
    feed_provider: ProviderName | None = None
    board_slug: str | None = None
    indian_hubs: tuple[str, ...] = ()
    is_priority: bool = False
    domains: tuple[str, ...] = ()
    brand_color: str = "#6366F1"
    aliases: tuple[str, ...] = ()
    integration_note: str = ""


VERIFIED_EMPLOYERS: tuple[VerifiedEmployer, ...] = (
    # --- 25 Priority Technology Companies (Live Official Feeds + Official Portals) ---
    VerifiedEmployer(
        slug="amazon",
        company_name="Amazon",
        employer_type="Global Tech",
        official_website="https://www.aboutamazon.in",
        career_portal_url="https://www.amazon.jobs/en/locations/india",
        feed_provider="company_feeds",
        board_slug="amazon",
        indian_hubs=("Bengaluru", "Hyderabad", "Chennai", "Pune", "Gurugram", "Mumbai"),
        is_priority=True,
        domains=("Software Engineering", "Backend", "AI & ML", "Data Engineering", "Fresher & Internships"),
        brand_color="#F59E0B",
        aliases=("amazon", "amazon.com", "amazon dev center", "adci"),
        integration_note="Live official Amazon Jobs JSON feed (India listings, deduplicated with AWS).",
    ),
    VerifiedEmployer(
        slug="aws",
        company_name="Amazon Web Services (AWS)",
        employer_type="Cloud & Security",
        official_website="https://aws.amazon.com",
        career_portal_url="https://www.amazon.jobs/en-gb/amazon-web-services",
        feed_provider="company_feeds",
        board_slug="aws",
        indian_hubs=("Bengaluru", "Hyderabad", "Mumbai", "Pune", "Chennai", "Gurugram"),
        is_priority=True,
        domains=("Cloud Computing", "DevOps & SRE", "AI & ML", "Cybersecurity", "Solutions Architecture"),
        brand_color="#EA580C",
        aliases=("aws", "amazon web services", "amazon web services (aws)"),
        integration_note="Live official Amazon Jobs AWS feed (India cloud roles, deduplicated with Amazon).",
    ),
    VerifiedEmployer(
        slug="oracle",
        company_name="Oracle",
        employer_type="Global Tech",
        official_website="https://www.oracle.com/in/",
        career_portal_url="https://careers.oracle.com/jobs/",
        feed_provider="company_feeds",
        board_slug="oracle",
        indian_hubs=("Bengaluru", "Hyderabad", "Pune", "Chennai", "Noida", "Mumbai"),
        is_priority=True,
        domains=("Cloud Infrastructure (OCI)", "Java & Backend", "Database Systems", "AI & ML", "Full Stack"),
        brand_color="#DC2626",
        aliases=("oracle", "oracle india", "oci"),
        integration_note="Live official Oracle Cloud Recruiting JSON feed (India filter).",
    ),
    VerifiedEmployer(
        slug="amd",
        company_name="AMD",
        employer_type="Global Tech",
        official_website="https://www.amd.com",
        career_portal_url="https://careers.amd.com/careers-home/jobs",
        feed_provider="company_feeds",
        board_slug="amd",
        indian_hubs=("Bengaluru", "Hyderabad"),
        is_priority=True,
        domains=("Systems Software", "AI & ML", "Compiler & GPU", "Embedded & VLSI", "Internships"),
        brand_color="#0F766E",
        aliases=("amd", "advanced micro devices"),
        integration_note="Live official AMD Careers JSON feed (India engineering hubs).",
    ),
    VerifiedEmployer(
        slug="adobe",
        company_name="Adobe",
        employer_type="Global Tech",
        official_website="https://www.adobe.com",
        career_portal_url="https://careers.adobe.com/us/en/c/engineering-jobs",
        feed_provider="company_feeds",
        board_slug="adobe",
        indian_hubs=("Noida", "Bengaluru"),
        is_priority=True,
        domains=("Software Engineering", "AI & GenAI", "Cloud Platforms", "Frontend & Full Stack"),
        brand_color="#E11D48",
        aliases=("adobe", "adobe india"),
        integration_note="Live official Adobe Workday careers feed when rate limits permit; portal fallback on throttle.",
    ),
    VerifiedEmployer(
        slug="freshworks",
        company_name="Freshworks",
        employer_type="Product & Fintech",
        official_website="https://www.freshworks.com",
        career_portal_url="https://www.freshworks.com/company/careers/",
        feed_provider="company_feeds",
        board_slug="freshworks",
        indian_hubs=("Chennai", "Bengaluru", "Hyderabad"),
        is_priority=True,
        domains=("SaaS Engineering", "Backend", "Frontend", "Cloud & DevOps", "AI & Analytics"),
        brand_color="#059669",
        aliases=("freshworks",),
        integration_note="Live official SmartRecruiters public postings API (India country filter).",
    ),
    VerifiedEmployer(
        slug="razorpay",
        company_name="Razorpay",
        employer_type="Product & Fintech",
        official_website="https://razorpay.com",
        career_portal_url="https://razorpay.com/jobs/",
        feed_provider="greenhouse",
        board_slug="razorpaysoftwareprivatelimited",
        indian_hubs=("Bengaluru", "Gurugram"),
        is_priority=True,
        domains=("Backend & Payments", "Full Stack", "Data & ML", "Cloud Security", "Internships"),
        brand_color="#2563EB",
        aliases=("razorpay", "razorpay software"),
        integration_note="Live official Greenhouse Job Board public API.",
    ),
    VerifiedEmployer(
        slug="google",
        company_name="Google",
        employer_type="Global Tech",
        official_website="https://about.google",
        career_portal_url="https://www.google.com/about/careers/applications/jobs/results/?location=India",
        indian_hubs=("Bengaluru", "Hyderabad", "Pune", "Gurugram"),
        is_priority=True,
        domains=("Software Engineering", "AI & ML", "Cloud (GCP)", "Site Reliability", "Student Internships"),
        brand_color="#4285F4",
        aliases=("google", "google india"),
        integration_note="Official Career Portal Only — automated retrieval disallowed by portal robots policy.",
    ),
    VerifiedEmployer(
        slug="microsoft",
        company_name="Microsoft",
        employer_type="Global Tech",
        official_website="https://www.microsoft.com",
        career_portal_url="https://careers.microsoft.com/v2/global/en/home.html",
        indian_hubs=("Hyderabad", "Bengaluru", "Noida"),
        is_priority=True,
        domains=("Software Engineering", "Azure Cloud", "AI & ML", "Security", "Graduate & Internships"),
        brand_color="#0284C7",
        aliases=("microsoft", "microsoft india"),
        integration_note="Official Career Portal Only — portal endpoint enforces strict automated rate limits.",
    ),
    VerifiedEmployer(
        slug="meta",
        company_name="Meta",
        employer_type="Global Tech",
        official_website="https://about.meta.com",
        career_portal_url="https://www.metacareers.com/jobs",
        indian_hubs=("Bengaluru", "Gurugram", "Hyderabad"),
        is_priority=True,
        domains=("Software Engineering", "AI Research & ML", "Production Engineering", "Data Science"),
        brand_color="#1D4ED8",
        aliases=("meta", "facebook"),
        integration_note="Official Career Portal Only — no public unauthenticated job API.",
    ),
    VerifiedEmployer(
        slug="apple",
        company_name="Apple",
        employer_type="Global Tech",
        official_website="https://www.apple.com",
        career_portal_url="https://jobs.apple.com/en-in/search?location=india-INDC",
        indian_hubs=("Bengaluru", "Hyderabad", "Mumbai"),
        is_priority=True,
        domains=("Software & ML", "iOS / macOS Platforms", "Silicon & Hardware", "Cloud Services"),
        brand_color="#334155",
        aliases=("apple", "apple india"),
        integration_note="Official Career Portal Only — API requires interactive session auth (HTTP 401).",
    ),
    VerifiedEmployer(
        slug="nvidia",
        company_name="NVIDIA",
        employer_type="Global Tech",
        official_website="https://www.nvidia.com",
        career_portal_url="https://jobs.nvidia.com/",
        indian_hubs=("Pune", "Bengaluru", "Hyderabad"),
        is_priority=True,
        domains=("AI & Deep Learning", "CUDA & Systems", "Graphics & GPU", "Robotics", "Internships"),
        brand_color="#16A34A",
        aliases=("nvidia",),
        integration_note="Official Career Portal Only — portal enforces Workday rate limits (HTTP 429).",
    ),
    VerifiedEmployer(
        slug="ibm",
        company_name="IBM",
        employer_type="Global Tech",
        official_website="https://www.ibm.com/in-en",
        career_portal_url="https://www.ibm.com/in-en/careers/search",
        indian_hubs=("Bengaluru", "Hyderabad", "Pune", "Chennai", "Kolkata", "Noida"),
        is_priority=True,
        domains=("Software Engineering", "Hybrid Cloud & Red Hat", "AI & watsonx", "Cybersecurity", "Consulting"),
        brand_color="#1E40AF",
        aliases=("ibm", "ibm india"),
        integration_note="Official Career Portal Only — no open public JSON board feed.",
    ),
    VerifiedEmployer(
        slug="cisco",
        company_name="Cisco",
        employer_type="Cloud & Security",
        official_website="https://www.cisco.com",
        career_portal_url="https://jobs.cisco.com/jobs/SearchJobs/India",
        indian_hubs=("Bengaluru", "Pune", "Chennai"),
        is_priority=True,
        domains=("Networking Software", "Cybersecurity", "Cloud & DevOps", "Software Engineering"),
        brand_color="#0891B2",
        aliases=("cisco", "cisco systems"),
        integration_note="Official Career Portal Only — portal enforces automated rate limits (HTTP 429).",
    ),
    VerifiedEmployer(
        slug="salesforce",
        company_name="Salesforce",
        employer_type="Cloud & Security",
        official_website="https://www.salesforce.com/in/",
        career_portal_url="https://careers.salesforce.com/en/jobs/",
        indian_hubs=("Hyderabad", "Bengaluru", "Mumbai", "Gurugram"),
        is_priority=True,
        domains=("CRM & Cloud Engineering", "Full Stack", "AI & Data Cloud", "Security", "Futureforce Interns"),
        brand_color="#0EA5E9",
        aliases=("salesforce",),
        integration_note="Official Career Portal Only — portal enforces Workday rate limits (HTTP 429).",
    ),
    VerifiedEmployer(
        slug="intel",
        company_name="Intel",
        employer_type="Global Tech",
        official_website="https://www.intel.in",
        career_portal_url="https://jobs.intel.com/en/search-jobs/India",
        indian_hubs=("Bengaluru", "Hyderabad"),
        is_priority=True,
        domains=("Firmware & Drivers", "AI Compilers", "Systems Software", "Silicon Engineering"),
        brand_color="#0369A1",
        aliases=("intel", "intel india"),
        integration_note="Official Career Portal Only — portal enforces automated rate limits (HTTP 429).",
    ),
    VerifiedEmployer(
        slug="sap",
        company_name="SAP",
        employer_type="Global Tech",
        official_website="https://www.sap.com/india/",
        career_portal_url="https://jobs.sap.com/search/?locationsearch=India",
        indian_hubs=("Bengaluru", "Pune", "Gurugram", "Mumbai"),
        is_priority=True,
        domains=("Enterprise Cloud & BTP", "Java & Full Stack", "ABAP & SAP HANA", "AI & Data", "Scholar Program"),
        brand_color="#2563EB",
        aliases=("sap", "sap labs", "sap labs india"),
        integration_note="Official Career Portal Only — portal restricts unauthenticated feed polling (HTTP 403).",
    ),
    VerifiedEmployer(
        slug="accenture",
        company_name="Accenture",
        employer_type="Indian IT Services",
        official_website="https://www.accenture.com/in-en",
        career_portal_url="https://www.accenture.com/in-en/careers",
        indian_hubs=("Bengaluru", "Hyderabad", "Pune", "Chennai", "Mumbai", "Gurugram", "Noida"),
        is_priority=True,
        domains=("Software Engineering", "Cloud & DevOps", "Data & AI", "Cybersecurity", "Graduate Hiring"),
        brand_color="#7C3AED",
        aliases=("accenture", "accenture india"),
        integration_note="Official Career Portal Only — no public unauthenticated job API.",
    ),
    VerifiedEmployer(
        slug="tcs",
        company_name="TCS",
        employer_type="Indian IT Services",
        official_website="https://www.tcs.com",
        career_portal_url="https://www.tcs.com/careers/india",
        indian_hubs=(
            "Mumbai",
            "Bengaluru",
            "Hyderabad",
            "Chennai",
            "Pune",
            "Kolkata",
            "Noida",
            "Kochi",
            "Bhubaneswar",
            "Thiruvananthapuram",
        ),
        is_priority=True,
        domains=("Software Development", "Cloud & Enterprise IT", "Data Analytics", "NQT Fresher Hiring"),
        brand_color="#4338CA",
        aliases=("tcs", "tata consultancy services"),
        integration_note="Official Career Portal Only — direct applications via TCS NextStep / Careers portal.",
    ),
    VerifiedEmployer(
        slug="infosys",
        company_name="Infosys",
        employer_type="Indian IT Services",
        official_website="https://www.infosys.com",
        career_portal_url="https://www.infosys.com/careers/apply.html",
        indian_hubs=(
            "Bengaluru",
            "Mysuru",
            "Pune",
            "Hyderabad",
            "Chennai",
            "Chandigarh",
            "Bhubaneswar",
            "Thiruvananthapuram",
            "Mangaluru",
            "Indore",
        ),
        is_priority=True,
        domains=("Full Stack & Java", "Cloud & Digital", "AI (Topaz)", "InfyTQ / Fresher Hiring"),
        brand_color="#0284C7",
        aliases=("infosys", "infosys limited"),
        integration_note="Official Career Portal Only — no public unauthenticated job JSON API.",
    ),
    VerifiedEmployer(
        slug="wipro",
        company_name="Wipro",
        employer_type="Indian IT Services",
        official_website="https://www.wipro.com",
        career_portal_url="https://careers.wipro.com/careers-home/",
        indian_hubs=("Bengaluru", "Hyderabad", "Pune", "Chennai", "Kolkata", "Kochi"),
        is_priority=True,
        domains=("Software Engineering", "Cloud Infrastructure", "Cybersecurity", "Graduate Hiring (NLTH)"),
        brand_color="#6D28D9",
        aliases=("wipro", "wipro limited"),
        integration_note="Official Career Portal Only — currently zero active public API postings.",
    ),
    VerifiedEmployer(
        slug="hcltech",
        company_name="HCLTech",
        employer_type="Indian IT Services",
        official_website="https://www.hcltech.com",
        career_portal_url="https://www.hcltech.com/careers/Careers-in-india",
        indian_hubs=("Noida", "Chennai", "Bengaluru", "Hyderabad", "Pune", "Nagpur", "Lucknow"),
        is_priority=True,
        domains=("Software & Engineering", "Cloud & Infra Ops", "Cybersecurity", "TechBee & Fresher Hiring"),
        brand_color="#1D4ED8",
        aliases=("hcl", "hcltech", "hcl technologies"),
        integration_note="Official Career Portal Only — no public unauthenticated job API.",
    ),
    VerifiedEmployer(
        slug="zoho",
        company_name="Zoho",
        employer_type="Indian IT Services",
        official_website="https://www.zoho.com",
        career_portal_url="https://www.zoho.com/careers/",
        indian_hubs=("Chennai", "Coimbatore", "Bengaluru"),
        is_priority=True,
        domains=("Java & C++ Systems", "Web & Full Stack", "Mobile (iOS/Android)", "QA & Technical Support"),
        brand_color="#DC2626",
        aliases=("zoho", "zoho corp", "zoho corporation"),
        integration_note="Official Career Portal Only — no public unauthenticated JSON feed.",
    ),
    VerifiedEmployer(
        slug="flipkart",
        company_name="Flipkart",
        employer_type="Product & Fintech",
        official_website="https://www.flipkart.com",
        career_portal_url="https://www.flipkartcareers.com/#!/joblist",
        indian_hubs=("Bengaluru",),
        is_priority=True,
        domains=("Backend & Distributed Systems", "Data Science & ML", "Frontend", "GRiD / Internships"),
        brand_color="#2563EB",
        aliases=("flipkart",),
        integration_note="Official Career Portal Only — dynamic portal without open JSON job API.",
    ),
    VerifiedEmployer(
        slug="phonepe",
        company_name="PhonePe",
        employer_type="Product & Fintech",
        official_website="https://www.phonepe.com",
        career_portal_url="https://www.phonepe.com/careers/",
        indian_hubs=("Bengaluru", "Pune"),
        is_priority=True,
        domains=("Fintech Backend", "Android & iOS", "Data Engineering", "Site Reliability", "Security"),
        brand_color="#5B21B6",
        aliases=("phonepe",),
        integration_note="Official Career Portal Only — no public unauthenticated job API.",
    ),
    # --- Additional Verified Public ATS Employers (Live Greenhouse / Lever / SmartRecruiters) ---
    VerifiedEmployer(
        slug="paytm",
        company_name="Paytm",
        employer_type="Product & Fintech",
        official_website="https://paytm.com",
        career_portal_url="https://paytm.com/careers/",
        feed_provider="lever",
        board_slug="paytm",
        indian_hubs=("Noida", "Bengaluru", "Mumbai"),
        domains=("Fintech Backend", "Java & Go", "Mobile Engineering", "Data Science"),
        brand_color="#0284C7",
        aliases=("paytm", "one97"),
        integration_note="Live official Lever Postings public API.",
    ),
    VerifiedEmployer(
        slug="swiggy",
        company_name="Swiggy",
        employer_type="Product & Fintech",
        official_website="https://careers.swiggy.com",
        career_portal_url="https://careers.swiggy.com/#/careers",
        feed_provider="company_feeds",
        board_slug="swiggy",
        indian_hubs=("Bengaluru", "Hyderabad"),
        domains=("Backend & Go/Java", "Data Science & ML", "Product Analytics", "Mobile"),
        brand_color="#EA580C",
        aliases=("swiggy",),
        integration_note="Live official SmartRecruiters public postings API (India country filter).",
    ),
    VerifiedEmployer(
        slug="meesho",
        company_name="Meesho",
        employer_type="Product & Fintech",
        official_website="https://www.meesho.com",
        career_portal_url="https://www.meesho.io/jobs",
        feed_provider="lever",
        board_slug="meesho",
        indian_hubs=("Bengaluru",),
        domains=("Backend Engineering", "Machine Learning", "Data Engineering", "Android & iOS"),
        brand_color="#C026D3",
    ),
    VerifiedEmployer(
        slug="cred",
        company_name="CRED",
        employer_type="Product & Fintech",
        official_website="https://cred.club",
        career_portal_url="https://careers.cred.club/",
        feed_provider="lever",
        board_slug="cred",
        indian_hubs=("Bengaluru", "Hyderabad"),
        domains=("Backend & Platform", "Mobile", "Data & Analytics", "Design Engineering"),
        brand_color="#1E293B",
    ),
    VerifiedEmployer(
        slug="groww",
        company_name="Groww",
        employer_type="Product & Fintech",
        official_website="https://groww.in",
        career_portal_url="https://groww.in/careers",
        feed_provider="greenhouse",
        board_slug="groww",
        indian_hubs=("Bengaluru",),
        domains=("Java & Backend", "Frontend React", "Mobile", "Security"),
        brand_color="#10B981",
    ),
    VerifiedEmployer(
        slug="zeta",
        company_name="Zeta",
        employer_type="Product & Fintech",
        official_website="https://www.zeta.tech",
        career_portal_url="https://careers.zeta.tech/",
        feed_provider="lever",
        board_slug="zeta",
        indian_hubs=("Bengaluru", "Hyderabad"),
        domains=("Cloud Banking Tech", "Backend", "DevOps & SRE", "QA"),
        brand_color="#6366F1",
    ),
    VerifiedEmployer(
        slug="databricks",
        company_name="Databricks",
        employer_type="Cloud & Security",
        official_website="https://www.databricks.com",
        career_portal_url="https://www.databricks.com/company/careers",
        feed_provider="greenhouse",
        board_slug="databricks",
        indian_hubs=("Bengaluru", "Mumbai"),
        domains=("Distributed Systems", "Data & AI Platform", "Cloud Engineering"),
        brand_color="#DC2626",
    ),
    VerifiedEmployer(
        slug="stripe",
        company_name="Stripe",
        employer_type="Product & Fintech",
        official_website="https://stripe.com",
        career_portal_url="https://stripe.com/jobs",
        feed_provider="greenhouse",
        board_slug="stripe",
        indian_hubs=("Bengaluru",),
        domains=("Payments Infrastructure", "Backend", "Full Stack", "Risk ML"),
        brand_color="#635BFF",
    ),
    VerifiedEmployer(
        slug="mongodb",
        company_name="MongoDB",
        employer_type="Cloud & Security",
        official_website="https://www.mongodb.com",
        career_portal_url="https://www.mongodb.com/careers",
        feed_provider="greenhouse",
        board_slug="mongodb",
        indian_hubs=("Gurugram", "Bengaluru"),
        domains=("Database Engineering", "Cloud Atlas", "Developer Relations", "Solutions Architect"),
        brand_color="#16A34A",
    ),
    VerifiedEmployer(
        slug="zscaler",
        company_name="Zscaler",
        employer_type="Cloud & Security",
        official_website="https://www.zscaler.com",
        career_portal_url="https://www.zscaler.com/careers",
        feed_provider="greenhouse",
        board_slug="zscaler",
        indian_hubs=("Bengaluru", "Chandigarh", "Pune", "Hyderabad"),
        domains=("Zero Trust Security", "Cloud Engineering", "C/C++ & Python", "Threat Research"),
        brand_color="#0284C7",
    ),
    VerifiedEmployer(
        slug="okta",
        company_name="Okta",
        employer_type="Cloud & Security",
        official_website="https://www.okta.com",
        career_portal_url="https://www.okta.com/company/careers/",
        feed_provider="greenhouse",
        board_slug="okta",
        indian_hubs=("Bengaluru",),
        domains=("Identity Security", "Cloud Backend", "Frontend", "SRE"),
        brand_color="#1D4ED8",
    ),
    VerifiedEmployer(
        slug="rubrik",
        company_name="Rubrik",
        employer_type="Cloud & Security",
        official_website="https://www.rubrik.com",
        career_portal_url="https://www.rubrik.com/company/careers",
        feed_provider="greenhouse",
        board_slug="rubrik",
        indian_hubs=("Bengaluru", "Pune", "Mumbai"),
        domains=("Data Security", "Distributed Storage", "Cloud & Go/C++"),
        brand_color="#0F766E",
    ),
    VerifiedEmployer(
        slug="gitlab",
        company_name="GitLab",
        employer_type="Cloud & Security",
        official_website="https://about.gitlab.com",
        career_portal_url="https://about.gitlab.com/jobs/",
        feed_provider="greenhouse",
        board_slug="gitlab",
        indian_hubs=("Remote (India-Eligible)", "Bengaluru"),
        domains=("DevSecOps Platform", "Ruby/Go Backend", "Kubernetes", "Remote Engineering"),
        brand_color="#EA580C",
    ),
    VerifiedEmployer(
        slug="elastic",
        company_name="Elastic",
        employer_type="Cloud & Security",
        official_website="https://www.elastic.co",
        career_portal_url="https://www.elastic.co/about/careers",
        feed_provider="greenhouse",
        board_slug="elastic",
        indian_hubs=("Bengaluru", "Remote (India-Eligible)"),
        domains=("Search & Observability", "Security", "Cloud & Java/Python"),
        brand_color="#0D9488",
    ),
    VerifiedEmployer(
        slug="twilio",
        company_name="Twilio",
        employer_type="Cloud & Security",
        official_website="https://www.twilio.com",
        career_portal_url="https://www.twilio.com/en-us/company/jobs",
        feed_provider="greenhouse",
        board_slug="twilio",
        indian_hubs=("Bengaluru", "Remote (India-Eligible)"),
        domains=("Communications APIs", "Distributed Cloud", "Data & ML"),
        brand_color="#DC2626",
    ),
    VerifiedEmployer(
        slug="datadog",
        company_name="Datadog",
        employer_type="Cloud & Security",
        official_website="https://www.datadoghq.com",
        career_portal_url="https://careers.datadoghq.com/",
        feed_provider="greenhouse",
        board_slug="datadog",
        indian_hubs=("Bengaluru", "Remote (India-Eligible)"),
        domains=("Observability", "Cloud Monitoring", "Distributed Systems"),
        brand_color="#7C3AED",
    ),
    VerifiedEmployer(
        slug="cloudflare",
        company_name="Cloudflare",
        employer_type="Cloud & Security",
        official_website="https://www.cloudflare.com",
        career_portal_url="https://www.cloudflare.com/careers/",
        feed_provider="greenhouse",
        board_slug="cloudflare",
        indian_hubs=("Bengaluru", "Hyderabad"),
        domains=("Edge Network", "Security", "Rust/Go Systems", "Technical Support"),
        brand_color="#EA580C",
    ),
    VerifiedEmployer(
        slug="coinbase",
        company_name="Coinbase",
        employer_type="Product & Fintech",
        official_website="https://www.coinbase.com",
        career_portal_url="https://www.coinbase.com/careers",
        feed_provider="greenhouse",
        board_slug="coinbase",
        indian_hubs=("Hyderabad", "Remote (India-Eligible)"),
        domains=("Fintech Infrastructure", "Backend", "Security", "Data Engineering"),
        brand_color="#2563EB",
    ),
    VerifiedEmployer(
        slug="figma",
        company_name="Figma",
        employer_type="Global Tech",
        official_website="https://www.figma.com",
        career_portal_url="https://www.figma.com/careers/",
        feed_provider="greenhouse",
        board_slug="figma",
        indian_hubs=("Bengaluru",),
        domains=("Design Tools", "Frontend & WebGL", "Distributed Systems"),
        brand_color="#9333EA",
    ),
    VerifiedEmployer(
        slug="tech-mahindra",
        company_name="Tech Mahindra",
        employer_type="Indian IT Services",
        official_website="https://www.techmahindra.com",
        career_portal_url="https://careers.techmahindra.com/",
        indian_hubs=("Pune", "Hyderabad", "Bengaluru", "Noida", "Chennai", "Bhubaneswar"),
        domains=("Enterprise IT", "Telecom Cloud", "Software Testing", "Graduate Hiring"),
        brand_color="#DC2626",
    ),
    VerifiedEmployer(
        slug="ltimindtree",
        company_name="LTIMindtree",
        employer_type="Indian IT Services",
        official_website="https://www.ltimindtree.com",
        career_portal_url="https://www.ltimindtree.com/india-careers/",
        indian_hubs=("Mumbai", "Bengaluru", "Pune", "Hyderabad", "Chennai"),
        domains=("Digital Engineering", "Data & Analytics", "Cloud Services"),
        brand_color="#1D4ED8",
    ),
    VerifiedEmployer(
        slug="persistent",
        company_name="Persistent Systems",
        employer_type="Indian IT Services",
        official_website="https://www.persistent.com",
        career_portal_url="https://www.persistent.com/careers/",
        indian_hubs=("Pune", "Nagpur", "Bengaluru", "Hyderabad", "Indore"),
        domains=("Digital Product Engineering", "Cloud", "Data & AI"),
        brand_color="#EA580C",
    ),
)

EARLY_CAREER_AND_ASHBY_EMPLOYERS: tuple[VerifiedEmployer, ...] = (
    VerifiedEmployer(
        slug="intuit",
        company_name="Intuit",
        employer_type="Product & Fintech",
        official_website="https://www.intuit.com",
        career_portal_url="https://www.intuit.com/careers/",
        indian_hubs=("Bengaluru",),
        is_priority=True,
        domains=("Software Engineering", "AI & Fintech", "Full Stack", "Data Science"),
        brand_color="#236CFF",
        aliases=("intuit", "intuit india"),
        integration_note="Official Career Portal Only — Workday endpoint enforces rate limits (HTTP 429).",
    ),
    VerifiedEmployer(
        slug="atlassian",
        company_name="Atlassian",
        employer_type="Product & Fintech",
        official_website="https://www.atlassian.com",
        career_portal_url="https://www.atlassian.com/company/careers/students",
        indian_hubs=("Bengaluru", "Remote (India-Eligible)"),
        is_priority=True,
        domains=("Early Careers", "Backend Java", "Frontend", "Cloud Reliability"),
        brand_color="#0052CC",
        aliases=("atlassian", "atlassian india", "atlassian early careers"),
        integration_note="Official Early Careers Portal Only — custom job portal without unauthenticated JSON API.",
    ),
    VerifiedEmployer(
        slug="arm",
        company_name="Arm",
        employer_type="Global Tech",
        official_website="https://www.arm.com",
        career_portal_url="https://careers.arm.com/",
        indian_hubs=("Bengaluru", "Noida"),
        is_priority=True,
        domains=("Embedded Software", "Silicon & SoC", "Compilers", "Computer Networking"),
        brand_color="#0091BD",
        aliases=("arm", "arm ltd", "arm india"),
        integration_note="Official Career Portal Only — Workday portal enforces automated rate limits (HTTP 429).",
    ),
    VerifiedEmployer(
        slug="atlan",
        company_name="Atlan",
        employer_type="Product & Fintech",
        official_website="https://atlan.com",
        career_portal_url="https://jobs.ashbyhq.com/atlan",
        feed_provider="ashby",
        board_slug="atlan",
        indian_hubs=("Bengaluru", "Delhi NCR", "Remote (India-Eligible)"),
        domains=("Data Engineering", "AI Platform", "Frontend", "Backend"),
        brand_color="#2563EB",
        aliases=("atlan",),
        integration_note="Live official Ashby Public Job Posting API (includeCompensation=true).",
    ),
    VerifiedEmployer(
        slug="notion",
        company_name="Notion",
        employer_type="Product & Fintech",
        official_website="https://www.notion.so",
        career_portal_url="https://jobs.ashbyhq.com/notion",
        feed_provider="ashby",
        board_slug="notion",
        indian_hubs=("Hyderabad", "Bengaluru"),
        domains=("Software Engineering", "AI Product", "Infrastructure"),
        brand_color="#111827",
        aliases=("notion",),
        integration_note="Live official Ashby Public Job Posting API (includeCompensation=true).",
    ),
    VerifiedEmployer(
        slug="openai",
        company_name="OpenAI",
        employer_type="Global Tech",
        official_website="https://openai.com",
        career_portal_url="https://jobs.ashbyhq.com/openai",
        feed_provider="ashby",
        board_slug="openai",
        indian_hubs=("Bengaluru", "Mumbai", "Delhi NCR"),
        domains=("Artificial Intelligence", "Generative AI", "Applied AI Engineering"),
        brand_color="#0F172A",
        aliases=("openai", "openai india"),
        integration_note="Live official Ashby Public Job Posting API (includeCompensation=true).",
    ),
    VerifiedEmployer(
        slug="composio",
        company_name="Composio",
        employer_type="Cloud & Security",
        official_website="https://composio.dev",
        career_portal_url="https://jobs.ashbyhq.com/composio",
        feed_provider="ashby",
        board_slug="composio",
        indian_hubs=("Bengaluru", "Remote (India-Eligible)"),
        domains=("AI Agents", "Python Development", "TypeScript", "Developer Infrastructure"),
        brand_color="#7C3AED",
        aliases=("composio",),
        integration_note="Live official Ashby Public Job Posting API (includeCompensation=true).",
    ),
    VerifiedEmployer(
        slug="cohere",
        company_name="Cohere",
        employer_type="Global Tech",
        official_website="https://cohere.com",
        career_portal_url="https://jobs.ashbyhq.com/cohere",
        feed_provider="ashby",
        board_slug="cohere",
        indian_hubs=("Bengaluru", "Remote (India-Eligible)"),
        domains=("Machine Learning", "Generative AI", "Distributed Systems"),
        brand_color="#39594D",
        aliases=("cohere",),
        integration_note="Live official Ashby Public Job Posting API (includeCompensation=true).",
    ),
    VerifiedEmployer(
        slug="elevenlabs",
        company_name="ElevenLabs",
        employer_type="Global Tech",
        official_website="https://elevenlabs.io",
        career_portal_url="https://jobs.ashbyhq.com/elevenlabs",
        feed_provider="ashby",
        board_slug="elevenlabs",
        indian_hubs=("Remote (India-Eligible)", "Bengaluru"),
        domains=("AI Audio", "Software Engineering", "Product Deployment"),
        brand_color="#1E293B",
        aliases=("elevenlabs",),
        integration_note="Live official Ashby Public Job Posting API (includeCompensation=true).",
    ),
    VerifiedEmployer(
        slug="supabase",
        company_name="Supabase",
        employer_type="Cloud & Security",
        official_website="https://supabase.com",
        career_portal_url="https://jobs.ashbyhq.com/supabase",
        feed_provider="ashby",
        board_slug="supabase",
        indian_hubs=("Remote (India-Eligible)",),
        domains=("Databases", "PostgreSQL", "Cloud Platform", "TypeScript"),
        brand_color="#10B981",
        aliases=("supabase",),
        integration_note="Live official Ashby Public Job Posting API (includeCompensation=true).",
    ),
)

ALL_EMPLOYERS_COMBINED: tuple[VerifiedEmployer, ...] = (
    *VERIFIED_EMPLOYERS,
    *EARLY_CAREER_AND_ASHBY_EMPLOYERS,
)

ASHBY_VERIFIED_EMPLOYERS: tuple[VerifiedEmployer, ...] = tuple(
    emp for emp in ALL_EMPLOYERS_COMBINED if emp.feed_provider == "ashby" and emp.board_slug
)

FEED_SUPPORTED_EMPLOYERS: tuple[VerifiedEmployer, ...] = tuple(
    emp for emp in ALL_EMPLOYERS_COMBINED if emp.feed_provider and emp.board_slug
)


class InternshipSourcePortal(BaseModel):
    """Documented government, student, or ATS internship source metadata."""

    model_config = ConfigDict(frozen=True)

    source_id: str
    source_name: str
    category: Literal["government", "student_platform", "ats_api", "company_portal"]
    official_website: str
    portal_url: str
    api_docs_url: str = ""
    api_access_status: str
    api_key_required: bool = False
    india_coverage: str
    internship_coverage: str
    compensation_available: str
    integration_limitation: str


GOVERNMENT_INTERNSHIP_PORTALS: tuple[InternshipSourcePortal, ...] = (
    InternshipSourcePortal(
        source_id="aicte",
        source_name="AICTE National Internship Portal",
        category="government",
        official_website="https://internship.aicte-india.org/",
        portal_url="https://internship.aicte-india.org/",
        api_access_status="Official Portal Link Only (robots.txt Disallow: /api/, /student/)",
        api_key_required=False,
        india_coverage="Pan-India ministries, PSUs & AICTE-registered companies",
        internship_coverage="Engineering, CS/IT, Digital & Virtual internships",
        compensation_available="Stipend & zero-stipend roles disclosed inside portal login",
        integration_limitation="robots.txt disallows automated /api/ and student dashboard access.",
    ),
    InternshipSourcePortal(
        source_id="meity_digital_india",
        source_name="Digital India Internship Scheme (MeitY)",
        category="government",
        official_website="https://intern.meity.gov.in/",
        portal_url="https://intern.meity.gov.in/",
        api_access_status="Official Portal Link Only (Redirects to student login)",
        api_key_required=False,
        india_coverage="MeitY HQ, New Delhi & NIC/STQC research divisions",
        internship_coverage="Cybersecurity, Cloud Governance, AI Policy & Web Development",
        compensation_available="Published scheme token stipend (typically ₹10,000/month when scheme open)",
        integration_limitation="Seasonal cohort portal gated behind student authentication (/login).",
    ),
    InternshipSourcePortal(
        source_id="meity_c2s",
        source_name="MeitY Chips to Startup (C2S) Internship",
        category="government",
        official_website="https://www.c2s.gov.in/internship.jsp",
        portal_url="https://www.c2s.gov.in/internship.jsp",
        api_access_status="Official Portal Link Only (CAPTCHA-protected portal)",
        api_key_required=False,
        india_coverage="100+ participating academic institutions & semiconductor R&D labs across India",
        internship_coverage="VLSI, Embedded Software, SoC Verification & Hardware-Software Co-design",
        compensation_available="Disclosed per participating C2S nodal center",
        integration_limitation="Portal includes CAPTCHA verification; automated retrieval skipped intentionally.",
    ),
    InternshipSourcePortal(
        source_id="nicsi",
        source_name="NICSI Internship Program",
        category="government",
        official_website="https://nicsi.nic.in/nicsi/internship/",
        portal_url="https://nicsi.nic.in/nicsi/internship/",
        api_access_status="Official Portal Link Only (Static JS portal, no public JSON API)",
        api_key_required=False,
        india_coverage="New Delhi & state NIC centres",
        internship_coverage="e-Governance Systems, Java/Python Web Tech, Cloud & Database Ops",
        compensation_available="Scheme notice / notification PDF details on portal",
        integration_limitation="No documented public JSON API endpoint exposed.",
    ),
    InternshipSourcePortal(
        source_id="ncs",
        source_name="National Career Service (NCS)",
        category="government",
        official_website="https://www.ncs.gov.in/",
        portal_url="https://www.ncs.gov.in/",
        api_access_status="Official Portal Link Only (SPA without open anonymous REST API)",
        api_key_required=False,
        india_coverage="Pan-India verified employers & Model Career Centres",
        internship_coverage="Entry-level IT traineeships & government-listed placements",
        compensation_available="Posted inside individual job seeker login sessions",
        integration_limitation="Requires partner/employer API credentials or authenticated user session.",
    ),
)

STUDENT_PLATFORM_PORTALS: tuple[InternshipSourcePortal, ...] = (
    InternshipSourcePortal(
        source_id="unstop",
        source_name="Unstop Internships",
        category="student_platform",
        official_website="https://unstop.com/",
        portal_url="https://unstop.com/internships",
        api_docs_url="https://unstop.com/robots.txt",
        api_access_status="Live Authorized Public API (robots.txt Allow: /api/public/*)",
        api_key_required=False,
        india_coverage="Pan-India IT hubs + Remote India-wide",
        internship_coverage="Software, Python, AI/ML, Full Stack, Data Analytics, UI/UX, Cloud",
        compensation_available="Structured monthly INR min/max stipend, paid/unpaid flag, and batch years",
        integration_limitation="Subject to upstream rate limits; keyword-matched IT filtering applied.",
    ),
    InternshipSourcePortal(
        source_id="internshala",
        source_name="Internshala",
        category="student_platform",
        official_website="https://internshala.com/",
        portal_url="https://internshala.com/internships/computer-science-internship/",
        api_docs_url="https://internshala.com/robots.txt",
        api_access_status="Official Portal Link Only (robots.txt Disallow: /api/, /internship/search/)",
        api_key_required=False,
        india_coverage="Pan-India student hubs & WFH",
        internship_coverage="CS/IT Development, Data Science, Testing, UI/UX",
        compensation_available="Displayed cleanly on official portal pages inside browser",
        integration_limitation="Strict robots.txt disallow rules and anti-bot WAF prohibit automated fetching.",
    ),
)


def match_employer_from_text(text: str) -> VerifiedEmployer | None:
    """Resolve a company mention inside a user query or chat prompt cleanly."""
    low = " ".join(text.lower().split())
    if not low:
        return None
    # Check specific multi-word employers first (AWS before Amazon, SAP Labs before SAP)
    ordered = sorted(
        ALL_EMPLOYERS_COMBINED,
        key=lambda e: -max([len(e.company_name), *(len(a) for a in e.aliases)], default=0),
    )
    for emp in ordered:
        terms = [emp.company_name.lower(), emp.slug.lower(), *(a.lower() for a in emp.aliases)]
        for term in dict.fromkeys(terms):
            if term and re.search(rf"\b{re.escape(term)}\b", low):
                return emp
    return None


def _resolve_company_logos_dir() -> Path:
    """Resolve assets/company_logos portably across local runs and Streamlit Community Cloud."""
    pkg_root = Path(__file__).resolve().parents[3] / "assets" / "company_logos"
    if pkg_root.is_dir():
        return pkg_root
    return Path.cwd() / "assets" / "company_logos"


# Centralized employer slug -> verified local logo file mapping inside assets/company_logos/
# Trademarks belong to their respective owners and are used strictly for nominative identification.
COMPANY_LOGO_FILES: dict[str, str] = {
    "amazon": "amazon.svg",
    "aws": "aws.png",
    "oracle": "oracle.svg",
    "amd": "amd.svg",
    "adobe": "adobe.svg",
    "freshworks": "freshworks.png",
    "razorpay": "razorpay.svg",
    "google": "google.png",
    "microsoft": "microsoft.png",
    "meta": "meta.svg",
    "apple": "apple.svg",
    "nvidia": "nvidia.svg",
    "ibm": "ibm.png",
    "cisco": "cisco.svg",
    "salesforce": "salesforce.svg",
    "intel": "intel.svg",
    "sap": "sap.svg",
    "accenture": "accenture.svg",
    "tcs": "tcs.svg",
    "infosys": "infosys.svg",
    "wipro": "wipro.svg",
    "hcltech": "hcltech.jpg",
    "zoho": "zoho.svg",
    "flipkart": "flipkart.png",
    "phonepe": "phonepe.svg",
    "paytm": "paytm.svg",
    "swiggy": "swiggy.svg",
    "meesho": "meesho.png",
    "cred": "cred.png",
    "groww": "groww.png",
    "zeta": "zeta.png",
    "databricks": "databricks.png",
    "stripe": "stripe.svg",
    "mongodb": "mongodb.png",
    "zscaler": "zscaler.png",
    "okta": "okta.svg",
    "rubrik": "rubrik.png",
    "gitlab": "gitlab.png",
    "elastic": "elastic.png",
    "twilio": "twilio.svg",
    "datadog": "datadog.svg",
    "cloudflare": "cloudflare.png",
    "coinbase": "coinbase.svg",
    "figma": "figma.png",
    "tech-mahindra": "tech-mahindra.png",
    "ltimindtree": "ltimindtree.png",
    "persistent": "persistent.png",
}

# Verified additional early-career / Ashby / official government portal local logo assets
EXTRA_COMPANY_LOGO_FILES: dict[str, str] = {
    "intuit": "intuit.png",
    "atlassian": "atlassian.png",
    "arm": "arm.png",
    "atlan": "atlan.png",
    "notion": "notion.png",
    "openai": "openai.png",
    "composio": "composio.png",
    "cohere": "cohere.png",
    "elevenlabs": "elevenlabs.png",
    "supabase": "supabase.png",
    "meity_c2s": "meity_c2s.png",
}

_AGGREGATOR_LOGO_BLOCK_TOKENS: tuple[str, ...] = (
    "unstop",
    "d2c",
    "greenhouse",
    "lever",
    "ashby",
    "jobsforce",
    "remotive",
    "adzuna",
    "jooble",
    "default-logo",
    "default_logo",
    "placeholder",
    "no-image",
    "no_image",
    "dummy",
)

_DYNAMIC_LOGO_CACHE: dict[str, str] = {}
_DYNAMIC_LOGO_CACHE_MTIME: int = -1


def _dynamic_logo_cache_path() -> Path:
    pkg_data = Path(__file__).resolve().parents[3] / "data"
    if pkg_data.is_dir():
        return pkg_data / "employer_logo_cache.json"
    return Path.cwd() / "data" / "employer_logo_cache.json"


def _load_dynamic_logo_cache() -> dict[str, str]:
    global _DYNAMIC_LOGO_CACHE_MTIME
    cpath = _dynamic_logo_cache_path()
    if not cpath.is_file():
        return _DYNAMIC_LOGO_CACHE
    try:
        mtime = cpath.stat().st_mtime_ns
    except OSError:
        return _DYNAMIC_LOGO_CACHE
    if mtime == _DYNAMIC_LOGO_CACHE_MTIME:
        return _DYNAMIC_LOGO_CACHE
    try:
        raw = json.loads(cpath.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(k, str) and isinstance(v, str) and is_valid_employer_logo_url(v):
                    _DYNAMIC_LOGO_CACHE[k.casefold()] = v
        _DYNAMIC_LOGO_CACHE_MTIME = mtime
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        logging.getLogger(__name__).debug("Ignoring unreadable employer logo cache: %s", exc)
    return _DYNAMIC_LOGO_CACHE


def is_valid_employer_logo_url(url: str | None) -> bool:
    """Validate that a remote logo URL is HTTPS and not a generic aggregator/placeholder image."""
    if not url or not isinstance(url, str):
        return False
    clean = url.strip()
    parsed = urlparse(clean)
    if parsed.scheme != "https" or not parsed.netloc:
        return False
    low = clean.lower()
    if any(tok in low for tok in _AGGREGATOR_LOGO_BLOCK_TOKENS):
        return False
    return True


def register_verified_employer_logo(company_name: str, logo_url: str | None) -> str | None:
    """Cache a verified non-aggregator employer logo URL locally by company name."""
    if not company_name or not is_valid_employer_logo_url(logo_url):
        return None
    cache = _load_dynamic_logo_cache()
    key = " ".join(company_name.split()).casefold()
    clean_url = str(logo_url).strip()
    if cache.get(key) == clean_url:
        return clean_url
    cache[key] = clean_url
    cpath = _dynamic_logo_cache_path()
    try:
        cpath.parent.mkdir(parents=True, exist_ok=True)
        cpath.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return clean_url


def resolve_dynamic_employer_logo_url(company_name: str) -> str | None:
    """Look up a previously verified non-aggregator employer logo URL for a company."""
    key = " ".join(company_name.split()).casefold()
    if not key:
        return None
    cache = _load_dynamic_logo_cache()
    url = cache.get(key)
    return url if is_valid_employer_logo_url(url) else None

_MIME_BY_SUFFIX: dict[str, str] = {
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


@lru_cache(maxsize=128)
def load_company_logo_data_uri(slug: str) -> str | None:
    """Return a cached data: URI for a verified local company logo asset, or None if unavailable."""
    clean_slug = slug.strip().lower()
    filename = COMPANY_LOGO_FILES.get(clean_slug) or EXTRA_COMPANY_LOGO_FILES.get(clean_slug)
    if not filename:
        return None
    logo_path = _resolve_company_logos_dir() / filename
    if not logo_path.is_file():
        return None
    mime = _MIME_BY_SUFFIX.get(logo_path.suffix.lower())
    if not mime:
        return None
    raw = logo_path.read_bytes()
    if not raw:
        return None
    encoded = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def resolve_company_logo_asset(
    company_name: str,
    *,
    slug: str | None = None,
) -> tuple[str | None, str]:
    """Resolve local logo data URI and brand color for any employer name or slug."""
    by_slug = {e.slug: e for e in ALL_EMPLOYERS_COMBINED}
    if slug and slug in by_slug:
        emp = by_slug[slug]
        return load_company_logo_data_uri(emp.slug), emp.brand_color

    low = " ".join(company_name.lower().split())
    # Preserve strict separation between AWS vs core Amazon
    if "amazon web services" in low or re.search(r"\baws\b", low):
        aws_emp = by_slug.get("aws")
        return load_company_logo_data_uri("aws"), (aws_emp.brand_color if aws_emp else "#EA580C")

    matched = match_employer_from_text(company_name)
    if matched is not None:
        return load_company_logo_data_uri(matched.slug), matched.brand_color

    if slug:
        return load_company_logo_data_uri(slug), "#6366F1"
    return None, "#6366F1"


def _compute_company_initials(company_name: str) -> str:
    words = [w for w in re.findall(r"[A-Za-z0-9]+", company_name) if w.lower() not in {"the", "inc", "ltd", "pvt"}]
    if "amazon web services" in company_name.lower() or "aws" in company_name.lower().split():
        return "AWS"
    if len(words) >= 2:
        return (words[0][0] + words[1][0]).upper()
    if words:
        return words[0][:2].upper()
    return "IT"


def build_company_logo_badge(
    company_name: str,
    brand_color: str = "#6366F1",
    *,
    slug: str | None = None,
    size_px: int = 48,
    fallback_logo_url: str | None = None,
) -> str:
    """Render an authentic 48x48 company logo (object-fit: contain), falling back cleanly on failure."""
    data_uri, resolved_color = resolve_company_logo_asset(company_name, slug=slug)
    px = max(44, min(int(size_px), 56))
    initials = _compute_company_initials(company_name)
    use_color = brand_color if re.match(r"^#[0-9A-Fa-f]{6}$", brand_color) else resolved_color
    safe_color = use_color if re.match(r"^#[0-9A-Fa-f]{6}$", use_color) else "#6366F1"
    font_size = "12" if len(initials) >= 3 else "14"

    remote_url = None
    if not data_uri:
        if fallback_logo_url and is_valid_employer_logo_url(fallback_logo_url):
            remote_url = fallback_logo_url.strip()
        else:
            remote_url = resolve_dynamic_employer_logo_url(company_name)

    img_src = data_uri or remote_url
    if img_src:
        onerror_js = (
            "this.style.display='none';if(this.nextElementSibling){this.nextElementSibling.style.display='inline-flex';}"
        )
        return (
            f'<span class="cl-comp-logo" style="display:inline-flex;align-items:center;'
            f'justify-content:center;width:{px}px;height:{px}px;min-width:{px}px;min-height:{px}px;'
            f'border-radius:12px;background:linear-gradient(145deg,#FFFFFF 0%,#FAF8FF 100%);'
            f'border:1px solid #E5E0F3;padding:6px;overflow:hidden;flex-shrink:0;box-sizing:border-box;">'
            f'<img src="{html.escape(img_src, quote=True)}" alt="{html.escape(company_name)} logo" '
            f'loading="lazy" onerror="{onerror_js}" '
            f'style="width:100%;height:100%;object-fit:contain;display:block;" />'
            f'<span class="cl-logo-fb" style="display:none;width:100%;height:100%;align-items:center;'
            f'justify-content:center;color:{safe_color};font-weight:700;font-size:{font_size}px;'
            f'letter-spacing:-0.02em;" aria-hidden="true">{html.escape(initials)}</span>'
            f"</span>"
        )

    return (
        f'<span class="cl-comp-logo" style="display:inline-flex;align-items:center;justify-content:center;'
        f'width:{px}px;height:{px}px;min-width:{px}px;min-height:{px}px;border-radius:12px;'
        f'background:linear-gradient(145deg,#FFFFFF 0%,#F5F3FF 100%);border:1px solid #E5E0F3;'
        f'color:{safe_color};font-weight:700;font-size:{font_size}px;letter-spacing:-0.02em;'
        f'flex-shrink:0;box-sizing:border-box;" '
        f'aria-hidden="true">{html.escape(initials)}</span>'
    )


def _match_live_stats_for_employer(
    emp: VerifiedEmployer,
    live_counts: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Match SQLite aggregated company stats without cross-counting Amazon vs AWS."""
    exact_keys = [emp.company_name.casefold(), *(a.casefold() for a in emp.aliases)]
    for k in exact_keys:
        if k in live_counts:
            return live_counts[k]
    # Keep Amazon and AWS strictly separated even on substring fallbacks
    emp_low = emp.company_name.casefold()
    for k_live, v_live in live_counts.items():
        if emp.slug == "amazon" and ("aws" in k_live or "web services" in k_live):
            continue
        if emp.slug == "aws" and "aws" not in k_live and "web services" not in k_live:
            continue
        if len(emp_low) >= 4 and (k_live.startswith(emp_low) or emp_low.startswith(k_live)):
            return v_live
    return None


def build_employer_directory_rows(db_path: DbTarget) -> list[dict[str, Any]]:
    """Combine verified employers + dynamically discovered database companies cleanly."""
    now_iso = datetime.now(UTC).isoformat(timespec="seconds")
    live_counts: dict[str, dict[str, Any]] = {}

    if database_exists(db_path):
        try:
            with transaction(db_path, read_only=True) as conn:
                if is_postgres_connection(conn):
                    query = """
                SELECT
                    MIN(company_name) AS company_name,
                    COUNT(*) AS active_vacancies,
                    MAX(fetched_at) AS last_verified_at,
                    STRING_AGG(DISTINCT COALESCE(city, location_raw), ',') AS cities_csv,
                    STRING_AGG(DISTINCT provider_name, ',') AS providers_csv
                FROM job_vacancies
                WHERE is_active = TRUE AND expires_at > ?
                GROUP BY LOWER(company_name);
                """
                else:
                    query = """
                SELECT
                    company_name,
                    COUNT(*) AS active_vacancies,
                    MAX(fetched_at) AS last_verified_at,
                    GROUP_CONCAT(DISTINCT COALESCE(city, location_raw)) AS cities_csv,
                    GROUP_CONCAT(DISTINCT provider_name) AS providers_csv
                FROM job_vacancies
                WHERE is_active = TRUE AND expires_at > ?
                GROUP BY LOWER(company_name);
                """
                rows = conn.execute(query, (now_iso,)).fetchall()
                for row in rows:
                    cname = str(row["company_name"] or "").strip()
                    if not cname:
                        continue
                    cities = [
                        c.strip() for c in str(row["cities_csv"] or "").split(",") if c.strip()
                    ]
                    providers = [
                        p.strip() for p in str(row["providers_csv"] or "").split(",") if p.strip()
                    ]
                    raw_last = row["last_verified_at"]
                    last_str = (
                        raw_last.isoformat(timespec="seconds")
                        if isinstance(raw_last, datetime)
                        else raw_last
                    )
                    live_counts[cname.casefold()] = {
                        "company_name": cname,
                        "active_vacancies": int(row["active_vacancies"]),
                        "last_verified_at": last_str,
                        "observed_cities": tuple(dict.fromkeys(cities))[:10],
                        "observed_providers": tuple(dict.fromkeys(providers)),
                    }
        except Exception as exc:
            if not is_operational_error(exc):
                raise

    records: list[dict[str, Any]] = []
    matched_live_keys: set[str] = set()

    for emp in VERIFIED_EMPLOYERS:
        stats = _match_live_stats_for_employer(emp, live_counts) or {}
        if stats:
            matched_live_keys.add(str(stats["company_name"]).casefold())

        active_count = int(stats.get("active_vacancies", 0))
        if emp.feed_provider == "company_feeds":
            feed_status = "Live Official Career API"
        elif emp.feed_provider:
            feed_status = f"Live Public API ({emp.feed_provider.title()})"
        elif active_count > 0:
            prov_lbl = ", ".join(stats.get("observed_providers", ())).replace("_", " ").title()
            feed_status = f"Official Portal + Aggregator ({prov_lbl})" if prov_lbl else "Official Career Portal Only"
        else:
            feed_status = "Official Career Portal Only"

        records.append(
            {
                "slug": emp.slug,
                "company_name": emp.company_name,
                "employer_type": emp.employer_type,
                "is_priority": emp.is_priority,
                "domains": emp.domains,
                "brand_color": emp.brand_color,
                "integration_note": emp.integration_note,
                "official_website": emp.official_website,
                "career_portal_url": emp.career_portal_url,
                "feed_provider": emp.feed_provider,
                "board_slug": emp.board_slug,
                "feed_status": feed_status,
                "indian_hubs": tuple(
                    dict.fromkeys([*emp.indian_hubs, *stats.get("observed_cities", ())])
                ),
                "active_vacancies": active_count,
                "last_verified_at": stats.get("last_verified_at"),
                "is_curated_directory": True,
                "logo_available": bool(load_company_logo_data_uri(emp.slug)),
            }
        )

    # Dynamically surface newly discovered employers from retrieved vacancies
    for key_low, stats in sorted(
        live_counts.items(),
        key=lambda kv: (-int(kv[1]["active_vacancies"]), kv[1]["company_name"].casefold()),
    ):
        if key_low in matched_live_keys:
            continue
        records.append(
            {
                "slug": re.sub(r"[^a-z0-9]+", "-", stats["company_name"].lower()).strip("-")[:40] or "employer",
                "company_name": stats["company_name"],
                "employer_type": "Discovered via Live Feed",
                "is_priority": False,
                "domains": ("Software & Technology",),
                "brand_color": "#64748B",
                "integration_note": "Dynamically discovered from live India IT job feeds.",
                "official_website": "",
                "career_portal_url": "",
                "feed_provider": (stats["observed_providers"] or (None,))[0],
                "board_slug": None,
                "feed_status": (
                    f"Retrieved via {', '.join(stats['observed_providers']).replace('_', ' ').title()}"
                ),
                "indian_hubs": stats.get("observed_cities", ()),
                "active_vacancies": int(stats.get("active_vacancies", 0)),
                "last_verified_at": stats.get("last_verified_at"),
                "is_curated_directory": False,
            }
        )

    return records
