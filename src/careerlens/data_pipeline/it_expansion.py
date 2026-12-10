"""CareerLens Modern IT Taxonomy Expansion (ESCO v1.2.1 + O*NET 31.0 + NCO-2015)."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from careerlens.data_pipeline.esco_loader import load_and_validate_esco_snapshot
from careerlens.data_pipeline.validators import (
    ValidatedDatasetBundle,
    validate_and_deduplicate_bundle,
)

VERIFICATION_DATE = "2026-12-04"
V2_DATASET_NAME = "CareerLens Modern IT Taxonomy (ESCO v1.2.1 + O*NET 31.0 + NCO-2015)"
V2_VERSION_TAG = "v2.0.0"

# Skill bucket classification for structured Career Profile rendering
# Buckets: 'language' | 'framework' | 'platform'
_SKILL_BUCKET_MAP: dict[str, str] = {
    # Programming Languages
    "python": "language",
    "python (computer programming)": "language",
    "java": "language",
    "java (computer programming)": "language",
    "javascript": "language",
    "typescript": "language",
    "c": "language",
    "c++": "language",
    "c#": "language",
    "go": "language",
    "rust": "language",
    "kotlin": "language",
    "swift": "language",
    "php": "language",
    "ruby": "language",
    "dart": "language",
    "r": "language",
    "sql": "language",
    "html": "language",
    "css": "language",
    "bash": "language",
    "solidity": "language",
    "sap abap": "language",
    "apex": "language",
    # Frameworks & Libraries
    "react": "framework",
    "angular": "framework",
    "vue.js": "framework",
    "next.js": "framework",
    "tailwind css": "framework",
    "gsap": "framework",
    "three.js": "framework",
    "webgl": "framework",
    "react three fiber": "framework",
    "fastapi": "framework",
    "django": "framework",
    "flask": "framework",
    "spring boot": "framework",
    "express.js": "framework",
    "nestjs": "framework",
    "asp.net core": "framework",
    "graphql": "framework",
    "websockets": "framework",
    "scikit-learn": "framework",
    "tensorflow": "framework",
    "pytorch": "framework",
    "opencv": "framework",
    "hugging face transformers": "framework",
    "pandas": "framework",
    "numpy": "framework",
    "apache spark": "framework",
    "pytest": "framework",
    "junit": "framework",
    "selenium": "framework",
    "playwright": "framework",
    "flutter": "framework",
    "react native": "framework",
    "ros": "framework",
    # Tools, Databases & Platforms
    "postgresql": "platform",
    "mysql": "platform",
    "sqlite": "platform",
    "mongodb": "platform",
    "redis": "platform",
    "elasticsearch": "platform",
    "nosql": "platform",
    "aws": "platform",
    "azure": "platform",
    "google cloud": "platform",
    "docker": "platform",
    "kubernetes": "platform",
    "terraform": "platform",
    "jenkins": "platform",
    "github actions": "platform",
    "linux": "platform",
    "git": "platform",
    "postman": "platform",
    "kafka": "platform",
    "airflow": "platform",
    "vector databases": "platform",
    "power bi": "platform",
    "tableau": "platform",
    "figma": "platform",
    "unity": "platform",
    "unreal engine": "platform",
    "siem": "platform",
    "prometheus": "platform",
    "grafana": "platform",
    "sap": "platform",
    "salesforce": "platform",
    "servicenow": "platform",
}

# Canonical Modern IT Technical Skills (merged cleanly against ESCO; missing ones added once)
# (code_slug, preferred_label, alt_labels, skill_type, description)
_MODERN_SKILLS: tuple[tuple[str, str, list[str], str, str], ...] = (
    # Programming Languages
    ("c", "C", ["C Language", "ANSI C"], "knowledge", "Systems and embedded procedural programming language C."),
    ("go", "Go", ["Golang", "Go Language"], "knowledge", "Statically typed compiled language built for concurrent backend and cloud systems."),
    ("rust", "Rust", ["Rust Language", "Rust Systems Programming"], "knowledge", "Memory-safe systems programming language for performance-critical infrastructure and edge computing."),
    ("kotlin", "Kotlin", ["Kotlin JVM", "Kotlin Android"], "knowledge", "Modern JVM and official Android application development language."),
    ("dart", "Dart", ["Dart Language"], "knowledge", "Client-optimized language powering Flutter cross-platform mobile and web apps."),
    ("html", "HTML", ["HTML5", "HyperText Markup Language"], "knowledge", "Standard semantic markup language for web pages and accessibility."),
    ("bash", "Bash", ["Shell Scripting", "POSIX Shell"], "skill/competence", "Unix/Linux command-line scripting for automation and system operations."),
    ("solidity", "Solidity", ["Smart Contract Development"], "knowledge", "Contract-oriented programming language for Ethereum and EVM smart contracts."),
    # Frontend
    ("react", "React", ["ReactJS", "React.js"], "tool_tech", "Component-based JavaScript/TypeScript library for interactive web user interfaces."),
    ("vue", "Vue.js", ["Vue", "VueJS"], "tool_tech", "Progressive JavaScript framework for reactive web interfaces and SPAs."),
    ("nextjs", "Next.js", ["NextJS", "Next"], "tool_tech", "Full-stack React framework supporting SSR, SSG, routing, and API handlers."),
    ("tailwind", "Tailwind CSS", ["Tailwind", "TailwindCSS"], "tool_tech", "Utility-first CSS framework for rapid responsive UI styling."),
    ("gsap", "GSAP", ["GreenSock Animation Platform"], "tool_tech", "High-performance JavaScript animation library for timelines and scroll-driven UI motion."),
    ("threejs", "Three.js", ["ThreeJS"], "tool_tech", "JavaScript 3D graphics library built over WebGL for browser scenes and visualizations."),
    ("webgl", "WebGL", ["WebGL2", "GLSL Shaders"], "knowledge", "Browser GPU graphics API for hardware-accelerated 2D/3D rendering."),
    ("r3f", "React Three Fiber", ["R3F"], "tool_tech", "Declarative React renderer for Three.js 3D web experiences."),
    # Backend & Architecture
    ("fastapi", "FastAPI", ["Fast API"], "tool_tech", "High-performance Python async web framework with OpenAPI schema generation and Pydantic validation."),
    ("django", "Django", ["Django Framework", "Django REST Framework", "DRF"], "tool_tech", "Batteries-included Python web framework with ORM, auth, and REST API support."),
    ("flask", "Flask", ["Flask Python"], "tool_tech", "Lightweight Python WSGI web microframework for services and APIs."),
    ("spring-boot", "Spring Boot", ["SpringBoot", "Spring Framework"], "tool_tech", "Production-ready Java framework for standalone microservices and enterprise APIs."),
    ("expressjs", "Express.js", ["Express", "ExpressJS"], "tool_tech", "Minimalist Node.js web application and REST API server framework."),
    ("nestjs", "NestJS", ["Nest.js"], "tool_tech", "TypeScript-first progressive Node.js framework with modular dependency injection."),
    ("aspnet-core", "ASP.NET Core", ["ASP.NET", ".NET Core", "DotNet Core"], "tool_tech", "Cross-platform high-performance .NET web and microservice framework in C#."),
    ("nodejs", "Node.js", ["NodeJS", "Node"], "tool_tech", "JavaScript runtime built on V8 for scalable server-side and network applications."),
    ("rest-apis", "REST APIs", ["REST API", "RESTful API", "RESTful Services"], "skill/competence", "Designing and implementing stateless HTTP/JSON application interfaces."),
    ("graphql", "GraphQL", ["GraphQL API"], "tool_tech", "Typed API query language and runtime enabling client-driven data fetching."),
    ("websockets", "WebSockets", ["WebSocket", "Socket.IO"], "knowledge", "Full-duplex real-time communication protocol over persistent TCP connections."),
    ("microservices", "Microservices", ["Microservices Architecture", "Distributed Services"], "knowledge", "Architectural pattern structuring systems as independently deployable bounded services."),
    # Databases & Search
    ("sqlite", "SQLite", ["SQLite3"], "tool_tech", "Self-contained serverless embedded SQL relational database engine."),
    ("mongodb", "MongoDB", ["Mongo"], "tool_tech", "Document-oriented NoSQL database storing flexible JSON-like BSON records."),
    ("redis", "Redis", ["Redis Cache"], "tool_tech", "In-memory data structure store used for caching, queues, and session state."),
    ("elasticsearch", "Elasticsearch", ["Elastic Search", "OpenSearch"], "tool_tech", "Distributed full-text search and analytics engine for logs and document indexing."),
    ("database-design", "Database Design", ["Schema Design", "Data Modeling", "Normalization"], "skill/competence", "Relational and NoSQL schema modeling, indexing strategies, and ACID tradeoffs."),
    # AI & Machine Learning
    ("scikit-learn", "Scikit-learn", ["sklearn", "scikit learn"], "tool_tech", "Python machine learning library for classification, regression, clustering, and pipelines."),
    ("tensorflow", "TensorFlow", ["Tensorflow", "Keras"], "tool_tech", "End-to-end open-source platform for deep learning model training and deployment."),
    ("pytorch", "PyTorch", ["Torch"], "tool_tech", "Dynamic computation-graph deep learning framework widely used for NLP, CV, and LLMs."),
    ("opencv", "OpenCV", ["Open CV", "cv2"], "tool_tech", "Open-source computer vision and image processing library."),
    ("hf-transformers", "Hugging Face Transformers", ["Hugging Face", "Transformers Library"], "tool_tech", "Open-source library of pretrained transformer models for NLP, vision, and audio."),
    ("generative-ai", "Generative AI", ["GenAI", "Gen AI"], "knowledge", "Foundation models and workflows synthesizing text, code, images, and multimodal outputs."),
    ("llms", "LLMs", ["LLM", "Large Language Models"], "knowledge", "Transformer-based language models adapted via prompting, fine-tuning, and tool use."),
    ("prompt-engineering", "Prompt Engineering", ["Prompt Design", "Structured Prompting"], "skill/competence", "Designing reliable system instructions, few-shot examples, and constrained schemas for LLMs."),
    ("rag", "RAG", ["Retrieval-Augmented Generation", "Retrieval Augmented Generation"], "knowledge", "Grounding LLM responses dynamically using external indexed knowledge retrieval."),
    ("embeddings", "Embeddings", ["Vector Embeddings", "Text Embeddings"], "knowledge", "Dense semantic vector representations used for similarity search and clustering."),
    ("vector-databases", "Vector Databases", ["Vector DB", "Pinecone", "ChromaDB", "FAISS", "Qdrant", "pgvector"], "tool_tech", "Specialized storage and ANN indexing engines for high-dimensional embeddings."),
    ("ai-agents", "AI Agents", ["Agentic AI", "LLM Agents", "LangGraph", "LangChain"], "knowledge", "Autonomous or human-in-the-loop LLM systems orchestrating tools, memory, and planning."),
    ("model-evaluation", "Model Evaluation", ["LLM Evaluation", "ML Evaluation", "RAGAS"], "skill/competence", "Quantitative evaluation of ML/LLM accuracy, latency, faithfulness, and drift."),
    ("mlops", "MLOps", ["MLflow", "Model Deployment", "Model Serving"], "skill/competence", "Automating ML training pipelines, model versioning, serving, and drift monitoring."),
    # Cloud & DevOps
    ("aws", "AWS", ["Amazon Web Services"], "tool_tech", "Amazon Web Services cloud compute, storage, serverless, networking, and managed AI platforms."),
    ("azure", "Azure", ["Microsoft Azure"], "tool_tech", "Microsoft Azure cloud infrastructure, identity, Kubernetes, and enterprise platform services."),
    ("gcp", "Google Cloud", ["GCP", "Google Cloud Platform"], "tool_tech", "Google Cloud infrastructure, BigQuery, Cloud Run, GKE, and Vertex AI."),
    ("docker", "Docker", ["Docker Containers", "Containerization"], "tool_tech", "OS-level containerization platform for packaging portable runtime environments."),
    ("kubernetes", "Kubernetes", ["K8s", "Helm"], "tool_tech", "Container orchestration engine automating deployment, scaling, and self-healing."),
    ("terraform", "Terraform", ["Infrastructure as Code", "IaC"], "tool_tech", "Declarative Infrastructure-as-Code tool for provisioning multi-cloud resources."),
    ("jenkins", "Jenkins", ["Jenkins CI"], "tool_tech", "Extensible open-source automation server for continuous integration and delivery."),
    ("github-actions", "GitHub Actions", ["GH Actions"], "tool_tech", "Workflow automation platform integrated into GitHub for CI/CD pipelines."),
    ("linux", "Linux", ["Ubuntu", "RHEL", "Linux Administration"], "tool_tech", "Unix-like operating system kernel and administration environment powering cloud and servers."),
    ("cicd", "CI/CD", ["Continuous Integration", "Continuous Delivery"], "skill/competence", "Automated build, test, security scanning, and release pipelines."),
    ("monitoring", "Monitoring", ["Observability", "Prometheus", "Grafana", "OpenTelemetry"], "skill/competence", "Collecting metrics, logs, and distributed traces to maintain service reliability."),
    ("sre", "Site Reliability Engineering", ["SRE", "SLI/SLO"], "skill/competence", "Applying software engineering to reliability, error budgets, incident management, and capacity."),
    # Cybersecurity
    ("network-security", "Network Security", ["Firewalls", "IDS/IPS", "Zero Trust"], "knowledge", "Securing network perimeters, traffic segmentation, TLS, and intrusion defense."),
    ("secure-coding", "Secure Coding", ["SAST", "Application Security", "AppSec"], "skill/competence", "Preventing injection, auth bypass, and memory/deserialization flaws in code."),
    ("owasp", "OWASP", ["OWASP Top 10", "OWASP ASVS"], "knowledge", "Open Web Application Security Project standards for identifying and fixing web/API flaws."),
    ("vulnerability-assessment", "Vulnerability Assessment", ["Vulnerability Scanning", "Burp Suite", "Nmap"], "skill/competence", "Systematically identifying, classifying, and prioritizing software and host weaknesses."),
    ("cryptography", "Cryptography", ["TLS/SSL", "PKI", "Encryption"], "knowledge", "Symmetric/asymmetric encryption, hashing, key management, and digital signatures."),
    ("identity-management", "Identity Management", ["IAM", "OAuth2", "OIDC", "RBAC"], "knowledge", "Authentication, authorization, SSO, OAuth2/OIDC, and least-privilege access control."),
    ("siem", "SIEM", ["Security Information and Event Management", "Splunk"], "tool_tech", "Centralized security log correlation, alerting, and threat detection."),
    ("incident-response", "Incident Response", ["SOC", "Threat Hunting", "Forensics"], "skill/competence", "Containing, investigating, and recovering from active cybersecurity incidents."),
    # Data Engineering & BI
    ("pandas", "Pandas", ["Python Pandas"], "tool_tech", "Tabular Python data manipulation and analysis library."),
    ("numpy", "NumPy", ["Numerical Python"], "tool_tech", "Vectorized multi-dimensional array and numerical computing library for Python."),
    ("apache-spark", "Apache Spark", ["PySpark", "Spark"], "tool_tech", "Distributed cluster computing engine for large-scale batch and streaming ETL."),
    ("kafka", "Kafka", ["Apache Kafka", "Event Streaming"], "tool_tech", "Distributed event streaming platform for high-throughput real-time data pipelines."),
    ("airflow", "Airflow", ["Apache Airflow", "Workflow Orchestration"], "tool_tech", "Programmatic DAG-based workflow scheduler for data engineering pipelines."),
    ("etl", "ETL", ["ELT", "Data Pipelines", "dbt"], "skill/competence", "Extracting, transforming, validating, and loading analytical datasets reliably."),
    ("data-warehouses", "Data Warehouses", ["Snowflake", "BigQuery", "Redshift"], "knowledge", "Analytical columnar storage architectures supporting BI and historical reporting."),
    ("distributed-processing", "Distributed Processing", ["Distributed Systems", "MapReduce"], "knowledge", "Partitioned parallel data computation, fault tolerance, and consistency tradeoffs."),
    ("power-bi", "Power BI", ["PowerBI"], "tool_tech", "Business intelligence platform for interactive dashboards and DAX modeling."),
    ("tableau", "Tableau", ["Tableau Desktop"], "tool_tech", "Visual analytics software for exploratory business intelligence dashboards."),
    # Testing & QA
    ("pytest", "Pytest", ["py.test"], "tool_tech", "Python testing framework supporting fixtures, parametrization, and plugins."),
    ("junit", "JUnit", ["JUnit 5", "Mockito"], "tool_tech", "Standard Java unit and integration testing framework."),
    ("selenium", "Selenium", ["Selenium WebDriver"], "tool_tech", "Cross-browser automated UI testing framework."),
    ("playwright", "Playwright", ["Playwright Testing"], "tool_tech", "Modern end-to-end browser automation framework with auto-wait and multi-viewport support."),
    ("postman", "Postman", ["API Client", "Swagger"], "tool_tech", "API development and automated contract/collection testing client."),
    ("api-testing", "API Testing", ["REST Testing", "Contract Testing"], "skill/competence", "Verifying HTTP status codes, schemas, auth, and edge cases across endpoints."),
    ("unit-testing", "Unit Testing", ["TDD", "Mocking"], "skill/competence", "Testing isolated functions and classes deterministically before integration."),
    ("integration-testing", "Integration Testing", ["End-to-End Testing", "E2E Testing"], "skill/competence", "Validating end-to-end interactions across services, databases, and queues."),
    ("performance-testing", "Performance Testing", ["Load Testing", "JMeter", "k6", "Locust"], "skill/competence", "Benchmarking latency, throughput, and stability under simulated concurrent load."),
    # Mobile, Creative 3D, Game, IoT, Robotics & Enterprise Platforms
    ("flutter", "Flutter", ["Flutter SDK"], "tool_tech", "Cross-platform UI toolkit building natively compiled mobile, web, and desktop apps."),
    ("react-native", "React Native", ["Expo"], "tool_tech", "Cross-platform framework for building native iOS and Android apps in React/TypeScript."),
    ("figma", "Figma", ["Design Systems", "Prototyping"], "tool_tech", "Collaborative interface design and interactive component prototyping tool."),
    ("git", "Git", ["GitHub", "GitLab", "Version Control"], "tool_tech", "Distributed source version control system for branching, reviews, and history."),
    ("unity", "Unity", ["Unity3D", "Unity Engine"], "tool_tech", "Real-time 3D/2D engine used for games, simulations, and AR/VR applications."),
    ("unreal", "Unreal Engine", ["UE5"], "tool_tech", "High-fidelity real-time 3D engine for AAA games, virtual production, and XR."),
    ("ros", "ROS", ["ROS2", "Robot Operating System"], "tool_tech", "Open-source middleware framework for robotics perception, control, and navigation."),
    ("rtos", "RTOS", ["FreeRTOS", "Embedded Firmware", "MQTT"], "knowledge", "Real-time operating systems and lightweight protocols for IoT/embedded devices."),
    ("sap", "SAP", ["SAP ABAP", "SAP BTP", "S/4HANA"], "tool_tech", "Enterprise ERP platform and ABAP/BTP extension ecosystem."),
    ("salesforce", "Salesforce", ["Salesforce Apex", "Lightning Web Components", "LWC"], "tool_tech", "Enterprise CRM cloud platform with Apex, Flow, and LWC customization."),
    ("servicenow", "ServiceNow", ["ITSM", "ServiceNow Scripting"], "tool_tech", "Enterprise IT service management and workflow automation cloud platform."),
)

# Existing ESCO occupation titles that match canonical O*NET IT occupations (avoid duplicate roles!)
_ONET_TO_EXISTING_ESCO: dict[str, str] = {
    "15-1211.00": "ict system analyst",
    "15-1212.00": "ict security administrator",
    "15-1242.00": "database administrator",
    "15-1244.00": "ict system administrator",
    "15-1252.00": "software developer",
    "15-1253.00": "software tester",
    "15-1254.00": "web developer",
    "15-1255.00": "user interface designer",
    "15-1255.01": "digital games developer",
    "15-1299.09": "ict project manager",
    "15-1232.00": "ict help desk agent",
    "15-2051.00": "data scientist",
}

# Map curated O*NET Workplace Examples -> canonical skill labels in CareerLens
_ONET_EXAMPLE_TO_CANONICAL: dict[str, str] = {
    "python": "Python (computer programming)",
    "java": "Java (computer programming)",
    "javascript": "JavaScript",
    "typescript": "TypeScript",
    "c": "C",
    "c++": "C++",
    "c#": "C#",
    "ruby": "Ruby",
    "php": "PHP",
    "r": "R",
    "swift": "Swift",
    "kotlin": "Kotlin",
    "sql": "SQL",
    "postgresql": "PostgreSQL",
    "mysql": "MySQL",
    "mongodb": "MongoDB",
    "redis": "Redis",
    "nosql": "NoSQL",
    "react": "React",
    "angular": "Angular",
    "vue.js": "Vue.js",
    "node.js": "Node.js",
    "django": "Django",
    "flask": "Flask",
    "spring boot": "Spring Boot",
    "spring framework": "Spring Boot",
    "cascading style sheets css": "CSS",
    "hypertext markup language html": "HTML",
    "docker": "Docker",
    "kubernetes": "Kubernetes",
    "terraform": "Terraform",
    "ansible software": "DevOps",
    "jenkins": "Jenkins",
    "linux": "Linux",
    "bash": "Bash",
    "git": "Git",
    "github": "Git",
    "amazon web services aws software": "AWS",
    "microsoft azure": "Azure",
    "google cloud platform": "Google Cloud",
    "apache spark": "Apache Spark",
    "apache kafka": "Kafka",
    "apache airflow": "Airflow",
    "apache hadoop": "Distributed Processing",
    "pandas": "Pandas",
    "numpy": "NumPy",
    "scikit-learn": "Scikit-learn",
    "tensorflow": "TensorFlow",
    "pytorch": "PyTorch",
    "selenium": "Selenium",
    "junit": "JUnit",
    "tableau": "Tableau",
    "microsoft power bi": "Power BI",
    "atlassian jira": "Agile project management",
    "sap": "SAP",
    "salesforce": "Salesforce",
    "servicenow": "ServiceNow",
    "figma": "Figma",
}

# CareerLens-curated Modern IT Specializations (distinct from ESCO/O*NET official records)
_CURATED_SPECIALIZATIONS: tuple[dict[str, Any], ...] = (
    {
        "occupation_code": "careerlens::frontend-react-nextjs",
        "isco_group": "2513",
        "nco_2015_code": "2513",
        "title": "Frontend React & Next.js Engineer",
        "alt_labels": ["React Developer", "Next.js Engineer", "Frontend Web Engineer"],
        "category_name": "Frontend Development",
        "career_domain": "Frontend & Modern Web Engineering",
        "description": "Builds accessible, responsive client and SSR web applications using React, Next.js, TypeScript, and modern CSS design systems.",
        "essential": ["JavaScript", "TypeScript", "HTML", "CSS", "React", "Next.js", "REST APIs", "Git"],
        "optional": ["Tailwind CSS", "GraphQL", "Playwright", "Unit Testing", "Figma"],
        "entry_competencies": ["Component state and props", "Semantic HTML & responsive CSS", "REST JSON integration", "Git branching workflows"],
        "advanced_competencies": ["SSR/RSC hydration optimization", "Web Core Vitals tuning", "Accessible design systems", "E2E automated UI testing"],
        "prerequisites": ["HTML & CSS fundamentals", "Core JavaScript ES6+"],
        "roadmap": ["JavaScript & TypeScript Foundations", "React Hooks & State Architecture", "Next.js App Router & Data Fetching", "Tailwind CSS & Automated Playwright Tests"],
        "related_careers": ["Full Stack Developer (India IT Track)", "UI/UX Designer", "Vue.js Frontend Developer"],
    },
    {
        "occupation_code": "careerlens::angular-frontend",
        "isco_group": "2513",
        "nco_2015_code": "2513",
        "title": "Angular Frontend Engineer",
        "alt_labels": ["Angular Developer", "Enterprise UI Engineer"],
        "category_name": "Frontend Development",
        "career_domain": "Frontend & Modern Web Engineering",
        "description": "Develops structured enterprise single-page web applications using Angular, TypeScript, RxJS reactive streams, and component testing.",
        "essential": ["TypeScript", "JavaScript", "HTML", "CSS", "Angular", "REST APIs", "Git"],
        "optional": ["Tailwind CSS", "Unit Testing", "Integration Testing", "Playwright", "CI/CD"],
        "entry_competencies": ["Angular components & routing", "TypeScript strict typing", "Reactive forms & HTTP client"],
        "advanced_competencies": ["RxJS state orchestration", "Lazy-loaded module architecture", "Enterprise accessibility compliance"],
        "prerequisites": ["HTML/CSS basics", "TypeScript fundamentals"],
        "roadmap": ["TypeScript Deep Dive", "Angular Standalone Components & Signals", "RxJS & REST Integration", "Testing & Performance Optimization"],
        "related_careers": ["Frontend React & Next.js Engineer", ".NET Full Stack Developer"],
    },
    {
        "occupation_code": "careerlens::vue-frontend",
        "isco_group": "2513",
        "nco_2015_code": "2513",
        "title": "Vue.js Frontend Developer",
        "alt_labels": ["Vue Developer", "Nuxt.js Developer"],
        "category_name": "Frontend Development",
        "career_domain": "Frontend & Modern Web Engineering",
        "description": "Crafts reactive web interfaces and component libraries using Vue.js, TypeScript, Tailwind CSS, and REST/GraphQL APIs.",
        "essential": ["JavaScript", "TypeScript", "HTML", "CSS", "Vue.js", "REST APIs", "Git"],
        "optional": ["Tailwind CSS", "GraphQL", "Playwright", "Figma"],
        "entry_competencies": ["Vue Composition API", "Reactive state & routing", "Responsive CSS layouts"],
        "advanced_competencies": ["SSR optimization", "Component library packaging", "Automated UI regression suites"],
        "prerequisites": ["HTML/CSS fundamentals", "JavaScript ES6+"],
        "roadmap": ["JavaScript & TypeScript", "Vue 3 Composition API", "Tailwind CSS & Pinia State", "Testing & Production Deployment"],
        "related_careers": ["Frontend React & Next.js Engineer", "Web Developers"],
    },
    {
        "occupation_code": "careerlens::creative-3d-web",
        "isco_group": "2513",
        "nco_2015_code": "2513",
        "title": "Creative & 3D Web Developer",
        "alt_labels": ["WebGL Developer", "Three.js Developer", "Creative Technologist"],
        "category_name": "Web Development",
        "career_domain": "Creative & 3D Web Development",
        "description": "Builds interactive 3D browser scenes, motion choreography, and GPU-accelerated web experiences using Three.js, WebGL, React Three Fiber, and GSAP.",
        "essential": ["JavaScript", "TypeScript", "HTML", "CSS", "Three.js", "WebGL", "GSAP"],
        "optional": ["React", "React Three Fiber", "Tailwind CSS", "Figma", "Git"],
        "entry_competencies": ["3D scene/camera/lighting basics", "GSAP scroll & timeline motion", "Responsive canvas sizing"],
        "advanced_competencies": ["Custom GLSL fragment/vertex shaders", "GPU draw-call & geometry optimization", "React Three Fiber declarative scenes"],
        "prerequisites": ["JavaScript & DOM fluency", "Basic linear algebra vectors"],
        "roadmap": ["JavaScript & Canvas Basics", "Three.js Geometries & Materials", "GSAP Motion & React Three Fiber", "WebGL Shader & FPS Optimization"],
        "related_careers": ["Frontend React & Next.js Engineer", "AR / VR & Real-Time 3D Developer"],
    },
    {
        "occupation_code": "careerlens::mern-stack",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": "MERN Stack Developer",
        "alt_labels": ["MongoDB Express React Node Developer", "JavaScript Full Stack Engineer"],
        "category_name": "Full Stack Development",
        "career_domain": "Full Stack & MERN Development",
        "description": "Delivers end-to-end JavaScript/TypeScript applications combining MongoDB, Express.js, React, Node.js, authentication, and cloud deployment.",
        "essential": ["JavaScript", "React", "Node.js", "Express.js", "MongoDB", "REST APIs", "HTML", "CSS", "Git"],
        "optional": ["TypeScript", "Next.js", "Redis", "Docker", "Playwright", "AWS"],
        "entry_competencies": ["React SPA components", "Express REST routes & middleware", "MongoDB schema & CRUD operations"],
        "advanced_competencies": ["JWT/OAuth2 security hardening", "Redis caching & WebSockets", "Dockerized CI/CD deployment"],
        "prerequisites": ["JavaScript ES6+", "HTML & CSS basics"],
        "roadmap": ["JavaScript & Git", "React Frontend UI", "Node.js, Express.js & MongoDB APIs", "Docker, Testing & Cloud Hosting"],
        "related_careers": ["Full Stack Developer (India IT Track)", "Node.js & NestJS Backend Engineer"],
    },
    {
        "occupation_code": "careerlens::dotnet-fullstack",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": ".NET Full Stack Developer",
        "alt_labels": ["C# ASP.NET Core Developer", ".NET Engineer"],
        "category_name": "Full Stack Development",
        "career_domain": ".NET Full Stack Engineering",
        "description": "Develops enterprise web applications and APIs with C#, ASP.NET Core, SQL databases, and modern frontend frameworks on Azure or containers.",
        "essential": ["C#", "ASP.NET Core", "SQL", "REST APIs", "HTML", "CSS", "JavaScript", "Git"],
        "optional": ["TypeScript", "Angular", "React", "PostgreSQL", "Docker", "Azure", "Microservices"],
        "entry_competencies": ["C# OOP & LINQ", "ASP.NET Core Web API controllers", "SQL relational querying"],
        "advanced_competencies": ["Clean Architecture & CQRS", "Cloud deployment on Azure/Docker", "Automated integration testing"],
        "prerequisites": ["Object-oriented programming", "Relational database basics"],
        "roadmap": ["C# & OOP Mastery", "ASP.NET Core & Entity Framework SQL", "Frontend TypeScript Integration", "Azure, Docker & CI/CD"],
        "related_careers": ["Software Developers", "Backend Developer (India IT Track)"],
    },
    {
        "occupation_code": "careerlens::python-fastapi-django-backend",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": "Python FastAPI & Django Backend Engineer",
        "alt_labels": ["Python API Engineer", "FastAPI Developer", "Django Backend Developer"],
        "category_name": "Backend Development",
        "career_domain": "Python & Backend API Engineering",
        "description": "Architects high-throughput Python web backends, async APIs, relational persistence layers, and tested microservices with FastAPI, Django, and PostgreSQL.",
        "essential": ["Python (computer programming)", "FastAPI", "Django", "SQL", "PostgreSQL", "REST APIs", "Pytest", "Git"],
        "optional": ["Flask", "Redis", "Docker", "Kubernetes", "AWS", "CI/CD", "Microservices", "Secure Coding"],
        "entry_competencies": ["FastAPI/Django route & schema design", "PostgreSQL CRUD & migrations", "Pytest unit & API testing"],
        "advanced_competencies": ["Async concurrency & Redis caching", "Database indexing & query plans", "Containerized cloud observability"],
        "prerequisites": ["Python programming & OOP", "SQL fundamentals"],
        "roadmap": ["Python & SQL Core", "FastAPI & Django REST Services", "PostgreSQL, Redis & Pytest", "Docker, AWS & CI/CD"],
        "related_careers": ["Python Developer (India IT Track)", "Backend Developer (India IT Track)"],
    },
    {
        "occupation_code": "careerlens::nodejs-nestjs-backend",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": "Node.js & NestJS Backend Engineer",
        "alt_labels": ["TypeScript Backend Engineer", "Node.js API Developer"],
        "category_name": "Backend Development",
        "career_domain": "Node.js & Backend Engineering",
        "description": "Builds scalable event-driven and API backends in TypeScript using Node.js, NestJS, Express.js, PostgreSQL, Redis, and Docker.",
        "essential": ["TypeScript", "JavaScript", "Node.js", "NestJS", "Express.js", "REST APIs", "PostgreSQL", "Git"],
        "optional": ["MongoDB", "Redis", "GraphQL", "WebSockets", "Docker", "Microservices", "Unit Testing"],
        "entry_competencies": ["Async/await event loop mastery", "NestJS/Express API controllers", "SQL & NoSQL persistence"],
        "advanced_competencies": ["Distributed queues & WebSockets", "GraphQL federation", "Containerized microservices testing"],
        "prerequisites": ["JavaScript/TypeScript fluency", "HTTP & database fundamentals"],
        "roadmap": ["TypeScript & Node.js Runtime", "Express.js & NestJS Modules", "PostgreSQL, MongoDB & Redis", "Microservices, Docker & Testing"],
        "related_careers": ["MERN Stack Developer", "Backend Developer (India IT Track)"],
    },
    {
        "occupation_code": "careerlens::java-spring-microservices",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": "Java Spring Boot Microservices Engineer",
        "alt_labels": ["Java Microservices Developer", "Spring Cloud Engineer"],
        "category_name": "Java Development",
        "career_domain": "Enterprise Java & Microservices",
        "description": "Builds resilient JVM backend systems and distributed microservices using Java, Spring Boot, PostgreSQL/MySQL, Kafka, Docker, and JUnit.",
        "essential": ["Java (computer programming)", "Spring Boot", "SQL", "REST APIs", "Microservices", "JUnit", "Git"],
        "optional": ["PostgreSQL", "MySQL", "Kafka", "Redis", "Docker", "Kubernetes", "CI/CD", "AWS"],
        "entry_competencies": ["Java OOP & Collections", "Spring Boot REST APIs & JPA", "JUnit/Mockito unit tests"],
        "advanced_competencies": ["Event-driven Kafka messaging", "Distributed tracing & resilience", "Kubernetes service deployment"],
        "prerequisites": ["Core Java OOP", "Relational SQL basics"],
        "roadmap": ["Core Java & Design Patterns", "Spring Boot, JPA & REST APIs", "JUnit Testing & Database Tuning", "Kafka, Docker & Kubernetes"],
        "related_careers": ["Java Developer (India IT Track)", "Backend Developer (India IT Track)"],
    },
    {
        "occupation_code": "careerlens::golang-backend",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": "Go (Golang) Backend Systems Engineer",
        "alt_labels": ["Golang Developer", "Cloud Native Backend Engineer"],
        "category_name": "Backend Development",
        "career_domain": "Go & Distributed Systems",
        "description": "Engineers low-latency concurrent APIs, CLIs, and distributed cloud infrastructure services in Go with PostgreSQL, Redis, Docker, and Kubernetes.",
        "essential": ["Go", "SQL", "PostgreSQL", "REST APIs", "Microservices", "Docker", "Linux", "Git"],
        "optional": ["Kubernetes", "Redis", "Kafka", "GraphQL", "Monitoring", "CI/CD", "Unit Testing"],
        "entry_competencies": ["Goroutines & channels concurrency", "Idiomatic Go HTTP services", "SQL & containerized builds"],
        "advanced_competencies": ["High-throughput gRPC/Kafka pipelines", "Memory/goroutine profiling", "Kubernetes operators & telemetry"],
        "prerequisites": ["Systems programming basics", "Networking & HTTP fundamentals"],
        "roadmap": ["Go Syntax & Concurrency Primitives", "HTTP/REST Services & PostgreSQL", "Testing, Profiling & Docker", "Kubernetes & Distributed Observability"],
        "related_careers": ["Backend Developer (India IT Track)", "Platform Engineer (Kubernetes & IDP)"],
    },
    {
        "occupation_code": "careerlens::genai-llm-engineer",
        "isco_group": "2511",
        "nco_2015_code": "2511",
        "title": "Generative AI & LLM Engineer",
        "alt_labels": ["LLM Engineer", "GenAI Engineer", "RAG Engineer"],
        "category_name": "Artificial Intelligence",
        "career_domain": "Generative AI & LLM Engineering",
        "description": "Designs production LLM applications, Retrieval-Augmented Generation (RAG) pipelines, embedding search, AI agent workflows, and rigorous evaluation harnesses.",
        "essential": ["Python (computer programming)", "Generative AI", "LLMs", "RAG", "Embeddings", "Vector Databases", "Prompt Engineering", "FastAPI"],
        "optional": ["PyTorch", "Hugging Face Transformers", "AI Agents", "Model Evaluation", "Docker", "SQL", "PostgreSQL"],
        "entry_competencies": ["Structured LLM API integration", "Document chunking & embeddings", "Vector retrieval & prompt safety"],
        "advanced_competencies": ["Hybrid retrieval & reranking", "Fine-tuning & LoRA adaptation", "Automated RAG evaluation & latency optimization"],
        "prerequisites": ["Python fluency", "API & vector math fundamentals"],
        "roadmap": ["Python & Async APIs", "LLM Prompting & Structured Outputs", "Embeddings, Vector DBs & RAG", "AI Agents & Quantitative Model Evaluation"],
        "related_careers": ["Prompt & AI Agent Engineer", "NLP Engineer", "Machine Learning Engineer (India IT Track)"],
    },
    {
        "occupation_code": "careerlens::prompt-ai-agent-engineer",
        "isco_group": "2511",
        "nco_2015_code": "2511",
        "title": "Prompt & AI Agent Engineer",
        "alt_labels": ["AI Agent Developer", "Agentic Workflow Engineer", "Applied Prompt Engineer"],
        "category_name": "Artificial Intelligence",
        "career_domain": "Prompt Engineering & AI Agents",
        "description": "Builds reliable multi-step AI agent workflows, tool-calling interfaces, structured prompt templates, and automated output guardrails.",
        "essential": ["Python (computer programming)", "Prompt Engineering", "LLMs", "AI Agents", "Generative AI", "Model Evaluation", "REST APIs"],
        "optional": ["RAG", "Embeddings", "Vector Databases", "FastAPI", "TypeScript", "Pytest"],
        "entry_competencies": ["System/few-shot prompt engineering", "Tool/function calling schemas", "Output validation & retries"],
        "advanced_competencies": ["Multi-agent state orchestration", "Adversarial prompt-injection defense", "Benchmark evaluation suites"],
        "prerequisites": ["Python or TypeScript APIs", "JSON schema design"],
        "roadmap": ["Structured Prompting & Schemas", "Tool-Use & Stateful Agent Graphs", "RAG Context Grounding", "Evaluation Harnesses & Guardrails"],
        "related_careers": ["Generative AI & LLM Engineer", "Artificial Intelligence Engineer"],
    },
    {
        "occupation_code": "careerlens::nlp-engineer",
        "isco_group": "2511",
        "nco_2015_code": "2511",
        "title": "NLP Engineer",
        "alt_labels": ["Natural Language Processing Engineer", "Computational Linguist Engineer"],
        "category_name": "Artificial Intelligence",
        "career_domain": "Natural Language Processing",
        "description": "Develops text classification, named-entity extraction, semantic search, and transformer language models using Python, PyTorch, Hugging Face, and NLP evaluation.",
        "essential": ["Python (computer programming)", "natural language processing", "PyTorch", "Hugging Face Transformers", "Scikit-learn", "Embeddings"],
        "optional": ["LLMs", "RAG", "Vector Databases", "Model Evaluation", "Pandas", "Docker", "FastAPI"],
        "entry_competencies": ["Text preprocessing & tokenization", "TF-IDF & classical NLP baselines", "Transformer fine-tuning"],
        "advanced_competencies": ["Sequence labeling & entity linking", "Cross-lingual semantic retrieval", "Low-latency transformer quantization"],
        "prerequisites": ["Python & linear algebra", "Machine learning fundamentals"],
        "roadmap": ["Text Processing & Classical NLP", "PyTorch & Transformer Architectures", "Hugging Face Fine-Tuning", "Semantic Search & Serving APIs"],
        "related_careers": ["Generative AI & LLM Engineer", "Computer Vision Engineer"],
    },
    {
        "occupation_code": "careerlens::mlops-engineer",
        "isco_group": "2511",
        "nco_2015_code": "2511",
        "title": "MLOps Engineer",
        "alt_labels": ["ML Platform Engineer", "Machine Learning Infrastructure Engineer"],
        "category_name": "Machine Learning",
        "career_domain": "MLOps & Model Deployment",
        "description": "Automates reproducible ML training pipelines, model registries, GPU/CPU inference serving, and production drift monitoring across cloud platforms.",
        "essential": ["Python (computer programming)", "MLOps", "Docker", "Kubernetes", "CI/CD", "Linux", "AWS", "Pytest"],
        "optional": ["PyTorch", "TensorFlow", "Terraform", "Airflow", "Monitoring", "Model Evaluation", "FastAPI", "Git"],
        "entry_competencies": ["Model packaging in Docker", "CI/CD for training & tests", "Experiment & artifact tracking"],
        "advanced_competencies": ["Kubernetes autoscaled GPU inference", "Feature stores & data drift alerts", "Automated canary model rollouts"],
        "prerequisites": ["Python & ML workflow basics", "Docker & Linux fundamentals"],
        "roadmap": ["Python & Containerization", "CI/CD & Experiment Tracking", "Kubernetes Model Serving", "Observability & Automated Retraining"],
        "related_careers": ["Machine Learning Engineer (India IT Track)", "Platform Engineer (Kubernetes & IDP)"],
    },
    {
        "occupation_code": "careerlens::deep-learning-engineer",
        "isco_group": "2511",
        "nco_2015_code": "2511",
        "title": "Deep Learning & Applied ML Engineer",
        "alt_labels": ["Deep Learning Engineer", "Neural Network Engineer"],
        "category_name": "Machine Learning",
        "career_domain": "Deep Learning & Applied ML",
        "description": "Designs, trains, optimizes, and evaluates neural network architectures for vision, language, and predictive systems using PyTorch, TensorFlow, and Python.",
        "essential": ["Python (computer programming)", "deep learning", "machine learning", "PyTorch", "TensorFlow", "NumPy", "Model Evaluation"],
        "optional": ["Scikit-learn", "OpenCV", "computer vision", "Hugging Face Transformers", "MLOps", "Docker", "SQL"],
        "entry_competencies": ["Feedforward, CNN & Transformer basics", "Loss/optimizer diagnostics", "Train/val/test split discipline"],
        "advanced_competencies": ["Mixed-precision distributed training", "Quantization & ONNX export", "Error-slice ablation analysis"],
        "prerequisites": ["Linear algebra, calculus & probability", "Python & NumPy"],
        "roadmap": ["Math & Classical Scikit-learn", "PyTorch Autograd & CNN/RNNs", "Transformers & Domain Specialization", "Quantization, Evaluation & Serving"],
        "related_careers": ["Machine Learning Engineer (India IT Track)", "Computer Vision Engineer"],
    },
    {
        "occupation_code": "careerlens::big-data-engineer",
        "isco_group": "2521",
        "nco_2015_code": "2521",
        "title": "Big Data & Streaming Data Engineer",
        "alt_labels": ["ETL Data Engineer", "PySpark Data Engineer", "Streaming Data Engineer"],
        "category_name": "Data Science",
        "career_domain": "Data Engineering",
        "description": "Builds fault-tolerant batch and real-time data pipelines, lakehouses, and analytical warehouses using Python, SQL, Apache Spark, Kafka, and Airflow.",
        "essential": ["Python (computer programming)", "SQL", "Apache Spark", "Kafka", "Airflow", "ETL", "Data Warehouses", "Database Design"],
        "optional": ["PostgreSQL", "Pandas", "Distributed Processing", "AWS", "Google Cloud", "Docker", "Linux", "Git"],
        "entry_competencies": ["SQL analytics & window functions", "Airflow DAG scheduling", "PySpark dataframe transformations"],
        "advanced_competencies": ["Kafka exactly-once stream processing", "Partitioning & shuffle optimization", "Data quality contracts & lineage"],
        "prerequisites": ["SQL & Python proficiency", "Relational schema basics"],
        "roadmap": ["Advanced SQL & Data Modeling", "Python ETL & Airflow Orchestration", "Distributed PySpark & Cloud Warehouses", "Kafka Event Streaming & Governance"],
        "related_careers": ["Data Engineer", "Data Warehousing Specialists"],
    },
    {
        "occupation_code": "careerlens::bi-analytics-engineer",
        "isco_group": "2511",
        "nco_2015_code": "2511",
        "title": "Business Intelligence & Analytics Engineer",
        "alt_labels": ["BI Developer", "Analytics Engineer", "Reporting Analyst"],
        "category_name": "Data Analytics",
        "career_domain": "Business Intelligence & Data Analytics",
        "description": "Transforms raw operational records into governed analytical models and executive dashboards using SQL, Python, Power BI, Tableau, and ETL workflows.",
        "essential": ["SQL", "Python (computer programming)", "Pandas", "Power BI", "Tableau", "ETL", "Data Warehouses"],
        "optional": ["PostgreSQL", "MySQL", "Database Design", "Airflow", "Google Cloud", "Git"],
        "entry_competencies": ["Complex SQL joins & CTEs", "Clean KPI metric definitions", "Interactive dashboard design"],
        "advanced_competencies": ["Star/snowflake dimensional modeling", "Incremental dbt/ETL pipelines", "Row-level BI security"],
        "prerequisites": ["Spreadsheet & SQL basics", "Descriptive statistics"],
        "roadmap": ["SQL Querying & Window Functions", "Pandas Exploratory Analysis", "Dimensional Warehousing & ETL", "Power BI / Tableau Storytelling"],
        "related_careers": ["Data Analyst", "Business Intelligence Analysts"],
    },
    {
        "occupation_code": "careerlens::site-reliability-engineer",
        "isco_group": "2522",
        "nco_2015_code": "2522",
        "title": "Site Reliability Engineer (SRE)",
        "alt_labels": ["SRE", "Production Reliability Engineer"],
        "category_name": "DevOps",
        "career_domain": "DevOps & Site Reliability Engineering",
        "description": "Maintains high availability, automated incident response, SLI/SLO budgets, observability stacks, and resilient Kubernetes/cloud infrastructure.",
        "essential": ["Linux", "Site Reliability Engineering", "Kubernetes", "Docker", "Monitoring", "CI/CD", "Python (computer programming)", "Bash"],
        "optional": ["Go", "Terraform", "AWS", "GitHub Actions", "Incident Response", "Network Security", "Git"],
        "entry_competencies": ["Linux process & network triage", "Container & Kubernetes health checks", "Metrics dashboards & alerting"],
        "advanced_competencies": ["SLI/SLO error-budget engineering", "Distributed tracing & chaos testing", "Automated post-incident remediation"],
        "prerequisites": ["Linux & networking basics", "Scripting in Python or Bash"],
        "roadmap": ["Linux, Networking & Scripting", "Docker & Kubernetes Operations", "Prometheus/Grafana Observability", "SLOs, Terraform & Incident Automation"],
        "related_careers": ["DevOps", "Platform Engineer (Kubernetes & IDP)"],
    },
    {
        "occupation_code": "careerlens::platform-engineer",
        "isco_group": "2522",
        "nco_2015_code": "2522",
        "title": "Platform Engineer",
        "alt_labels": ["Internal Developer Platform Engineer", "Kubernetes Platform Engineer"],
        "category_name": "DevOps",
        "career_domain": "Platform Engineering",
        "description": "Builds golden-path CI/CD pipelines, Infrastructure-as-Code modules, and self-service Kubernetes developer platforms across cloud environments.",
        "essential": ["Kubernetes", "Docker", "Terraform", "CI/CD", "GitHub Actions", "Linux", "AWS", "Git"],
        "optional": ["Go", "Python (computer programming)", "Jenkins", "Azure", "Google Cloud", "Monitoring", "Identity Management"],
        "entry_competencies": ["Reusable Terraform modules", "GitHub Actions / Jenkins pipelines", "Kubernetes manifests & Helm"],
        "advanced_competencies": ["GitOps multi-cluster provisioning", "Self-service developer portals", "Policy-as-code & RBAC automation"],
        "prerequisites": ["Git, Linux & Docker basics", "Cloud account fundamentals"],
        "roadmap": ["Linux, Git & Docker", "CI/CD Automation (GitHub Actions/Jenkins)", "Terraform IaC & Cloud Foundations", "Kubernetes Platforms & GitOps"],
        "related_careers": ["Site Reliability Engineer (SRE)", "Cloud Architect"],
    },
    {
        "occupation_code": "careerlens::aws-cloud-engineer",
        "isco_group": "2523",
        "nco_2015_code": "2523",
        "title": "AWS Cloud Solutions Engineer",
        "alt_labels": ["AWS Cloud Engineer", "AWS DevOps Engineer"],
        "category_name": "Cloud Computing",
        "career_domain": "Cloud Computing (AWS)",
        "description": "Architects and secures scalable workloads on Amazon Web Services using VPC networking, IAM, containers, serverless services, and Terraform.",
        "essential": ["AWS", "Linux", "Docker", "Terraform", "Identity Management", "Network Security", "CI/CD"],
        "optional": ["Kubernetes", "Python (computer programming)", "PostgreSQL", "Monitoring", "GitHub Actions", "Git"],
        "entry_competencies": ["EC2, S3, RDS & VPC setup", "IAM least-privilege roles", "Terraform state management"],
        "advanced_competencies": ["Multi-AZ high availability", "Serverless event architectures", "FinOps cost & security auditing"],
        "prerequisites": ["Networking & Linux basics", "Basic scripting"],
        "roadmap": ["Cloud & Networking Foundations", "AWS Core Compute, Storage & IAM", "Containers & Terraform IaC", "Security, Monitoring & Cost Governance"],
        "related_careers": ["Cloud Engineer", "Cloud Security & IAM Engineer"],
    },
    {
        "occupation_code": "careerlens::azure-cloud-engineer",
        "isco_group": "2523",
        "nco_2015_code": "2523",
        "title": "Microsoft Azure Cloud Engineer",
        "alt_labels": ["Azure Administrator", "Azure Solutions Engineer"],
        "category_name": "Cloud Computing",
        "career_domain": "Cloud Computing (Azure)",
        "description": "Deploys, governs, and automates enterprise cloud infrastructure, AKS clusters, identity policies, and .NET/Python workloads on Microsoft Azure.",
        "essential": ["Azure", "Linux", "Docker", "Terraform", "Identity Management", "CI/CD", "Network Security"],
        "optional": ["Kubernetes", "C#", "ASP.NET Core", "Monitoring", "Git", "SQL"],
        "entry_competencies": ["Azure VNets, App Service & Storage", "Entra ID / RBAC policies", "IaC provisioning workflows"],
        "advanced_competencies": ["AKS cluster networking & security", "Hybrid cloud governance", "Automated disaster recovery"],
        "prerequisites": ["Operating system & networking basics", "Identity concepts"],
        "roadmap": ["Azure Core Compute & Storage", "Networking & Identity Management", "Terraform & CI/CD Pipelines", "AKS & Cloud Monitoring"],
        "related_careers": ["Cloud Engineer", ".NET Full Stack Developer"],
    },
    {
        "occupation_code": "careerlens::gcp-cloud-engineer",
        "isco_group": "2523",
        "nco_2015_code": "2523",
        "title": "Google Cloud (GCP) Engineer",
        "alt_labels": ["GCP Cloud Engineer", "GCP Data & Infrastructure Engineer"],
        "category_name": "Cloud Computing",
        "career_domain": "Cloud Computing (GCP)",
        "description": "Operates cloud-native applications, GKE Kubernetes clusters, serverless Cloud Run services, and analytical data platforms on Google Cloud.",
        "essential": ["Google Cloud", "Kubernetes", "Docker", "Linux", "Terraform", "CI/CD", "Identity Management"],
        "optional": ["Python (computer programming)", "Data Warehouses", "Monitoring", "Network Security", "Git"],
        "entry_competencies": ["GCE, Cloud Run & GCS basics", "GCP IAM & VPC firewall rules", "Container deployment workflows"],
        "advanced_competencies": ["GKE Autopilot & service mesh", "BigQuery data governance", "Multi-region reliability engineering"],
        "prerequisites": ["Linux & Docker basics", "Cloud networking fundamentals"],
        "roadmap": ["GCP Compute & IAM Core", "Docker & Cloud Run Services", "Terraform & GKE Orchestration", "Logging, Security & Data Integration"],
        "related_careers": ["Cloud Engineer", "Big Data & Streaming Data Engineer"],
    },
    {
        "occupation_code": "careerlens::appsec-engineer",
        "isco_group": "2529",
        "nco_2015_code": "2529",
        "title": "Application Security (AppSec) Engineer",
        "alt_labels": ["Product Security Engineer", "DevSecOps Engineer"],
        "category_name": "Cybersecurity",
        "career_domain": "Application Security",
        "description": "Secures web, API, and cloud software through threat modeling, OWASP verification, SAST/DAST CI integration, secure code reviews, and cryptography.",
        "essential": ["Secure Coding", "OWASP", "Vulnerability Assessment", "Identity Management", "Cryptography", "REST APIs", "CI/CD"],
        "optional": ["Python (computer programming)", "JavaScript", "Docker", "Kubernetes", "Linux", "API Testing", "Git"],
        "entry_competencies": ["OWASP Top 10 exploit remediation", "AuthN/AuthZ review (JWT/OAuth2)", "SAST/dependency scanning"],
        "advanced_competencies": ["STRIDE threat modeling", "Automated CI security gates", "Container & supply-chain hardening"],
        "prerequisites": ["Web HTTP & backend basics", "Reading source code in 1+ language"],
        "roadmap": ["Web Protocols & OWASP Top 10", "Secure Coding & Cryptography", "Static/Dynamic Security Scanning", "DevSecOps CI Gates & Threat Modeling"],
        "related_careers": ["Penetration Testers", "Information Security Engineers"],
    },
    {
        "occupation_code": "careerlens::soc-analyst",
        "isco_group": "2529",
        "nco_2015_code": "2529",
        "title": "SOC Analyst & Incident Responder",
        "alt_labels": ["Security Operations Analyst", "Blue Team Analyst", "Cyber Defense Analyst"],
        "category_name": "Cybersecurity",
        "career_domain": "Cybersecurity Operations & Incident Response",
        "description": "Monitors enterprise telemetry, triages security alerts in SIEM platforms, investigates network intrusions, and coordinates incident containment.",
        "essential": ["SIEM", "Incident Response", "Network Security", "Vulnerability Assessment", "Linux", "Bash"],
        "optional": ["Python (computer programming)", "Cryptography", "Identity Management", "Monitoring", "AWS"],
        "entry_competencies": ["SIEM log querying & correlation", "TCP/IP & DNS packet analysis", "Phishing & malware alert triage"],
        "advanced_competencies": ["Detection rule engineering", "Endpoint & memory forensics", "Threat hunting playbooks"],
        "prerequisites": ["TCP/IP networking basics", "Windows & Linux OS fundamentals"],
        "roadmap": ["Networking & OS Internals", "SIEM Log Analysis & Detection", "Vulnerability & Threat Triage", "Incident Containment & Playbooks"],
        "related_careers": ["Cyber Incident Responder", "Digital Forensics Analysts"],
    },
    {
        "occupation_code": "careerlens::cloud-security-iam",
        "isco_group": "2529",
        "nco_2015_code": "2529",
        "title": "Cloud Security & IAM Engineer",
        "alt_labels": ["Cloud Security Architect", "IAM Security Engineer"],
        "category_name": "Cybersecurity",
        "career_domain": "Cloud Security & Identity Management",
        "description": "Implements zero-trust cloud security architectures, least-privilege IAM/SSO governance, KMS encryption, and compliance automation across AWS/Azure/GCP.",
        "essential": ["Identity Management", "Network Security", "Cryptography", "AWS", "Terraform", "Linux"],
        "optional": ["Azure", "Google Cloud", "Kubernetes", "SIEM", "Vulnerability Assessment", "Secure Coding"],
        "entry_competencies": ["IAM policies & OAuth2/OIDC", "VPC segmentation & security groups", "Cloud audit logging"],
        "advanced_competencies": ["Zero-trust workload identity", "CSPM & policy-as-code remediation", "Cross-account KMS governance"],
        "prerequisites": ["Cloud compute/network basics", "Security fundamentals"],
        "roadmap": ["Identity, SSO & Cryptography", "AWS/Azure Security Controls", "Terraform Security Baselines", "SIEM Auditing & Zero-Trust Design"],
        "related_careers": ["Cloud Identity Manager", "Information Security Engineers"],
    },
    {
        "occupation_code": "careerlens::android-kotlin",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": "Android Developer (Kotlin)",
        "alt_labels": ["Kotlin Android Engineer", "Mobile Android Developer"],
        "category_name": "Software Development",
        "career_domain": "Mobile Development",
        "description": "Designs and builds native Android mobile apps in Kotlin using Jetpack architectures, local SQLite persistence, REST APIs, and automated UI/unit tests.",
        "essential": ["Kotlin", "Java (computer programming)", "REST APIs", "SQLite", "Git", "Unit Testing"],
        "optional": ["GraphQL", "CI/CD", "Figma", "Integration Testing", "Secure Coding"],
        "entry_competencies": ["Kotlin coroutines & Jetpack UI", "Offline SQLite/Room caching", "REST API integration"],
        "advanced_competencies": ["MVVM/Clean modularization", "Battery/memory profiling", "Play Store release automation"],
        "prerequisites": ["Object-oriented programming", "HTTP/JSON fundamentals"],
        "roadmap": ["Kotlin Language & OOP", "Android Lifecycle & Compose UI", "Networking & Room SQLite", "Testing, Profiling & Release"],
        "related_careers": ["Cross-Platform Mobile Developer (Flutter & React Native)", "iOS Developer (Swift)"],
    },
    {
        "occupation_code": "careerlens::ios-swift",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": "iOS Developer (Swift)",
        "alt_labels": ["Swift Mobile Engineer", "Apple iOS Application Developer"],
        "category_name": "Software Development",
        "career_domain": "Mobile Development",
        "description": "Builds native iOS applications using Swift, declarative UI frameworks, local data storage, REST APIs, and Xcode testing workflows.",
        "essential": ["Swift", "REST APIs", "SQLite", "Git", "Unit Testing"],
        "optional": ["GraphQL", "CI/CD", "Figma", "Secure Coding", "Integration Testing"],
        "entry_competencies": ["Swift optionals & concurrency", "SwiftUI/UIKit navigation", "URLSession JSON decoding"],
        "advanced_competencies": ["CoreData & offline sync", "Instruments memory leak profiling", "TestFlight & CI automation"],
        "prerequisites": ["Programming & OOP fundamentals", "REST/JSON basics"],
        "roadmap": ["Swift Syntax & Protocols", "SwiftUI & State Management", "Local Storage & Networking", "Unit/UI Testing & App Store Readiness"],
        "related_careers": ["Android Developer (Kotlin)", "Cross-Platform Mobile Developer (Flutter & React Native)"],
    },
    {
        "occupation_code": "careerlens::cross-platform-mobile",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": "Cross-Platform Mobile Developer (Flutter & React Native)",
        "alt_labels": ["Flutter Developer", "React Native Developer", "Mobile App Engineer"],
        "category_name": "Software Development",
        "career_domain": "Mobile Development",
        "description": "Delivers shared-codebase iOS and Android apps with native performance using Flutter (Dart) or React Native (TypeScript), local storage, and APIs.",
        "essential": ["Dart", "Flutter", "TypeScript", "React Native", "REST APIs", "Git"],
        "optional": ["React", "SQLite", "GraphQL", "Figma", "Unit Testing", "CI/CD"],
        "entry_competencies": ["Responsive cross-platform layouts", "State management & navigation", "API consumption & auth tokens"],
        "advanced_competencies": ["Native platform channels/bridges", "60fps animation tuning", "Automated mobile CI builds"],
        "prerequisites": ["Dart or JavaScript/TypeScript basics", "REST API fundamentals"],
        "roadmap": ["Dart / TypeScript Core", "Flutter Widgets or React Native UI", "State, Offline Storage & Auth", "Native Bridges & Store Deployment"],
        "related_careers": ["Android Developer (Kotlin)", "Frontend React & Next.js Engineer"],
    },
    {
        "occupation_code": "careerlens::automation-qa-sdet",
        "isco_group": "2519",
        "nco_2015_code": "2519",
        "title": "Automation QA & SDET Engineer",
        "alt_labels": ["SDET", "Test Automation Engineer", "QA Automation Specialist"],
        "category_name": "Software Testing and QA",
        "career_domain": "Software Testing & QA Automation",
        "description": "Engineers reliable end-to-end browser, API, and integration test frameworks integrated into CI/CD pipelines using Playwright, Selenium, Pytest/JUnit, and Postman.",
        "essential": ["Playwright", "Selenium", "Pytest", "API Testing", "Postman", "Unit Testing", "Integration Testing", "CI/CD", "Git"],
        "optional": ["Python (computer programming)", "Java (computer programming)", "JavaScript", "TypeScript", "JUnit", "SQL", "Docker", "GitHub Actions"],
        "entry_competencies": ["Page Object Model UI tests", "Automated REST API assertions", "Defect reproduction & bug reports"],
        "advanced_competencies": ["Flake-free parallel CI test grids", "Contract & database state testing", "Test coverage & quality gates"],
        "prerequisites": ["Python, Java, or JS basics", "HTTP & HTML DOM basics"],
        "roadmap": ["Programming & Test Design Fundamentals", "Pytest / JUnit & Postman API Testing", "Playwright & Selenium UI Automation", "GitHub Actions CI & Flake Prevention"],
        "related_careers": ["Software Quality Assurance Analysts and Testers", "Performance & API QA Engineer"],
    },
    {
        "occupation_code": "careerlens::performance-api-qa",
        "isco_group": "2519",
        "nco_2015_code": "2519",
        "title": "Performance & API QA Engineer",
        "alt_labels": ["Load Testing Engineer", "API Quality Engineer"],
        "category_name": "Software Testing and QA",
        "career_domain": "Performance & API Quality Engineering",
        "description": "Validates distributed system throughput, p95/p99 latency, and API reliability using performance testing tools, Postman, SQL diagnostics, and monitoring.",
        "essential": ["Performance Testing", "API Testing", "Postman", "Integration Testing", "SQL", "Monitoring", "CI/CD"],
        "optional": ["Python (computer programming)", "JavaScript", "Docker", "Linux", "PostgreSQL", "Git"],
        "entry_competencies": ["Load & stress test scripting", "API contract verification", "Latency percentile reporting"],
        "advanced_competencies": ["Bottleneck isolation across DB/API", "Soak & spike regression pipelines", "Telemetry-correlated load analysis"],
        "prerequisites": ["HTTP API & SQL basics", "Core testing principles"],
        "roadmap": ["HTTP/REST & API Testing", "Load Test Modeling & Baselines", "Monitoring & Database Profiling", "CI Performance Regression Gates"],
        "related_careers": ["Automation QA & SDET Engineer", "Site Reliability Engineer (SRE)"],
    },
    {
        "occupation_code": "careerlens::product-ui-ux-designer",
        "isco_group": "2166",
        "nco_2015_code": "2166",
        "title": "Product UI/UX Designer",
        "alt_labels": ["UX/UI Designer", "Product Designer", "Design Systems Designer"],
        "category_name": "UI/UX Design",
        "career_domain": "UI/UX & Product Design",
        "description": "Conducts user research, designs accessible wireframes and interactive prototypes in Figma, and partners with engineers using HTML/CSS tokens and design systems.",
        "essential": ["Figma", "HTML", "CSS"],
        "optional": ["Tailwind CSS", "JavaScript", "React", "GSAP"],
        "entry_competencies": ["User flows & low-fi wireframes", "Interactive Figma component variants", "WCAG color contrast & typography"],
        "advanced_competencies": ["Scalable multi-brand design tokens", "Usability testing synthesis", "Design-to-code handoff specs"],
        "prerequisites": ["Visual hierarchy basics", "Empathy-driven problem framing"],
        "roadmap": ["UX Research & Information Architecture", "Figma Auto-Layout & Prototyping", "Accessibility & Design Systems", "HTML/CSS Handoff Collaboration"],
        "related_careers": ["Web and Digital Interface Designers", "Frontend React & Next.js Engineer"],
    },
    {
        "occupation_code": "careerlens::iot-embedded-engineer",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": "IoT & Embedded Software Engineer",
        "alt_labels": ["Firmware Engineer", "Embedded C/C++ Developer"],
        "category_name": "Software Development",
        "career_domain": "IoT & Embedded Software",
        "description": "Writes deterministic low-power firmware, device drivers, and edge-to-cloud telemetry pipelines using C, C++, RTOS, Linux, and secure IoT protocols.",
        "essential": ["C", "C++", "RTOS", "Linux", "Network Security", "Git", "Unit Testing"],
        "optional": ["Python (computer programming)", "Rust", "SQLite", "Docker", "AWS", "Cryptography"],
        "entry_competencies": ["Bare-metal C/C++ peripherals", "UART/SPI/I2C & MQTT messaging", "Memory-constrained debugging"],
        "advanced_competencies": ["Real-time RTOS task scheduling", "OTA encrypted firmware updates", "Hardware-in-the-loop testing"],
        "prerequisites": ["C programming & pointers", "Digital logic & OS basics"],
        "roadmap": ["C & Embedded Memory Model", "RTOS Concurrency & Device Drivers", "Embedded Linux & IoT Protocols", "OTA Security & Hardware Testing"],
        "related_careers": ["Embedded System Designer", "Robotics Software Engineer (ROS / C++ / Python)"],
    },
    {
        "occupation_code": "careerlens::robotics-software-engineer",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": "Robotics Software Engineer",
        "alt_labels": ["ROS2 Developer", "Autonomous Systems Software Engineer"],
        "category_name": "Software Development",
        "career_domain": "Robotics Software",
        "description": "Develops perception, SLAM localization, motion planning, and real-time robot control nodes using C++, Python, ROS, Linux, and OpenCV.",
        "essential": ["C++", "Python (computer programming)", "ROS", "Linux", "OpenCV", "computer vision", "Git"],
        "optional": ["PyTorch", "Docker", "Unit Testing", "RTOS", "C"],
        "entry_competencies": ["ROS2 nodes, topics & services", "Sensor coordinate transforms", "Simulation in Gazebo/RViz"],
        "advanced_competencies": ["Real-time SLAM & path planning", "Edge deep-learning perception", "Deterministic control loops"],
        "prerequisites": ["C++ & Python programming", "Linear algebra & kinematics"],
        "roadmap": ["C++, Python & Linux Tools", "ROS2 Middleware & Simulation", "OpenCV Perception & Transforms", "Navigation, Planning & Deployment"],
        "related_careers": ["Computer Vision Engineer", "IoT & Embedded Software Engineer"],
    },
    {
        "occupation_code": "careerlens::edge-computing-systems",
        "isco_group": "2523",
        "nco_2015_code": "2523",
        "title": "Edge Computing & Systems Engineer",
        "alt_labels": ["Edge Infrastructure Engineer", "Rust Systems Developer"],
        "category_name": "Cloud Computing",
        "career_domain": "Edge Computing & Systems",
        "description": "Architects low-latency edge runtimes, containerized gateways, and memory-safe distributed workloads using Rust, C++, Linux, Docker, and Kubernetes.",
        "essential": ["Rust", "Linux", "Docker", "Kubernetes", "Network Security", "Git"],
        "optional": ["C++", "Go", "AWS", "Azure", "Monitoring", "CI/CD", "Cryptography"],
        "entry_competencies": ["Memory-safe Rust services", "Lightweight edge containers", "Secure telemetry sync"],
        "advanced_competencies": ["K3s / multi-node edge orchestration", "WebAssembly / eBPF runtime sandboxing", "Offline-first conflict resolution"],
        "prerequisites": ["Linux systems & networking", "Systems language basics"],
        "roadmap": ["Rust Ownership & Async Systems", "Linux & Lightweight Containers", "Edge Orchestration & Networking", "Observability & Hardware Security"],
        "related_careers": ["IoT & Embedded Software Engineer", "Site Reliability Engineer (SRE)"],
    },
    {
        "occupation_code": "careerlens::ar-vr-3d-developer",
        "isco_group": "2513",
        "nco_2015_code": "2513",
        "title": "AR / VR & Real-Time 3D Developer",
        "alt_labels": ["XR Developer", "Unity VR Developer", "Unreal 3D Engineer"],
        "category_name": "Software Development",
        "career_domain": "AR / VR & Spatial Computing",
        "description": "Creates interactive spatial computing, simulation, and mixed-reality experiences using Unity, Unreal Engine, C#, C++, and 3D graphics pipelines.",
        "essential": ["C#", "C++", "Unity", "Unreal Engine", "Git"],
        "optional": ["Three.js", "WebGL", "Python (computer programming)", "Figma", "Unit Testing"],
        "entry_competencies": ["3D scene graphs & physics", "Spatial input & XR interactions", "Frame-rate budgeting"],
        "advanced_competencies": ["Shader & rendering pipeline tuning", "Multiplayer spatial networking", "Cross-headset OpenXR builds"],
        "prerequisites": ["3D vector math", "C# or C++ OOP basics"],
        "roadmap": ["C# / C++ & 3D Math", "Unity / Unreal Core Gameplay", "OpenXR Interaction & Physics", "Rendering Optimization & Profiling"],
        "related_careers": ["Video Game Designers", "Creative & 3D Web Developer"],
    },
    {
        "occupation_code": "careerlens::sap-technical-btp",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": "SAP Technical & BTP Developer",
        "alt_labels": ["SAP ABAP Developer", "SAP BTP Cloud Developer"],
        "category_name": "Software Development",
        "career_domain": "Enterprise Platforms (SAP)",
        "description": "Customizes and extends enterprise SAP ERP workflows, OData/REST integrations, and cloud extensions using SAP ABAP, BTP, SQL, and JavaScript/TypeScript.",
        "essential": ["SAP", "SQL", "REST APIs", "Database Design", "Git"],
        "optional": ["JavaScript", "TypeScript", "Java (computer programming)", "CI/CD", "Integration Testing"],
        "entry_competencies": ["ABAP dictionary & modular reports", "CDS views & OData APIs", "ERP workflow debugging"],
        "advanced_competencies": ["SAP BTP CAP cloud extensions", "S/4HANA clean-core architecture", "Enterprise API security"],
        "prerequisites": ["Relational SQL & OOP concepts", "Enterprise software fundamentals"],
        "roadmap": ["ERP & Relational Data Modeling", "SAP ABAP & CDS Views", "OData / REST Integrations", "SAP BTP Cloud Extensions"],
        "related_careers": ["ICT Application Configurator", "Database Architects"],
    },
    {
        "occupation_code": "careerlens::salesforce-developer",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": "Salesforce Platform Developer",
        "alt_labels": ["Salesforce Apex & LWC Developer", "CRM Platform Engineer"],
        "category_name": "Software Development",
        "career_domain": "Enterprise Platforms (Salesforce)",
        "description": "Builds custom CRM automations, Lightning Web Components, Apex services, and API integrations on the Salesforce cloud platform.",
        "essential": ["Salesforce", "JavaScript", "HTML", "CSS", "REST APIs", "SQL", "Unit Testing", "Git"],
        "optional": ["TypeScript", "CI/CD", "Identity Management", "Integration Testing"],
        "entry_competencies": ["Apex triggers & SOQL queries", "Lightning Web Components (LWC)", "Governor limit awareness"],
        "advanced_competencies": ["Asynchronous Apex & event buses", "OAuth2 external integrations", "SFDX CI/CD release pipelines"],
        "prerequisites": ["OOP programming & SQL basics", "Web JavaScript fundamentals"],
        "roadmap": ["Data Model & SOQL Security", "Apex Logic & Unit Tests", "Lightning Web Components UI", "REST Integrations & SFDX CI/CD"],
        "related_careers": [".NET Full Stack Developer", "SAP Technical & BTP Developer"],
    },
    {
        "occupation_code": "careerlens::servicenow-developer",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "title": "ServiceNow Platform Developer",
        "alt_labels": ["ServiceNow ITSM Engineer", "Workflow Automation Developer"],
        "category_name": "Software Development",
        "career_domain": "Enterprise Platforms (ServiceNow)",
        "description": "Configures and scripts IT service workflows, CMDB integrations, portals, and REST APIs on ServiceNow using JavaScript and platform security controls.",
        "essential": ["ServiceNow", "JavaScript", "REST APIs", "HTML", "CSS", "Identity Management", "Git"],
        "optional": ["SQL", "Integration Testing", "Linux", "Monitoring"],
        "entry_competencies": ["Business Rules & Flow Designer", "Client Scripts & GlideRecord", "CMDB & ITSM data modeling"],
        "advanced_competencies": ["Scoped custom app architecture", "MID Server & REST integrations", "Automated Test Framework (ATF)"],
        "prerequisites": ["JavaScript & JSON basics", "ITSM service concepts"],
        "roadmap": ["ServiceNow ITSM & CMDB Core", "Server/Client JavaScript Scripting", "Service Portal & REST APIs", "Scoped Apps & ATF Testing"],
        "related_careers": ["Salesforce Platform Developer", "Network and Computer Systems Administrators"],
    },
    {
        "occupation_code": "careerlens::postgresql-distributed-db",
        "isco_group": "2521",
        "nco_2015_code": "2521",
        "title": "PostgreSQL & Distributed Database Engineer",
        "alt_labels": ["Database Reliability Engineer", "DBRE", "PostgreSQL Engineer"],
        "category_name": "Database Administration",
        "career_domain": "Database Engineering",
        "description": "Designs high-availability PostgreSQL and hybrid data layers, tunes query execution plans, and manages replication, caching, and backups across cloud infrastructure.",
        "essential": ["PostgreSQL", "SQL", "Database Design", "Linux", "Monitoring", "Redis"],
        "optional": ["MySQL", "MongoDB", "Elasticsearch", "Terraform", "Docker", "AWS", "Python (computer programming)"],
        "entry_competencies": ["EXPLAIN ANALYZE index tuning", "Backup & point-in-time recovery", "Normalized schema design"],
        "advanced_competencies": ["Streaming replication & failover", "Table partitioning & vacuum tuning", "Multi-tier Redis/Elasticsearch caching"],
        "prerequisites": ["SQL fluency", "Linux filesystem basics"],
        "roadmap": ["Relational Modeling & SQL Internals", "PostgreSQL Indexes & Query Plans", "High Availability & Backups", "Caching, Partitioning & Observability"],
        "related_careers": ["Database Administrators", "Database Architects"],
    },
    {
        "occupation_code": "careerlens::linux-sysadmin-support",
        "isco_group": "2522",
        "nco_2015_code": "2522",
        "title": "Linux Systems & Infrastructure Administrator",
        "alt_labels": ["Linux Administrator", "IT Infrastructure Specialist", "Systems Engineer"],
        "category_name": "Networking",
        "career_domain": "IT Support & Systems Administration",
        "description": "Administers Linux servers, TCP/IP networking, DNS/TLS services, automation scripts, and system monitoring for reliable enterprise infrastructure.",
        "essential": ["Linux", "Bash", "Network Security", "Monitoring", "Docker", "Git"],
        "optional": ["Python (computer programming)", "AWS", "Identity Management", "Kubernetes", "CI/CD"],
        "entry_competencies": ["Systemd services & permissions", "DNS, SSH & firewall configuration", "Shell automation scripts"],
        "advanced_competencies": ["Kernel/network performance tuning", "Centralized logging & alerting", "Hardened baseline server automation"],
        "prerequisites": ["Command-line basics", "Computer networking fundamentals"],
        "roadmap": ["Linux Filesystem & Shell Scripting", "TCP/IP, DNS & Firewall Hardening", "Service Monitoring & Backups", "Containers & Cloud Infrastructure"],
        "related_careers": ["Network and Computer Systems Administrators", "Site Reliability Engineer (SRE)"],
    },
)


def _classify_skills_into_buckets(skill_labels: list[str]) -> dict[str, list[str]]:
    langs: list[str] = []
    fws: list[str] = []
    plats: list[str] = []
    for raw in skill_labels:
        clean = raw.strip()
        if not clean:
            continue
        disp = clean[:-23].strip() if clean.lower().endswith("(computer programming)") else clean
        bucket = _SKILL_BUCKET_MAP.get(clean.casefold()) or _SKILL_BUCKET_MAP.get(disp.casefold())
        if bucket == "language" and disp not in langs:
            langs.append(disp)
        elif bucket == "framework" and disp not in fws:
            fws.append(disp)
        elif bucket == "platform" and disp not in plats:
            plats.append(disp)
    return {
        "programming_languages": langs,
        "frameworks_and_libraries": fws,
        "tools_and_platforms": plats,
    }


def _enrich_existing_occupation(
    occ: dict[str, Any],
    *,
    essential_labels: list[str],
    optional_labels: list[str],
    extra_alts: list[str],
    related_titles: list[str],
    onet_meta: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Attach structured Career Profile fields cleanly without fabricating metrics."""
    merged_alts: list[str] = []
    seen_a: set[str] = set()
    for a in [*occ.get("alt_labels", []), *extra_alts]:
        k = " ".join(str(a).split())
        if k and k.casefold() not in seen_a and k.casefold() != occ["title"].casefold():
            seen_a.add(k.casefold())
            merged_alts.append(k)

    buckets = _classify_skills_into_buckets([*essential_labels, *optional_labels])
    source_refs: list[dict[str, str]] = [
        {
            "source_name": "ESCO v1.2.1 (European Commission)",
            "source_url": "https://esco.ec.europa.eu/en/use-esco/download",
            "license": "CC BY 4.0",
            "verification_date": VERIFICATION_DATE,
            "provenance": "source_derived",
        },
        {
            "source_name": "India NCO-2015 Crosswalk (DGE)",
            "source_url": "https://dge.gov.in/nco-2015",
            "license": "Government of India Open Classification",
            "verification_date": VERIFICATION_DATE,
            "provenance": "source_derived",
        },
    ]
    if onet_meta:
        source_refs.append(
            {
                "source_name": f"O*NET 31.0 ({onet_meta['soc_code']} {onet_meta['title']})",
                "source_url": "https://www.onetcenter.org/database.html",
                "license": "CC BY 4.0 (USDOL/ETA)",
                "verification_date": VERIFICATION_DATE,
                "provenance": "source_derived",
            }
        )
    source_refs.append(
        {
            "source_name": "CareerLens Skill Bucket & Roadmap Synthesis",
            "source_url": "https://careerlens.ai/methodology",
            "license": "CareerLens Curated Structure",
            "verification_date": VERIFICATION_DATE,
            "provenance": "careerlens_curated",
        }
    )

    top_ess = essential_labels[:4]
    top_opt = optional_labels[:3]
    is_curated = str(occ["occupation_code"]).startswith(("india-it::", "careerlens::"))
    role_origin = "careerlens_specialization" if is_curated else "official_occupation"
    domain = occ.get("career_domain") or occ["category_name"]

    profile_metadata = {
        "career_domain": domain,
        "role_origin": role_origin,
        "programming_languages": buckets["programming_languages"],
        "frameworks_and_libraries": buckets["frameworks_and_libraries"],
        "tools_and_platforms": buckets["tools_and_platforms"],
        "entry_level_competencies": [
            f"Foundational competence in {s}" for s in (top_ess[:3] or ["core IT workflows"])
        ],
        "advanced_competencies": [
            f"Production architecture & optimization with {s}"
            for s in (top_opt[:3] or top_ess[-2:] or ["system scalability"])
        ],
        "related_careers": related_titles[:6],
        "learning_prerequisites": [
            "Core problem-solving & version control fundamentals",
            *(
                [f"Familiarity with {buckets['programming_languages'][0]}"]
                if buckets["programming_languages"]
                else []
            ),
        ],
        "suggested_learning_roadmap": [
            f"Phase 1 — Core Foundations: {', '.join(top_ess[:2]) or occ['category_name']}",
            f"Phase 2 — Applied Stack: {', '.join(top_ess[2:4] or top_ess[:2])}",
            f"Phase 3 — Specialization & Tooling: {', '.join(top_opt[:3] or ['Testing & Deployment'])}",
        ],
        "source_references": source_refs,
        "verification_date": VERIFICATION_DATE,
        "provenance_note": (
            "Core occupation definitions and skill links derive from ESCO v1.2.1 / O*NET 31.0 / "
            "NCO-2015; technology buckets and roadmap steps are CareerLens-curated guidance."
        ),
    }

    updated = dict(occ)
    updated["alt_labels"] = merged_alts[:18]
    updated["career_domain"] = domain
    updated["role_origin"] = role_origin
    updated["profile_metadata"] = profile_metadata
    return updated


def build_expanded_it_bundle(
    *,
    esco_raw_path: Path,
    onet_snapshot_path: Path,
    processed_out_path: Path | None = None,
    strict_mode: bool = False,
) -> ValidatedDatasetBundle:
    """Merge ESCO v1.2.1 + O*NET 31.0 IT + NCO-2015 + CareerLens Modern IT specializations."""
    esco_bundle = load_and_validate_esco_snapshot(esco_raw_path, strict_mode=strict_mode)
    onet_payload = json.loads(onet_snapshot_path.read_text(encoding="utf-8"))

    # 1. Start with all validated ESCO skills
    skills_list: list[dict[str, Any]] = [s.model_dump() for s in esco_bundle.skills]
    skill_code_by_lower: dict[str, str] = {}
    skill_label_by_code: dict[str, str] = {}
    skill_idx_by_code: dict[str, int] = {}
    for idx, s in enumerate(skills_list):
        lbl = str(s["preferred_label"]).strip()
        code = str(s["skill_code"])
        skill_code_by_lower[lbl.casefold()] = code
        skill_label_by_code[code] = lbl
        skill_idx_by_code[code] = idx

    def _ensure_skill(
        slug: str,
        preferred_label: str,
        alt_labels: list[str],
        skill_type: str,
        description: str,
        source_attr: str,
    ) -> str:
        low = preferred_label.casefold()
        existing_code = skill_code_by_lower.get(low) or skill_code_by_lower.get(
            f"{low} (computer programming)"
        )
        if existing_code:
            idx = skill_idx_by_code[existing_code]
            merged = list(dict.fromkeys([*skills_list[idx].get("alt_labels", []), *alt_labels]))
            skills_list[idx]["alt_labels"] = merged
            return existing_code
        new_code = f"tech::{slug}"
        skills_list.append(
            {
                "skill_code": new_code,
                "preferred_label": preferred_label,
                "alt_labels": alt_labels,
                "skill_type": skill_type,
                "reuse_level": "sector-specific",
                "description": description,
                "source_attribution": source_attr,
            }
        )
        idx = len(skills_list) - 1
        skill_code_by_lower[low] = new_code
        skill_label_by_code[new_code] = preferred_label
        skill_idx_by_code[new_code] = idx
        return new_code

    # Ensure curated modern skills exist cleanly
    for slug, pref, alts, stype, desc in _MODERN_SKILLS:
        _ensure_skill(
            slug,
            pref,
            alts,
            stype,
            desc,
            "O*NET 31.0 / Official Technology Docs + CareerLens IT Taxonomy",
        )

    # Enrich key existing ESCO skills with modern shorthand alt_labels
    _esco_alt_boost: dict[str, list[str]] = {
        "natural language processing": ["NLP"],
        "python (computer programming)": ["Python", "Python 3"],
        "java (computer programming)": ["Java"],
        "javascript": ["JS"],
        "typescript": ["TS"],
        "postgresql": ["Postgres"],
        "nosql": ["NoSQL Databases"],
        "devops": ["DevOps Engineering"],
    }
    for low_lbl, extra_a in _esco_alt_boost.items():
        if low_lbl in skill_code_by_lower:
            idx = skill_idx_by_code[skill_code_by_lower[low_lbl]]
            skills_list[idx]["alt_labels"] = list(
                dict.fromkeys([*skills_list[idx].get("alt_labels", []), *extra_a])
            )

    def _resolve_skill(name: str) -> str | None:
        low = " ".join(name.lower().split())
        if low in skill_code_by_lower:
            return skill_code_by_lower[low]
        if f"{low} (computer programming)" in skill_code_by_lower:
            return skill_code_by_lower[f"{low} (computer programming)"]
        mapped = _ONET_EXAMPLE_TO_CANONICAL.get(low)
        if mapped and mapped.casefold() in skill_code_by_lower:
            return skill_code_by_lower[mapped.casefold()]
        return None

    # 2. Index existing ESCO occupations and relations
    raw_occs_by_code: dict[str, dict[str, Any]] = {}
    occ_code_by_lower_title: dict[str, str] = {}
    for o in esco_bundle.occupations:
        d = o.model_dump()
        raw_occs_by_code[d["occupation_code"]] = d
        occ_code_by_lower_title[d["title"].casefold()] = d["occupation_code"]

    ess_by_occ: dict[str, list[str]] = {}
    opt_by_occ: dict[str, list[str]] = {}
    rels_list: list[dict[str, Any]] = []
    for rel in esco_bundle.relations:
        rd = rel.model_dump()
        rels_list.append(rd)
        lbl = skill_label_by_code.get(rd["skill_code"], "")
        if lbl:
            if rd["relation_type"] == "essential":
                ess_by_occ.setdefault(rd["occupation_code"], []).append(lbl)
            else:
                opt_by_occ.setdefault(rd["occupation_code"], []).append(lbl)

    # 3. Merge O*NET 31.0 IT occupations (enrich overlapping ESCO roles, add unique O*NET roles)
    onet_meta_by_occ: dict[str, dict[str, str]] = {}
    onet_alts_by_occ: dict[str, list[str]] = {}
    onet_rel_by_occ: dict[str, list[str]] = {}

    for onet_occ in onet_payload.get("occupations", []):
        soc = str(onet_occ["soc_code"])
        onet_title = str(onet_occ["title"])
        overlap_esco_title = _ONET_TO_EXISTING_ESCO.get(soc)
        target_code = occ_code_by_lower_title.get(overlap_esco_title or "") or occ_code_by_lower_title.get(
            onet_title.casefold()
        )

        # Resolve curated domain-relevant O*NET Workplace Examples
        resolved_tech_codes: list[str] = []
        for sw in onet_occ.get("software_skills", []):
            sc = _resolve_skill(str(sw.get("example", "")))
            if sc and sc not in resolved_tech_codes:
                resolved_tech_codes.append(sc)
            if len(resolved_tech_codes) >= 14:
                break

        if target_code and target_code in raw_occs_by_code:
            onet_meta_by_occ[target_code] = {"soc_code": soc, "title": onet_title}
            onet_alts_by_occ.setdefault(target_code, []).extend(onet_occ.get("alt_titles", []))
            onet_rel_by_occ.setdefault(target_code, []).extend(
                onet_occ.get("related_occupations", [])
            )
            for sc in resolved_tech_codes:
                rels_list.append(
                    {
                        "occupation_code": target_code,
                        "skill_code": sc,
                        "relation_type": "optional",
                        "weight": 0.5,
                    }
                )
                opt_by_occ.setdefault(target_code, []).append(skill_label_by_code[sc])
            continue

        # Add unique official O*NET 31.0 IT occupation
        new_code = f"onet::{soc}"
        raw_occs_by_code[new_code] = {
            "occupation_code": new_code,
            "isco_group": onet_occ["isco_group"],
            "nco_2015_code": onet_occ["nco_2015_code"],
            "title": onet_title,
            "alt_labels": onet_occ.get("alt_titles", []),
            "description": onet_occ["description"],
            "category_name": onet_occ["category_name"],
            "career_domain": onet_occ["career_domain"],
            "source_attribution": "O*NET 31.0 (CC BY 4.0) + NCO-2015 Crosswalk",
        }
        onet_meta_by_occ[new_code] = {"soc_code": soc, "title": onet_title}
        onet_rel_by_occ[new_code] = list(onet_occ.get("related_occupations", []))

        # Split first 6 verified hot tech skills as essential and rest as optional
        if not resolved_tech_codes:
            fallback_sc = _resolve_skill("SQL") or _resolve_skill("Linux")
            if fallback_sc:
                resolved_tech_codes.append(fallback_sc)
        for idx_s, sc in enumerate(resolved_tech_codes):
            rtype = "essential" if idx_s < 6 else "optional"
            wt = 1.0 if rtype == "essential" else 0.5
            rels_list.append(
                {
                    "occupation_code": new_code,
                    "skill_code": sc,
                    "relation_type": rtype,
                    "weight": wt,
                }
            )
            lbl = skill_label_by_code[sc]
            if rtype == "essential":
                ess_by_occ.setdefault(new_code, []).append(lbl)
            else:
                opt_by_occ.setdefault(new_code, []).append(lbl)

    # Enrich existing ESCO/O*NET roles with structured Career Profile metadata
    final_occupations: list[dict[str, Any]] = []
    for ocode, occ in raw_occs_by_code.items():
        ess_lbls = list(dict.fromkeys(ess_by_occ.get(ocode, [])))
        opt_lbls = list(dict.fromkeys(opt_by_occ.get(ocode, [])))
        final_occupations.append(
            _enrich_existing_occupation(
                occ,
                essential_labels=ess_lbls,
                optional_labels=opt_lbls,
                extra_alts=onet_alts_by_occ.get(ocode, []),
                related_titles=onet_rel_by_occ.get(ocode, []),
                onet_meta=onet_meta_by_occ.get(ocode),
            )
        )

    # 4. Append CareerLens-Curated Modern Specializations (explicitly marked role_origin='careerlens_specialization')
    for spec in _CURATED_SPECIALIZATIONS:
        ocode = spec["occupation_code"]
        ess_resolved: list[str] = []
        opt_resolved: list[str] = []
        for term in spec["essential"]:
            sc = _resolve_skill(term)
            if sc:
                rels_list.append(
                    {"occupation_code": ocode, "skill_code": sc, "relation_type": "essential", "weight": 1.0}
                )
                ess_resolved.append(skill_label_by_code[sc])
        for term in spec["optional"]:
            sc = _resolve_skill(term)
            if sc:
                rels_list.append(
                    {"occupation_code": ocode, "skill_code": sc, "relation_type": "optional", "weight": 0.5}
                )
                opt_resolved.append(skill_label_by_code[sc])

        buckets = _classify_skills_into_buckets([*ess_resolved, *opt_resolved])
        profile_metadata = {
            "career_domain": spec["career_domain"],
            "role_origin": "careerlens_specialization",
            "programming_languages": buckets["programming_languages"],
            "frameworks_and_libraries": buckets["frameworks_and_libraries"],
            "tools_and_platforms": buckets["tools_and_platforms"],
            "entry_level_competencies": spec["entry_competencies"],
            "advanced_competencies": spec["advanced_competencies"],
            "related_careers": spec["related_careers"],
            "learning_prerequisites": spec["prerequisites"],
            "suggested_learning_roadmap": spec["roadmap"],
            "source_references": [
                {
                    "source_name": "ESCO v1.2.1 & O*NET 31.0 Foundations",
                    "source_url": "https://www.onetcenter.org/database.html",
                    "license": "CC BY 4.0",
                    "verification_date": VERIFICATION_DATE,
                    "provenance": "source_derived",
                },
                {
                    "source_name": f"India NCO-2015 ({spec['nco_2015_code']}) / NQR IT-ITeS Alignment",
                    "source_url": "https://dge.gov.in/nco-2015",
                    "license": "Government of India Open Classification",
                    "verification_date": VERIFICATION_DATE,
                    "provenance": "source_derived",
                },
                {
                    "source_name": "CareerLens Modern IT Specialization & Official Docs",
                    "source_url": "https://careerlens.ai/methodology",
                    "license": "CareerLens Curated Specialization",
                    "verification_date": VERIFICATION_DATE,
                    "provenance": "careerlens_curated",
                },
            ],
            "verification_date": VERIFICATION_DATE,
            "provenance_note": (
                "CareerLens-curated modern IT specialization grounded in NCO-2015 / ESCO / O*NET "
                "foundations and official technology documentation."
            ),
        }
        final_occupations.append(
            {
                "occupation_code": ocode,
                "isco_group": spec["isco_group"],
                "nco_2015_code": spec["nco_2015_code"],
                "title": spec["title"],
                "alt_labels": spec["alt_labels"],
                "description": spec["description"],
                "category_name": spec["category_name"],
                "career_domain": spec["career_domain"],
                "role_origin": "careerlens_specialization",
                "profile_metadata": profile_metadata,
                "source_attribution": "CareerLens Specialization (ESCO v1.2.1 + O*NET 31.0 + NCO-2015)",
            }
        )

    bundle = validate_and_deduplicate_bundle(
        dataset_name=V2_DATASET_NAME,
        source_name="ESCO v1.2.1 + O*NET 31.0 + NCO-2015 + CareerLens IT",
        source_url="https://www.onetcenter.org/database.html",
        license_name="CC BY 4.0 (ESCO v1.2.1 & O*NET 31.0) + NCO-2015",
        version_tag=V2_VERSION_TAG,
        published_at=VERIFICATION_DATE,
        raw_occupations=final_occupations,
        raw_skills=skills_list,
        raw_relations=rels_list,
        strict_mode=strict_mode,
    )

    if processed_out_path is not None:
        processed_out_path.parent.mkdir(parents=True, exist_ok=True)
        src_sha = hashlib.sha256(
            esco_raw_path.read_bytes() + onet_snapshot_path.read_bytes()
        ).hexdigest()
        payload = {
            "source_snapshots_sha256": src_sha,
            "processed_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "bundle": bundle.model_dump(),
        }
        processed_out_path.write_text(
            json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
            encoding="utf-8",
        )

    return bundle
