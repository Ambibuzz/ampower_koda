"""Skills: focused guidance for one kind of work.

A skill is a markdown file in agent/skills/ with a small header:

    ---
    name: page-design
    summary: designing the layout and look of a new Desk page
    stages: plan
    ---
    The guidance itself, in markdown.

The model calls declare_work with a description of its work. A picker, a small model call,
reads that description against the names and summaries of the skills for the current phase
and chooses the ones that fit; their text is the tool's answer. See agent/skills/README.md.
"""

import logging
import re
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

SKILLS_DIR = Path(__file__).parent / "skills"

#: The folder's guide to writing a skill; the loader skips it.
GUIDE_FILE = "README.md"

STAGES = frozenset({"plan", "implement", "review"})

HEADER_FIELDS = frozenset({"name", "summary", "stages"})

#: The picker's reply is matched in lower case, so a name in any other form could never be picked.
SKILL_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")

#: The most skills one pick returns, so guidance stays focused.
MAX_PICKED = 3

PICKER_SYSTEM = (
    "You choose guidance for a coding agent working in a Frappe app. You get a description of the "
    "work and a list of guides, each as \"name: what it is for\". Reply with the names of the guides "
    "the work clearly needs, one name per line, most relevant first. Choose a guide only when the "
    "work involves what it is for; fewer is better than loosely related. If none fits, reply NONE. "
    "Reply with names only, no explanation.")

_LIST_MARKER = re.compile(r"^\s*(?:[-*]|\d+[.)])\s*")


@dataclass(frozen=True)
class Skill:
    name: str
    summary: str
    stages: frozenset
    body: str


def _split_list(value: str) -> list[str]:
    items = []
    for item in value.split(","):
        item = item.strip()
        if item:
            items.append(item)
    return items


def parse_skill(text: str, source: str) -> Skill:
    """Read one skill file; a malformed one raises with the file's name and what is wrong."""
    # Windows editors save a byte order mark, and a stray space after --- is invisible.
    lines = text.lstrip("﻿").replace("\r\n", "\n").split("\n")
    if lines[0].strip() != "---":
        raise ValueError(f"{source}: a skill starts with a --- header")
    header_end = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            header_end = index
            break
    if header_end is None:
        raise ValueError(f"{source}: the header has no closing ---")

    header = {}
    for line in lines[1:header_end]:
        if not line.strip():
            continue
        key, separator, value = line.partition(":")
        key = key.strip()
        if not separator or key not in HEADER_FIELDS:
            raise ValueError(f"{source}: unknown header line {line!r}")
        header[key] = value.strip()

    name = header.get("name", "")
    if not SKILL_NAME.fullmatch(name):
        raise ValueError(f"{source}: the name must be lower-case letters, digits, - or _, got {name!r}")
    summary = header.get("summary", "")
    if not summary:
        raise ValueError(f"{source}: the header needs a one-line summary")
    stages = frozenset(_split_list(header.get("stages", "")))
    unknown_stages = stages - STAGES
    if not stages or unknown_stages:
        raise ValueError(f"{source}: stages must be some of {sorted(STAGES)}, got {header.get('stages')!r}")

    body = "\n".join(lines[header_end + 1:]).strip()
    if not body:
        raise ValueError(f"{source}: the skill has no body")

    return Skill(name=name, summary=summary, stages=stages, body=body)


def load_skills(skills_dir: Path = SKILLS_DIR, strict: bool = False) -> list[Skill]:
    """Every skill in the folder, sorted by name so the same pick renders the same text.

    A file that is not a valid skill is logged and left out. ``strict`` raises instead, which is
    how the tests load the shipped skills, so a typo fails there.
    """
    by_name = {}
    for skill_file in sorted(skills_dir.glob("*.md")):
        if skill_file.name == GUIDE_FILE:
            continue
        try:
            text = skill_file.read_text(encoding="utf-8")
            skill = parse_skill(text, skill_file.name)
            if skill.name in by_name:
                raise ValueError(f"{skill_file.name}: duplicate skill name {skill.name!r}")
        except (OSError, ValueError) as error:
            if strict:
                raise
            logger.error("Skill left out: %s", error)
            continue
        by_name[skill.name] = skill
    return sorted(by_name.values(), key=lambda skill: skill.name)


def render_skills(skills: list[Skill]) -> str:
    """The text the model reads for the picked skills; empty when none were picked."""
    if not skills:
        return ""
    sections = ["## SKILLS FOR THIS WORK\nGuidance for the kinds of work this request involves."]
    for skill in skills:
        sections.append(f"### {skill.name}\n{skill.body}")
    return "\n\n".join(sections)


def _names_in_answer(answer: str) -> list[str]:
    """What a picker reply lists: one entry per line or between commas, list markers removed.

    Only a whole entry counts. A skill's name inside a sentence is not a pick: "NONE, the work
    is not a page-design" must not choose the page-design skill.
    """
    names = []
    for line in answer.splitlines():
        for entry in line.split(","):
            entry = _LIST_MARKER.sub("", entry)
            # A reply that repeats the menu line gives "name: what it is for".
            entry = entry.split(":", 1)[0]
            entry = entry.strip(" \t`*\"'.").lower()
            if entry:
                names.append(entry)
    return names


def pick_skills(work: str, stage: str, ask, skills: list[Skill] | None = None,
                limit: int = MAX_PICKED) -> list[Skill]:
    """The skills for ``stage`` that a picker call judges to fit ``work``.

    ``ask(system, prompt)`` makes the call and returns its text; an empty answer picks nothing.
    """
    if skills is None:
        skills = load_skills()
    candidates = [skill for skill in skills if stage in skill.stages]
    if not str(work or "").strip() or not candidates:
        return []
    menu = "\n".join(f"- {skill.name}: {skill.summary}" for skill in candidates)
    answer = ask(PICKER_SYSTEM, f"Work:\n{work.strip()}\n\nGuides:\n{menu}") or ""
    by_name = {skill.name: skill for skill in candidates}
    picked = [by_name[name] for name in dict.fromkeys(_names_in_answer(answer)) if name in by_name]
    return picked[:limit]


def declare_work(work: str, stage: str, ask, given: set[str] | None = None) -> str:
    """declare_work's answer: the text of the skills that fit the described work in this phase.

    ``given`` holds the names already returned in this phase. A skill is sent once, so a model
    that calls again does not pile the same guidance into the conversation.
    """
    work = str(work or "").strip()
    if not work:
        return "SKILLS_FAILED: describe the work in a sentence or two: what you will do, and how."
    picked = pick_skills(work, stage, ask)
    if not picked:
        return "No guidance fits that work; carry on."
    if given is None:
        given = set()
    new_skills = [skill for skill in picked if skill.name not in given]
    if not new_skills:
        return "The guidance for that work was already given above; carry on."
    given.update(skill.name for skill in new_skills)
    return render_skills(new_skills)
