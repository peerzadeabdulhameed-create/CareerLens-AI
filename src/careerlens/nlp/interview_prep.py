"""Role-grounded personalized IT interview preparation & question bank engine."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict


class InterviewQuestionItem(BaseModel):
    """Structured interview preparation prompt with beginner-friendly explanation."""

    model_config = ConfigDict(frozen=True)

    question_type: str  # "technical" | "hr" | "project" | "coding"
    focus_skill: str
    question: str
    beginner_explanation: str
    suggested_answer: str
    source_label: str = "Taxonomy & Role-Grounded Practice Bank"


def generate_interview_prep_pack(
    *,
    role_title: str,
    matched_skills: Sequence[str],
    missing_skills: Sequence[str],
    experience_level: str = "fresher",
    opportunity_mode: str = "Full-Time Job",
    projects: Sequence[str] = (),
) -> list[InterviewQuestionItem]:
    """Build targeted Technical, Coding, Project, and HR interview prompts."""
    items: list[InterviewQuestionItem] = []
    matched = [s for s in matched_skills if s.strip()][:3]
    missing = [s for s in missing_skills if s.strip()][:3]
    is_intern = "intern" in opportunity_mode.lower() or experience_level in {"student", "fresher"}

    for sk in matched[:2]:
        items.append(
            InterviewQuestionItem(
                question_type="technical",
                focus_skill=sk,
                question=(
                    f"How have you applied '{sk}' in a real codebase or project for {role_title}?"
                ),
                beginner_explanation=(
                    f"Interviewers verify whether '{sk}' reflects hands-on usage, not keywords."
                ),
                suggested_answer=(
                    f"Explain one concrete module using '{sk}', the input/output contract, "
                    "one edge case solved, and how you tested it."
                ),
            )
        )

    for sk in missing[:2]:
        items.append(
            InterviewQuestionItem(
                question_type="technical",
                focus_skill=sk,
                question=(
                    f"What problem does '{sk}' solve in {role_title} work, "
                    "and how would you learn it?"
                ),
                beginner_explanation=(
                    f"'{sk}' is a priority gap for {role_title}; conceptual clarity beats guessing."
                ),
                suggested_answer=(
                    f"Define '{sk}' concisely, note where it fits in the stack, and describe a "
                    "small sandbox exercise to practice it."
                ),
            )
        )

    coding_topic = matched[0] if matched else "Python / SQL"
    items.append(
        InterviewQuestionItem(
            question_type="coding",
            focus_skill=coding_topic,
            question=(
                f"Write and trace a clean function or query for {coding_topic} handling "
                "empty inputs, duplicates, and complexity tradeoffs."
            ),
            beginner_explanation=(
                "Entry-level coding rounds prioritize clear edge-case checks over clever tricks."
            ),
            suggested_answer=(
                "State clarifying assumptions first, guard empty/null inputs via early returns, "
                "walk through a sample trace, and state Big-O complexity accurately."
            ),
        )
    )

    proj_hint = projects[0] if projects else f"your core {role_title} academic project"
    items.append(
        InterviewQuestionItem(
            question_type="project",
            focus_skill="Architecture & Debugging",
            question=(
                f"Walk through the architecture, schema, and hardest tradeoff in {proj_hint}."
            ),
            beginner_explanation=(
                "Project walkthroughs evaluate ownership: tool choices, models, and debugging."
            ),
            suggested_answer=(
                "Cover Goal -> Tech Stack -> Data Flow -> One Bug Fixed -> Automated Tests."
            ),
        )
    )

    hr_prompt = (
        "Why are you interested in this internship track, and how do you ramp up on codebases?"
        if is_intern
        else (
            f"Tell me about a technical setback while preparing for {role_title} "
            "and what you improved afterward."
        )
    )
    items.append(
        InterviewQuestionItem(
            question_type="hr",
            focus_skill="Communication & Growth Mindset",
            question=hr_prompt,
            beginner_explanation=(
                "Use the STAR structure (Situation, Task, Action, Result) staying factual."
            ),
            suggested_answer=(
                "Keep Situation/Task concise, highlight exact debugging or testing actions taken, "
                "and finish with the verified outcome."
            ),
        )
    )

    return items
