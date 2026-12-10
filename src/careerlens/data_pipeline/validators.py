"""Strict Pydantic validation, IT-only enforcement, and deduplication for datasets."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from careerlens.constants import (
    ALLOWED_ISCO_PREFIXES,
    ALLOWED_SPECIAL_ISCO_CODES,
    IT_CATEGORY_BY_NAME,
    IT_CATEGORY_NAMES,
)

_ISCO_RE = re.compile(r"^[0-9]{4}$")
_NCO_RE = re.compile(r"^[0-9]{4}(?:\.[0-9]{2,4})?$")

SkillType = Literal["knowledge", "skill/competence", "tool_tech"]
RelationType = Literal["essential", "optional"]
RoleOrigin = Literal["official_occupation", "careerlens_specialization"]


class DatasetValidationError(Exception):
    """Raised when a dataset fails schema, IT-domain, or integrity validation."""


def _clean_label_list(values: Any) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        raw_items = [part.strip() for part in values.split(",") if part.strip()]
    elif isinstance(values, (list, tuple, set)):
        raw_items = [str(part).strip() for part in values if str(part).strip()]
    else:
        raise ValueError("alt_labels must be a list of strings or comma-separated string.")

    seen: set[str] = set()
    cleaned: list[str] = []
    for item in raw_items:
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            cleaned.append(item)
    return cleaned


def is_allowed_it_isco(isco_group: str) -> bool:
    """Return True if a 4-digit ISCO-08 code belongs to the permitted ICT scope."""
    code = isco_group.strip()
    if not _ISCO_RE.fullmatch(code):
        return False
    return code.startswith(ALLOWED_ISCO_PREFIXES) or code in ALLOWED_SPECIAL_ISCO_CODES


class RawOccupationRecord(BaseModel):
    """Validated occupation record restricted strictly to India's 18 IT categories."""

    model_config = ConfigDict(frozen=True)

    occupation_code: str = Field(min_length=2, max_length=256)
    isco_group: str
    nco_2015_code: str | None = None
    title: str = Field(min_length=2, max_length=200)
    alt_labels: list[str] = Field(default_factory=list)
    description: str = Field(min_length=10)
    category_name: str
    source_attribution: str = Field(min_length=3, max_length=300)
    career_domain: str = ""
    role_origin: RoleOrigin = "official_occupation"
    profile_metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("career_domain", mode="before")
    @classmethod
    def _clean_domain(cls, value: Any) -> str:
        return " ".join(str(value or "").split())

    @field_validator("profile_metadata", mode="before")
    @classmethod
    def _clean_profile_metadata(cls, value: Any) -> dict[str, Any]:
        if value is None:
            return {}
        if isinstance(value, dict):
            return dict(value)
        raise ValueError("profile_metadata must be a JSON object.")

    @field_validator("occupation_code", "title", "description", "source_attribution", mode="before")
    @classmethod
    def _strip_required(cls, value: Any) -> str:
        if value is None:
            raise ValueError("Field cannot be null.")
        cleaned = " ".join(str(value).split())
        if not cleaned:
            raise ValueError("Field cannot be empty.")
        return cleaned

    @field_validator("isco_group", mode="before")
    @classmethod
    def _validate_isco(cls, value: Any) -> str:
        code = str(value or "").strip()
        if not is_allowed_it_isco(code):
            raise ValueError(
                f"ISCO group '{code}' is outside permitted India IT sector ISCO codes."
            )
        return code

    @field_validator("nco_2015_code", mode="before")
    @classmethod
    def _validate_nco(cls, value: Any) -> str | None:
        if value is None or not str(value).strip():
            return None
        code = str(value).strip()
        if not _NCO_RE.fullmatch(code):
            raise ValueError(f"Invalid NCO-2015 code format: '{code}'.")
        return code

    @field_validator("category_name", mode="before")
    @classmethod
    def _validate_category(cls, value: Any) -> str:
        name = " ".join(str(value or "").split())
        if name not in IT_CATEGORY_BY_NAME:
            raise ValueError(
                f"Category '{name}' is not in the permitted 18 India IT categories."
            )
        return name

    @field_validator("alt_labels", mode="before")
    @classmethod
    def _normalize_alts(cls, value: Any) -> list[str]:
        return _clean_label_list(value)


class RawSkillRecord(BaseModel):
    """Validated technical skill or knowledge concept record."""

    model_config = ConfigDict(frozen=True)

    skill_code: str = Field(min_length=2, max_length=256)
    preferred_label: str = Field(min_length=1, max_length=200)
    alt_labels: list[str] = Field(default_factory=list)
    skill_type: SkillType
    reuse_level: str | None = None
    description: str | None = None
    source_attribution: str = Field(min_length=3, max_length=300)

    @field_validator("skill_code", "preferred_label", "source_attribution", mode="before")
    @classmethod
    def _strip_req(cls, value: Any) -> str:
        if value is None:
            raise ValueError("Field cannot be null.")
        cleaned = " ".join(str(value).split())
        if not cleaned:
            raise ValueError("Field cannot be empty.")
        return cleaned

    @field_validator("reuse_level", "description", mode="before")
    @classmethod
    def _strip_opt(cls, value: Any) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(str(value).split())
        return cleaned or None

    @field_validator("alt_labels", mode="before")
    @classmethod
    def _normalize_alts(cls, value: Any) -> list[str]:
        return _clean_label_list(value)


class RawRelationRecord(BaseModel):
    """Validated occupation-to-skill relation distinguishing essential vs. optional."""

    model_config = ConfigDict(frozen=True)

    occupation_code: str = Field(min_length=2, max_length=256)
    skill_code: str = Field(min_length=2, max_length=256)
    relation_type: RelationType
    weight: float = Field(default=1.0, gt=0.0, le=10.0)

    @field_validator("occupation_code", "skill_code", mode="before")
    @classmethod
    def _strip_code(cls, value: Any) -> str:
        cleaned = str(value or "").strip()
        if not cleaned:
            raise ValueError("Code cannot be empty.")
        return cleaned


class ValidationSummary(BaseModel):
    """Audit report produced before staging or activating any dataset."""

    model_config = ConfigDict(frozen=True)

    input_occupations: int
    accepted_occupations: int
    duplicate_occupations_removed: int
    input_skills: int
    accepted_skills: int
    duplicate_skills_removed: int
    input_relations: int
    accepted_relations: int
    duplicate_relations_removed: int
    orphan_relations_removed: int
    rejected_invalid_count: int
    covered_categories: list[str]
    missing_categories: list[str]
    rejection_samples: list[str]


class ValidatedDatasetBundle(BaseModel):
    """Validated, deduplicated, checksummed IT taxonomy ready for staging/activation."""

    model_config = ConfigDict(frozen=True)

    dataset_name: str
    source_name: str
    source_url: str
    license_name: str
    version_tag: str
    published_at: str | None = None
    checksum_sha256: str
    occupations: tuple[RawOccupationRecord, ...]
    skills: tuple[RawSkillRecord, ...]
    relations: tuple[RawRelationRecord, ...]
    summary: ValidationSummary


def compute_bundle_checksum(
    occupations: list[RawOccupationRecord],
    skills: list[RawSkillRecord],
    relations: list[RawRelationRecord],
    version_tag: str,
) -> str:
    """Compute deterministic SHA-256 over canonical sorted taxonomy records."""
    payload = {
        "version_tag": version_tag,
        "occupations": [
            occ.model_dump()
            for occ in sorted(occupations, key=lambda o: o.occupation_code)
        ],
        "skills": [sk.model_dump() for sk in sorted(skills, key=lambda s: s.skill_code)],
        "relations": [
            rel.model_dump()
            for rel in sorted(relations, key=lambda r: (r.occupation_code, r.skill_code))
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_and_deduplicate_bundle(
    *,
    dataset_name: str,
    source_name: str,
    source_url: str,
    license_name: str,
    version_tag: str,
    published_at: str | None,
    raw_occupations: list[dict[str, Any]],
    raw_skills: list[dict[str, Any]],
    raw_relations: list[dict[str, Any]],
    strict_mode: bool = False,
) -> ValidatedDatasetBundle:
    """Validate schema, enforce India IT boundaries, and deduplicate records."""
    rejections: list[str] = []
    rejected_count = 0

    def _record_rejection(label: str, err: Exception) -> None:
        nonlocal rejected_count
        rejected_count += 1
        if len(rejections) < 15:
            rejections.append(f"{label}: {err}")
        if strict_mode:
            raise DatasetValidationError(f"Validation failed for {label}: {err}") from err

    # 1. Validate & deduplicate occupations
    occ_by_code: dict[str, RawOccupationRecord] = {}
    occ_title_cat_seen: set[tuple[str, str]] = set()
    dup_occs = 0
    for idx, item in enumerate(raw_occupations):
        try:
            rec = RawOccupationRecord.model_validate(item)
        except Exception as exc:
            _record_rejection(f"occupation[{idx}]", exc)
            continue

        title_cat_key = (rec.title.casefold(), rec.category_name)
        if rec.occupation_code in occ_by_code or title_cat_key in occ_title_cat_seen:
            dup_occs += 1
            continue
        occ_by_code[rec.occupation_code] = rec
        occ_title_cat_seen.add(title_cat_key)

    # 2. Validate & deduplicate skills (remap code aliases when preferred_label duplicates)
    skill_by_code: dict[str, RawSkillRecord] = {}
    canonical_code_by_label: dict[str, str] = {}
    code_remap: dict[str, str] = {}
    dup_skills = 0
    for idx, item in enumerate(raw_skills):
        try:
            rec = RawSkillRecord.model_validate(item)
        except Exception as exc:
            _record_rejection(f"skill[{idx}]", exc)
            continue

        label_key = rec.preferred_label.casefold()
        if rec.skill_code in skill_by_code:
            dup_skills += 1
            code_remap[rec.skill_code] = rec.skill_code
            continue
        if label_key in canonical_code_by_label:
            dup_skills += 1
            canonical_code = canonical_code_by_label[label_key]
            code_remap[rec.skill_code] = canonical_code
            # Merge alternative labels cleanly onto canonical skill
            existing = skill_by_code[canonical_code]
            merged_alts = _clean_label_list([*existing.alt_labels, *rec.alt_labels])
            skill_by_code[canonical_code] = existing.model_copy(update={"alt_labels": merged_alts})
            continue

        skill_by_code[rec.skill_code] = rec
        canonical_code_by_label[label_key] = rec.skill_code
        code_remap[rec.skill_code] = rec.skill_code

    # 3. Validate, remap, and deduplicate occupation-skill relations
    rel_map: dict[tuple[str, str], RawRelationRecord] = {}
    dup_rels = 0
    orphan_rels = 0
    for idx, item in enumerate(raw_relations):
        try:
            rec = RawRelationRecord.model_validate(item)
        except Exception as exc:
            _record_rejection(f"relation[{idx}]", exc)
            continue

        mapped_skill = code_remap.get(rec.skill_code, rec.skill_code)
        if rec.occupation_code not in occ_by_code or mapped_skill not in skill_by_code:
            orphan_rels += 1
            continue

        normalized = rec.model_copy(update={"skill_code": mapped_skill})
        pair = (normalized.occupation_code, normalized.skill_code)
        if pair in rel_map:
            dup_rels += 1
            # Prefer essential over optional if duplicate pair collides
            if (
                rel_map[pair].relation_type == "optional"
                and normalized.relation_type == "essential"
            ):
                rel_map[pair] = normalized
            continue
        rel_map[pair] = normalized

    occupations = list(occ_by_code.values())
    skills = list(skill_by_code.values())
    relations = list(rel_map.values())

    if not occupations or not skills or not relations:
        raise DatasetValidationError(
            "Dataset validation produced empty required tables "
            f"(occupations={len(occupations)}, skills={len(skills)}, relations={len(relations)}). "
            f"Sample rejections: {rejections[:5]}"
        )

    covered = sorted({occ.category_name for occ in occupations})
    missing_cats = [name for name in IT_CATEGORY_NAMES if name not in covered]
    checksum = compute_bundle_checksum(occupations, skills, relations, version_tag)

    summary = ValidationSummary(
        input_occupations=len(raw_occupations),
        accepted_occupations=len(occupations),
        duplicate_occupations_removed=dup_occs,
        input_skills=len(raw_skills),
        accepted_skills=len(skills),
        duplicate_skills_removed=dup_skills,
        input_relations=len(raw_relations),
        accepted_relations=len(relations),
        duplicate_relations_removed=dup_rels,
        orphan_relations_removed=orphan_rels,
        rejected_invalid_count=rejected_count,
        covered_categories=covered,
        missing_categories=missing_cats,
        rejection_samples=rejections,
    )

    return ValidatedDatasetBundle(
        dataset_name=dataset_name.strip(),
        source_name=source_name.strip(),
        source_url=source_url.strip(),
        license_name=license_name.strip(),
        version_tag=version_tag.strip(),
        published_at=published_at,
        checksum_sha256=checksum,
        occupations=tuple(occupations),
        skills=tuple(skills),
        relations=tuple(relations),
        summary=summary,
    )
