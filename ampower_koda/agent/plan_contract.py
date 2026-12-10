"""(Utility file) Validate and render structured implementation plans."""

from __future__ import annotations

import copy
import difflib
import posixpath
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field


MAX_PLAN_TASKS = 12
MAX_TASK_CONTEXT_REFS = 6
VALID_ACTIONS = {"MODIFY", "CREATE", "DELETE"}
_TASK_ID = re.compile(r"TODO [1-9][0-9]*")
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")


PLAN_JSON_SCHEMA = {
    "title": "ImplementationPlan",
    "description": "A complete, reviewable implementation plan.",
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "overview": {"type": "string"},
        "scope": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "in": {"type": "array", "items": {"type": "string"}},
                "out": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["in", "out"],
        },
        "assumptions": {"type": "array", "items": {"type": "string"}},
        "risks": {"type": "array", "items": {"type": "string"}},
        "tasks": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "goal": {"type": "string"},
                    "description": {"type": "string"},
                    "action": {"type": "string", "enum": ["MODIFY", "CREATE", "DELETE"]},
                    "files": {"type": "array", "items": {"type": "string"}},
                    "context_refs": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "path": {"type": "string"},
                                "start": {"type": "integer"},
                                "end": {"type": "integer"},
                                "symbol": {"type": "string"},
                                "why": {"type": "string"},
                            },
                            "required": ["path", "start", "end", "symbol", "why"],
                        },
                    },
                    "acceptance_criteria": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "depends_on": {"type": "array", "items": {"type": "string"}},
                },
                "required": [
                    "id", "title", "goal", "description", "action", "files",
                    "context_refs", "acceptance_criteria", "depends_on",
                ],
            },
        },
    },
    "required": ["overview", "scope", "assumptions", "risks", "tasks"],
}


PLAN_PATCH_OPS = ("set_action", "add_file", "remove_file", "add_context_ref", "remove_context_ref")

PLAN_PATCH_SCHEMA = {
    "title": "PlanPatch",
    "description": (
        "Edits that repair a rejected plan in place. Every edit names the op and "
        "only the fields that op reads; leave the rest empty (\"\", [], 0)."
    ),
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "op": {
                        "type": "string",
                        "enum": list(PLAN_PATCH_OPS),
                        "description": (
                            "set_action(task_id, value MODIFY|CREATE|DELETE). "
                            "add_file(task_id, path). "
                            "remove_file(task_id, path). "
                            "add_context_ref(task_id, path, start, end, symbol, why). "
                            "remove_context_ref(task_id, path)."
                        ),
                    },
                    "task_id": {"type": "string", "description": "TODO N."},
                    "path": {"type": "string"},
                    "value": {"type": "string"},
                    "start": {"type": "integer"},
                    "end": {"type": "integer"},
                    "symbol": {"type": "string"},
                    "why": {"type": "string"},
                },
                "required": ["op", "task_id", "path", "value", "start", "end", "symbol", "why"],
            },
        },
    },
    "required": ["edits"],
}


class PlanValidationError(ValueError):
    """Raised when a plan cannot safely be approved."""

    def __init__(self, issues: list[str]):
        self.issues = [str(issue) for issue in issues if str(issue).strip()]
        super().__init__("; ".join(self.issues) or "Invalid structured plan")


def _check_keys(value: dict, required: set[str], label: str, issues: list[str]) -> None:
    for key in sorted(required - set(value)):
        issues.append(f"{label}: {key} is required")
    for key in sorted(set(value) - required):
        issues.append(f"{label}: unexpected field {key}")


def _text(value, label: str, issues: list[str], *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        issues.append(f"{label} must be a string")
        return ""
    result = value.strip()
    if not result and not allow_empty:
        issues.append(f"{label} must not be empty")
    return result


def _string_list(value, label: str, issues: list[str], *, required: bool = False) -> list[str]:
    if not isinstance(value, list):
        issues.append(f"{label} must be an array of strings")
        return []
    result: list[str] = []
    for index, item in enumerate(value):
        text = _text(item, f"{label}[{index}]", issues)
        if text:
            if text in result:
                issues.append(f"{label}: duplicate value {text}")
            else:
                result.append(text)
    if required and not result:
        issues.append(f"{label} must not be empty")
    return result


def _path(value, label: str, issues: list[str]) -> str:
    path = _text(value, label, issues).replace("\\", "/")
    if not path:
        return ""
    if path.startswith("/") or _WINDOWS_DRIVE.match(path):
        issues.append(f"{label} must be relative to the target app")
        return ""
    if ".." in path.split("/"):
        issues.append(f"{label} cannot contain parent traversal")
        return ""
    normalized = posixpath.normpath(path)
    if normalized in ("", "."):
        issues.append(f"{label} must name a file")
        return ""
    return normalized.removeprefix("./")


def _line_number(value, label: str, issues: list[str]) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        issues.append(f"{label} must be a non-negative integer")
        return 0
    return value


def _task(raw, index: int, issues: list[str]) -> dict:
    label = f"task {index + 1}"
    task_keys = {
        "id", "title", "goal", "description", "action", "files",
        "context_refs", "acceptance_criteria", "depends_on",
    }
    if not isinstance(raw, dict):
        issues.append(f"{label} must be an object")
        return {}
    _check_keys(raw, task_keys, label, issues)

    task_id = _text(raw.get("id"), f"{label}.id", issues)
    if task_id and not _TASK_ID.fullmatch(task_id):
        issues.append(f"{label}.id must use the format TODO N")
    action = _text(raw.get("action"), f"{label}.action", issues)
    if action and action not in VALID_ACTIONS:
        issues.append(f"{label}.action must be MODIFY, CREATE or DELETE")

    files = _string_list(raw.get("files"), f"{label}.files", issues, required=True)
    files = [_path(path, f"{label}.files[{i}]", issues) for i, path in enumerate(files)]
    files = [path for path in files if path]
    if len(files) != len(set(files)):
        issues.append(f"{label}.files contains duplicate paths")

    raw_refs = raw.get("context_refs")
    refs: list[dict] = []
    if not isinstance(raw_refs, list):
        issues.append(f"{label}.context_refs must be an array")
    else:
        if not raw_refs:
            issues.append(f"{label}.context_refs must not be empty")
        if len(raw_refs) > MAX_TASK_CONTEXT_REFS:
            issues.append(f"{label}.context_refs allows at most {MAX_TASK_CONTEXT_REFS} entries")
        for ref_index, raw_ref in enumerate(raw_refs):
            ref_label = f"{label}.context_refs[{ref_index}]"
            if not isinstance(raw_ref, dict):
                issues.append(f"{ref_label} must be an object")
                continue
            _check_keys(raw_ref, {"path", "start", "end", "symbol", "why"}, ref_label, issues)
            start = _line_number(raw_ref.get("start"), f"{ref_label}.start", issues)
            end = _line_number(raw_ref.get("end"), f"{ref_label}.end", issues)
            if bool(start) != bool(end):
                issues.append(f"{ref_label} must use two positive lines or two zeroes")
            if start and end and end < start:
                issues.append(f"{ref_label} ends before it starts")
            symbol = _text(raw_ref.get("symbol"), f"{ref_label}.symbol", issues, allow_empty=True)
            why = _text(raw_ref.get("why"), f"{ref_label}.why", issues, allow_empty=True)
            if not symbol and not why:
                issues.append(f"{ref_label} requires symbol or why")
            refs.append({
                "path": _path(raw_ref.get("path"), f"{ref_label}.path", issues),
                "start": start,
                "end": end,
                "symbol": symbol,
                "why": why,
            })

    return {
        "id": task_id,
        "title": _text(raw.get("title"), f"{label}.title", issues),
        "goal": _text(raw.get("goal"), f"{label}.goal", issues),
        "description": _text(raw.get("description"), f"{label}.description", issues),
        "action": action,
        "files": files,
        "context_refs": refs,
        "acceptance_criteria": _string_list(
            raw.get("acceptance_criteria"), f"{label}.acceptance_criteria", issues, required=True
        ),
        "depends_on": _string_list(raw.get("depends_on"), f"{label}.depends_on", issues),
    }


def validate_plan(raw) -> dict:
    """Validate and dependency-order a complete plan.

    Structure only: a task's ``files`` are a starting point, not a write
    permission, so paths are never checked against the disk here.
    """
    issues: list[str] = []
    root_keys = {"overview", "scope", "assumptions", "risks", "tasks"}
    if not isinstance(raw, dict):
        raise PlanValidationError(["plan must be an object"])
    _check_keys(raw, root_keys, "plan", issues)

    scope_raw = raw.get("scope")
    if not isinstance(scope_raw, dict):
        issues.append("plan.scope must be an object")
        scope_raw = {}
    _check_keys(scope_raw, {"in", "out"}, "plan.scope", issues)

    raw_tasks = raw.get("tasks")
    tasks: list[dict] = []
    if not isinstance(raw_tasks, list):
        issues.append("plan.tasks must be an array")
    else:
        if not raw_tasks:
            issues.append("plan.tasks must not be empty")
        if len(raw_tasks) > MAX_PLAN_TASKS:
            issues.append(f"at most {MAX_PLAN_TASKS} tasks are allowed")
        for index, raw_task in enumerate(raw_tasks):
            task = _task(raw_task, index, issues)
            if task:
                tasks.append(task)

    plan = {
        "overview": _text(raw.get("overview"), "plan.overview", issues),
        "scope": {
            "in": _string_list(scope_raw.get("in"), "plan.scope.in", issues),
            "out": _string_list(scope_raw.get("out"), "plan.scope.out", issues),
        },
        "assumptions": _string_list(raw.get("assumptions"), "plan.assumptions", issues),
        "risks": _string_list(raw.get("risks"), "plan.risks", issues),
        "tasks": tasks,
    }
    id_to_index: dict[str, int] = {}
    for index, task in enumerate(tasks):
        key = task["id"].casefold()
        if key in id_to_index:
            issues.append(f"{task['id']}: duplicate task id")
        elif key:
            id_to_index[key] = index
    expected_ids = {f"todo {index}" for index in range(1, len(tasks) + 1)}
    if set(id_to_index) != expected_ids:
        issues.append("task ids must be the contiguous sequence TODO 1 through TODO N")

    dependencies: dict[int, set[int]] = {}
    for index, task in enumerate(tasks):
        dependencies[index] = set()
        for dependency in task["depends_on"]:
            dep_index = id_to_index.get(dependency.casefold())
            if dep_index is None:
                issues.append(f"{task['id']}: unknown dependency {dependency}")
            elif dep_index == index:
                issues.append(f"{task['id']}: task cannot depend on itself")
            else:
                dependencies[index].add(dep_index)

    def depends_transitively(task_index: int, target_index: int) -> bool:
        pending_deps = list(dependencies.get(task_index, set()))
        seen: set[int] = set()
        while pending_deps:
            dependency = pending_deps.pop()
            if dependency == target_index:
                return True
            if dependency not in seen:
                seen.add(dependency)
                pending_deps.extend(dependencies.get(dependency, set()))
        return False

    for left in range(len(tasks)):
        for right in range(left + 1, len(tasks)):
            shared = set(tasks[left]["files"]) & set(tasks[right]["files"])
            if shared and not (
                depends_transitively(left, right) or depends_transitively(right, left)
            ):
                issues.append(
                    f"{tasks[left]['id']} and {tasks[right]['id']} both own "
                    f"{sorted(shared)[0]} but have no dependency ordering"
                )

    ordered: list[int] = []
    placed: set[int] = set()
    pending = list(range(len(tasks)))
    while pending:
        ready = [index for index in pending if dependencies[index] <= placed]
        if not ready:
            ids = ", ".join(tasks[index]["id"] or str(index + 1) for index in pending)
            issues.append(f"dependency cycle involving: {ids}")
            break
        for index in ready:
            ordered.append(index)
            placed.add(index)
            pending.remove(index)

    if issues:
        raise PlanValidationError(issues)
    plan["tasks"] = [tasks[index] for index in ordered]
    return plan


def plan_to_markdown(plan: dict) -> str:
    """Create the complete plan consumed by the current whole-plan executor."""
    lines: list[str] = []
    if plan.get("overview"):
        lines.append(f"## Overview\n{plan['overview']}")
    scope = plan.get("scope") or {}
    if scope.get("in") or scope.get("out"):
        block = ["## Scope"]
        if scope.get("in"):
            block.extend(["**In scope:**", *[f"- {item}" for item in scope["in"]]])
        if scope.get("out"):
            block.extend(["", "**Out of scope:**", *[f"- {item}" for item in scope["out"]]])
        lines.append("\n".join(block))
    if plan.get("assumptions"):
        lines.append("## Assumptions\n" + "\n".join(f"- {item}" for item in plan["assumptions"]))
    if plan.get("tasks"):
        block = ["## Tasks"]
        for task in plan["tasks"]:
            files = ", ".join(f"`{path}`" for path in task["files"])
            depends = ", ".join(task["depends_on"])
            entry = [
                f"### {task['id']} — {task['title']} ({task['action']})",
                f"**Goal:** {task['goal']}", task["description"], f"**Files:** {files}",
            ]
            refs = []
            for ref in task["context_refs"]:
                span = (
                    f"lines {ref['start']}-{ref['end']}"
                    if ref["start"] and ref["end"] else "whole file"
                )
                detail = ref["why"] or ref["symbol"]
                refs.append(f"- `{ref['path']}` ({span})" + (f" — {detail}" if detail else ""))
            entry.append("**Relevant context:**\n" + "\n".join(refs))
            entry.append(
                "**Acceptance criteria:**\n"
                + "\n".join(f"- {criterion}" for criterion in task["acceptance_criteria"])
            )
            if depends:
                entry.append(f"**Depends on:** {depends}")
            block.append("\n\n".join(entry))
        lines.append("\n\n".join(block))
    if plan.get("risks"):
        lines.append("## Risks\n" + "\n".join(f"- {item}" for item in plan["risks"]))
    return "\n\n".join(lines).strip()


# Repair: patch a rejected plan instead of regenerating it

@dataclass(frozen=True, slots=True)
class PatchResult:
    """The patched plan plus what did not apply, for the next repair round."""

    plan: dict
    applied: int = 0
    rejected: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class ScopeCompletion:
    plan: dict
    repairs: tuple[str, ...] = ()


def _canonicalize_task_paths(tasks: list[dict], path_exists: Callable[[str], bool], *,
                             prefix: str, start: int = 0,
                             task_id: str = "") -> list[tuple[str, dict[str, str]]]:
    """Remove one proven-redundant app prefix from task paths in place."""
    changed = []
    for index, task in enumerate(tasks):
        if index < start or (task_id and task["id"] != task_id):
            continue
        replacements = {}
        for path in [*task["files"], *[ref["path"] for ref in task["context_refs"]]]:
            if path_exists(path):
                continue
            if not path.startswith(prefix):
                continue
            candidate = path[len(prefix):]
            if candidate and path_exists(candidate):
                replacements[path] = candidate
        if not replacements:
            continue
        task["files"] = [replacements.get(path, path) for path in task["files"]]
        for ref in task["context_refs"]:
            ref["path"] = replacements.get(ref["path"], ref["path"])
        changed.append((task["id"], replacements))
    return changed


def _did_you_mean(path: str, suggest: Callable[[str], list[str]] | None) -> str:
    suggestions = suggest(path) if suggest else []
    if not suggestions:
        return ""
    return f" Did you mean: {', '.join(suggestions)}?"


def _unresolved_path_issues(tasks: list[dict], path_exists: Callable[[str], bool],
                            suggest: Callable[[str], list[str]] | None, accepted: frozenset[str]) -> list[str]:
    """Context references, and files of MODIFY or DELETE tasks, that neither exist nor come
    from an earlier dependency. ``tasks`` are in dependency order; ``accepted`` paths pass."""
    issues = []
    supplied_by_task: dict[str, set[str]] = {}
    for task in tasks:
        supplied = set().union(*(supplied_by_task.get(dependency.casefold(), set())
                                 for dependency in task['depends_on']))
        known = accepted | supplied
        for ref in task['context_refs']:
            if ref['path'] not in known and not path_exists(ref['path']):
                issues.append(f"{task['id']}: context reference {ref['path']!r} does not exist."
                              f"{_did_you_mean(ref['path'], suggest)} "
                              "Use the exact verified path from the codebase findings.")
        if task['action'] in ("MODIFY", "DELETE"):
            for path in task['files']:
                if path not in known and not path_exists(path):
                    issues.append(f"{task['id']}: {task['action']} file {path!r} does not exist."
                                  f"{_did_you_mean(path, suggest)} "
                                  "Use the exact existing path, or make the task CREATE if the file is new.")
        supplied_by_task[task['id'].casefold()] = set(task['files']) | supplied
    return issues


def ground_plan_references(plan: dict, path_exists: Callable[[str], bool], *, app_name: str,
                           suggest: Callable[[str], list[str]] | None = None,
                           accepted: frozenset[str] = frozenset()) -> dict:
    """Resolve a proven package-root mismatch before the plan is approved.

    New destinations remain advisory. Existing context references, and the files
    of a MODIFY or DELETE task, must resolve or be supplied by an earlier
    dependency; ``suggest(path)`` names the nearest existing files for the error.
    A proven root correction on a peer also applies to a new sibling under that
    same root, never to unrelated paths. ``accepted`` paths (an amended plan's
    approved ones) are neither rewritten nor checked again.
    """
    result = copy.deepcopy(plan)
    prefix = app_name.strip('/') + '/' if app_name else ''
    transforms: dict[str, set[str]] = {}
    replacements = {}
    for task in result['tasks']:
        for ref in task['context_refs']:
            source = ref['path']
            if path_exists(source) or not prefix:
                continue
            candidates = {prefix + source}
            if source.startswith(prefix):
                candidates.add(source[len(prefix):])
            found = [p for p in candidates if path_exists(p)]
            if len(found) != 1:
                continue
            target = found[0]
            replacements[source] = target
            if target == prefix + source:
                old_root = source.split('/')[0] + '/'
                transforms.setdefault(old_root, set()).add(prefix + old_root)
            elif source == prefix + target:
                # Keep the next directory in the key so a correction for
                # app/public/... cannot rewrite app/doctype/... as a side effect.
                new_root = target.split('/')[0] + '/'
                transforms.setdefault(prefix + new_root, set()).add(new_root)
    def resolve(path):
        if path in accepted or path_exists(path):
            return path
        if path in replacements:
            return replacements[path]
        matches = {next(iter(targets)) + path[len(root):]
                   for root, targets in transforms.items()
                   if len(targets) == 1 and path.startswith(root)}
        return next(iter(matches)) if len(matches) == 1 else path
    for task in result['tasks']:
        task['files'] = [resolve(p) for p in task['files']]
        for ref in task['context_refs']:
            ref['path'] = resolve(ref['path'])
    issues = _unresolved_path_issues(result['tasks'], path_exists, suggest, accepted)
    if issues:
        raise PlanValidationError(issues)
    # Root corrections may reveal duplicate paths/dependency conflicts.
    return validate_plan(result)


def complete_rename_file_scope(
    plan: dict, path_exists: Callable[[str], bool], *, app_name: str = "", start: int = 0, task_id: str = "",
) -> ScopeCompletion:
    """Complete the file inventory for an explicit rename already in the plan.

    Recognize only a direct `Rename/Move <known source> to <destination>`
    instruction in approved task text. Blocker reports are never authority for
    new paths. Ambiguous prose, existing destinations, and conflicting exclusions
    stay with ordinary plan repair. This function changes no files or criteria.
    """
    result = copy.deepcopy(plan)
    notices = []
    prefix = app_name.rstrip("/") + "/" if app_name else ""
    if prefix:
        for changed_task, replacements in _canonicalize_task_paths(
            result.get("tasks", []), path_exists, prefix=prefix, start=start, task_id=task_id,
        ):
            notices.append(
                f"{changed_task}: removed redundant app prefix from "
                + ", ".join(f"{source} -> {target}" for source, target in replacements.items())
            )
    target = r'''(?:`([^`\r\n]+)`|"([^"\r\n]+)"|'([^'\r\n]+)'|((?:[\w.@+-]+/)*[\w@+()-][\w.@+()-]*\.[A-Za-z0-9]{1,10}))(?=$|[\s,;.])'''
    for index, task in enumerate(result.get("tasks", [])):
        if index < start or (task_id and task["id"] != task_id):
            continue
        known = dict.fromkeys([*task["files"], *[ref["path"] for ref in task["context_refs"]]])
        texts = [task["description"], task["goal"], *task["acceptance_criteria"]]
        pairs = set()
        for source in known:
            if not path_exists(source):
                continue
            # Prose often includes the app name, while `files` is app-relative.
            # Strip it only when the known source proves that prefix redundant.
            aliases = [(source, "")]
            if prefix and not path_exists(prefix + source):
                aliases.append((prefix + source, prefix))
            for displayed_source, redundant_prefix in aliases:
                instruction = re.compile(
                    r"^\s*(?:[-*]\s+)?(?i:rename|move)\s+(?:(?i:the|existing|file|script|from)\s+)*"
                    + r"[`\"']?" + re.escape(displayed_source) + r"[`\"']?\s+(?i:to|as)\s+" + target,
                )
                for text in texts:
                    for line in text.splitlines():
                        line = re.sub(r"\\([_*`])", r"\1", line)
                        match = instruction.match(line)
                        if not match or re.search(r"\b(?:not|never|instead)\b", line, re.IGNORECASE):
                            continue
                        destination = next(part for part in match.groups() if part is not None)
                        if redundant_prefix:
                            if not destination.startswith(redundant_prefix):
                                continue
                            destination = destination[len(redundant_prefix):]
                        issues = []
                        canonical = _path(destination, "rename destination", issues)
                        if issues or destination.endswith(("/", "\\")) or not canonical or canonical == source:
                            continue
                        if path_exists(canonical):
                            continue
                        excluded = plan.get("scope", {}).get("out", [])
                        if any(source in item or canonical in item or re.search(r"\brenam\w*\b", item, re.IGNORECASE)
                               for item in excluded):
                            continue
                        pairs.add((source, canonical))
        if len(pairs) != 1:
            continue
        source, destination = next(iter(pairs))
        missing = [path for path in (source, destination) if path not in task["files"]]
        if not missing and task["action"] == "CREATE":
            continue
        task["files"].extend(missing)
        task["action"] = "CREATE"
        notices.append(f"{task['id']}: completed declared rename scope {source} -> {destination}")
    return ScopeCompletion(plan=result, repairs=tuple(notices))


def apply_plan_patch(plan: dict, patch: dict) -> PatchResult:
    """Apply plan-domain edits to the raw plan the model produced.

    Works on the *unvalidated* dict so ``validate_plan`` runs again in full
    afterwards; this function checks only what it needs to locate the target.
    An edit that cannot be applied is reported, not raised: the loop feeds the
    reports back with the remaining validation issues, and the model gets one
    combined list rather than a crash on its first slip.
    """
    result = copy.deepcopy(plan) if isinstance(plan, dict) else {}
    tasks = result.get("tasks")
    if not isinstance(tasks, list):
        return PatchResult(plan=result, rejected=("patch: plan.tasks is not a list; cannot patch",))
    edits = patch.get("edits") if isinstance(patch, dict) else None
    if not isinstance(edits, list):
        return PatchResult(plan=result, rejected=("patch: no edits array returned",))

    applied = 0
    rejected: list[str] = []
    for number, edit in enumerate(edits, start=1):
        try:
            _apply_edit(result, edit if isinstance(edit, dict) else {})
            applied += 1
        except (_EditError, ValueError, TypeError) as exc:
            op = edit.get("op", "?") if isinstance(edit, dict) else "?"
            rejected.append(f"patch edit {number} ({op}): {exc}")
    return PatchResult(plan=result, applied=applied, rejected=tuple(rejected))


class _EditError(ValueError):
    pass


def _find_task(tasks: list, task_id: str) -> dict:
    wanted = (task_id or "").strip().casefold()
    for task in tasks:
        if isinstance(task, dict) and str(task.get("id", "")).strip().casefold() == wanted:
            return task
    raise _EditError(f"unknown task {task_id!r}")


def _as_list(task: dict, key: str) -> list:
    value = task.get(key)
    if not isinstance(value, list):
        value = []
        task[key] = value
    return value


def _apply_edit(plan: dict, edit: dict) -> None:
    op = str(edit.get("op") or "")
    if op not in PLAN_PATCH_OPS:
        raise _EditError(f"unknown op {op!r}")
    task = _find_task(plan["tasks"], str(edit.get("task_id") or ""))
    if op == "set_action":
        task["action"] = str(edit.get("value") or "").strip().upper()
        return
    path = str(edit.get("path") or "").strip()
    if not path:
        raise _EditError(f"{op} needs path")
    if op == "add_file":
        files = _as_list(task, "files")
        if path not in files:
            files.append(path)
    elif op == "remove_file":
        files = _as_list(task, "files")
        if path not in files:
            raise _EditError(f"{path!r} not in files")
        files.remove(path)
    elif op == "add_context_ref":
        _as_list(task, "context_refs").append({
            "path": path,
            "start": int(edit.get("start") or 0),
            "end": int(edit.get("end") or 0),
            "symbol": str(edit.get("symbol") or ""),
            "why": str(edit.get("why") or ""),
        })
    else:
        refs = _as_list(task, "context_refs")
        kept = [r for r in refs if not (isinstance(r, dict) and r.get("path") == path)]
        if len(kept) == len(refs):
            raise _EditError(f"{path!r} not in context_refs")
        task["context_refs"] = kept


def _path_key(path: str) -> str:
    return re.sub(r"[\s_\-]+", "", path.replace("\\", "/").casefold())


def nearest_paths(path: str, candidates: Iterable[str], *, limit: int = 3) -> list[str]:
    """Existing files a planner most likely meant by ``path``.

    Spaces, underscores and hyphens are ignored, so ``sales_invoice.js`` finds
    ``sales _invoice.js``; a bare suffix finds its prefixed form. Ranked, and
    cut off below a similarity a human would still call "the same file".
    """
    wanted = _path_key(path)
    if not wanted:
        return []
    wanted_base = wanted.rsplit("/", 1)[-1]
    scored: list[tuple[float, str]] = []
    for candidate in candidates:
        key = _path_key(candidate)
        if not key:
            continue
        if key == wanted:
            score = 1.0
        elif key.endswith("/" + wanted) or wanted.endswith("/" + key):
            score = 0.95
        else:
            ratio = difflib.SequenceMatcher(None, wanted, key).ratio()
            base = key.rsplit("/", 1)[-1]
            score = 0.85 + ratio * 0.1 if base == wanted_base else ratio
        if score >= 0.75:
            scored.append((score, candidate))
    scored.sort(key=lambda item: (-item[0], len(item[1]), item[1]))
    return [candidate for _, candidate in scored[:limit]]


def repair_feedback(issues: Iterable[str]) -> str:
    """The message that asks the planner to fix a rejected plan: every validation issue, verbatim."""
    lines = ["Validation rejected the plan. Issues:"]
    lines.extend(f"- {issue}" for issue in issues)
    lines.append("")
    lines.append(
        "Use paths exactly as they exist on disk, character for character. If the "
        "mismatch between a planned path and the real file is itself the defect "
        "being fixed, keep the task and plan the rename or CREATE explicitly "
        "instead of pointing the task at the wrong file."
    )
    lines.append(
        "Return only the edits that resolve these issues, as PlanPatch edits. "
        "Do not restate or rewrite tasks that are not affected."
    )
    return "\n".join(lines)
