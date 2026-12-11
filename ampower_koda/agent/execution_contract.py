"""Framework-independent contracts and change evidence for execution."""

import difflib
import hashlib
import io
import json
from pathlib import Path

from ampower_koda.agent.plan_contract import PlanValidationError, validate_plan


def load_plan(value) -> dict:
    if not value:
        raise PlanValidationError([
            "This request has no structured plan. Generate a new plan before execution."
        ])
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError) as exc:
            raise PlanValidationError(["Structured plan must contain valid JSON."]) from exc
    return validate_plan(value)


def read_snapshot(path: str) -> str | None:
    """None distinguishes a missing file from an existing empty file."""
    file = Path(path)
    if not file.exists():
        return None
    return file.read_bytes().decode("utf-8", errors="surrogateescape")


def revision(content: str | None) -> str:
    return "missing" if content is None else hashlib.sha256(
        content.encode("utf-8", errors="surrogateescape")
    ).hexdigest()


def file_lines(content: str, keepends: bool = False) -> list[str]:
    """Lines split where read_file splits them: at \\n, \\r\\n and \\r only.

    str.splitlines also splits on \\f, \\v, \\x85, \\u2028 and \\u2029, so its line
    numbers would disagree with the ones read_file shows and accepts.
    """
    lines = io.StringIO(content, newline="").readlines()
    if keepends:
        return lines
    return [line.rstrip("\r\n") for line in lines]


def _diff_marker(shown: int, total: int) -> str:
    return f"[Diff truncated after diff line {shown} of {total}; read the current file with tools.]\n"


def _head(lines: list[str], budget: int, marker) -> str:
    """The leading lines that fit the budget with ``marker(shown, total)``, cut on a line boundary.

    "" when not even one line fits.
    """
    total = len(lines)
    # The marker for all lines shown is the longest, so whichever marker is used fits.
    line_budget = budget - len(marker(total, total))
    head_lines = []
    used = 0
    for line in lines:
        if used + len(line) > line_budget:
            break
        head_lines.append(line)
        used += len(line)
    if not head_lines:
        return ""
    return "".join(head_lines) + marker(len(head_lines), total)


def change_evidence(before: dict, read_current, *, limit: int = 20000) -> tuple[list, str]:
    """Compare real file content, including new/empty files and reverted edits.

    Headers and markers count against ``limit``; once it is spent, each changed file
    still gets its header.
    """
    changes = []
    blocks = []
    remaining = limit
    for path, original in before.items():
        current = read_current(path)
        if original == current:
            continue
        change = {
            "path": path, "before": revision(original), "after": revision(current),
            "summary": "Deleted" if current is None else ("Created" if original is None else "Modified"),
        }
        changes.append(change)
        header = f"\n### {path} ({change['summary']})\nSHA256 {change['before']} -> {change['after']}\n"
        # Every file keeps its manifest entry even when the budget runs out.
        remaining = max(remaining - len(header), 0)
        if original is None and current is not None:
            # A new file whole, numbered so findings can cite path:line without reading it again.
            numbered_lines = [f"{number:>5} | {line}\n" for number, line in enumerate(file_lines(current), 1)]
            numbered = "".join(numbered_lines)
            if len(numbered) <= remaining:
                remaining -= len(numbered)
                blocks.append(header + numbered)
                continue
            # A slice would be read again in full anyway; leave the budget to the files after it.
            stub = f"[New file, {len(numbered_lines)} lines, too large for this block: read it with read_file.]\n"
            remaining -= len(stub)
            blocks.append(header + stub)
            continue
        diff_lines = list(difflib.unified_diff(
            file_lines(original or "", keepends=True),
            file_lines(current or "", keepends=True),
            fromfile=f"a/{path}", tofile=f"b/{path}",
        ))
        diff = "".join(diff_lines)
        if len(diff) <= remaining:
            remaining -= len(diff)
            blocks.append(header + diff)
            continue
        portion = _head(diff_lines, remaining, _diff_marker)
        if not portion:
            portion = _diff_marker(0, len(diff_lines))
        remaining -= len(portion)
        blocks.append(header + portion)
    return changes, "".join(blocks) or "No net file changes."


def renamed_sources(file_moves: list[dict], read_current) -> set[str]:
    """Missing sources are intentional only when a recorded move still has a destination.

    Follow chains because a file may be renamed more than once before final
    integration. Cycles with no surviving file never excuse missing paths.
    """
    destinations = {move["source"]: move["destination"] for move in file_moves
                    if move.get("source") and move.get("destination")}
    allowed = set()
    for source in destinations:
        if read_current(source) is not None:
            continue
        path, visited = source, {source}
        while path in destinations:
            path = destinations[path]
            if read_current(path) is not None:
                allowed.add(source)
                break
            if path in visited:
                break
            visited.add(path)
    return allowed


def extract_json_object(text: str, required_key: str, accept=None) -> dict | None:
    """Pull a top-level JSON object holding ``required_key`` out of a model's reply.

    The whole reply, fenced blocks and prose are scanned alike. Objects nested in
    another are never candidates: a record quoted in the reply, such as
    ``{"message": {"status": "Paid"}}``, can hold the same key. The last object
    ``accept`` approves wins; when none is approved, the last object holding the key.
    """
    text = text or ""
    decoder = json.JSONDecoder()
    last_accepted = None
    last_holding_key = None
    position = text.find("{")
    while position != -1:
        try:
            parsed, end = decoder.raw_decode(text, position)
        except ValueError:
            position = text.find("{", position + 1)
            continue
        if isinstance(parsed, dict) and required_key in parsed:
            last_holding_key = parsed
            if accept is None or accept(parsed):
                last_accepted = parsed
        # Continue after the object, so nothing nested in it is considered.
        position = text.find("{", end)
    if last_accepted is not None:
        return last_accepted
    return last_holding_key


def _report_problem(payload: dict) -> str:
    """Why a parsed completion report is not usable, or "" when it is."""
    if payload.get("status") not in ("complete", "blocked"):
        return 'The "status" field must be exactly "complete" or "blocked".'
    if not isinstance(payload.get("summary"), str) or not payload["summary"].strip():
        return 'The "summary" field must be a non-empty string.'
    for key in ("behavior", "verification", "unverified"):
        values = payload.get(key)
        if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
            return f'The "{key}" field must be a list of non-empty strings (use [] when there are none).'
    if payload["status"] == "complete" and not payload["behavior"]:
        return 'A "complete" report must list at least one entry under "behavior".'
    return ""


def _is_usable_report(payload: dict) -> bool:
    return not _report_problem(payload)


def _parse_completion_report(text: str) -> tuple[dict, str]:
    """Return the canonical report and why parsing failed, if it did."""
    payload = extract_json_object(text, "status", accept=_is_usable_report)
    if payload is None:
        return {}, ('The reply holds no JSON object with a "status" field. Reply with only the JSON report: '
                    '{"status": "complete"|"blocked", "summary": "...", "behavior": [...], '
                    '"verification": [...], "unverified": [...]}.')
    problem = _report_problem(payload)
    if problem:
        return {}, problem
    return {
        key: payload[key]
        for key in ("status", "summary", "behavior", "verification", "unverified")
    }, ""


def completion_report_problem(text: str) -> str:
    """Why ``text`` is not a usable completion report, or "" when it is."""
    return _parse_completion_report(text)[1]


def completion_report(text: str) -> dict:
    """An explicit completion report is a claim, not independent verification."""
    return _parse_completion_report(text)[0]


def _canonical_review_issues(value) -> list[str] | None:
    """Issue objects (``criterion``, ``severity``, ``issue``) or plain strings as text lines.

    None when an entry would have to be invented or dropped.
    """
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if not isinstance(value, list):
        return None
    issues = []
    for item in value:
        if isinstance(item, str) and item.strip():
            issues.append(item.strip())
            continue
        if isinstance(item, dict) and isinstance(item.get("issue"), str) and item["issue"].strip():
            criterion = item.get("criterion")
            severity = str(item.get("severity") or "").upper()
            prefix = (f"[{severity}] " if severity in BLOCKING_SEVERITIES + ADVISORY_SEVERITIES else "") + (
                f"Criterion {criterion}: " if type(criterion) is int else "")
            issues.append(prefix + item["issue"].strip())
            continue
        return None
    return issues


BLOCKING_SEVERITIES = ("P0", "P1")
ADVISORY_SEVERITIES = ("P2", "P3")


def _advisory_only(value) -> bool:
    """Whether every finding is explicitly marked P2/P3; one without a severity still blocks."""
    if not isinstance(value, list) or not value:
        return False
    return all(isinstance(item, dict) and str(item.get("severity", "")).upper() in ADVISORY_SEVERITIES
               for item in value)


def review_decision(payload, criteria: list[str]) -> tuple[str, str]:
    """Separate code defects from missing evidence; both remain fail-closed.

    Findings are ranked P0-P3. Only P0/P1 (the request does not work, data is
    wrong, a regression) send the task back; P2/P3 pass with the notes attached.
    """
    invalid = (
        "Invalid review result: return boolean review_passed, issues as an array of "
        '{"criterion", "severity", "issue"} objects, and evidence for every criterion.'
    )
    if not isinstance(payload, dict) or not isinstance(payload.get("review_passed"), bool):
        return "invalid", invalid
    raw_issues = payload.get("issues")
    issues = _canonical_review_issues(raw_issues)
    if issues is None:
        return "invalid", invalid
    payload = {**payload, "issues": issues}
    evidence = payload.get("evidence")
    if not isinstance(evidence, list) or len(evidence) != len(criteria):
        return "invalid", invalid
    seen, statuses = set(), set()
    for item in evidence:
        if not isinstance(item, dict):
            return "invalid", invalid
        index = item.get("criterion")
        if type(index) is not int or not 1 <= index <= len(criteria) or index in seen:
            return "invalid", invalid
        status = item.get("status")
        if status not in ("satisfied", "unmet", "unverified"):
            return "invalid", invalid
        if not isinstance(item.get("evidence"), str) or not item["evidence"].strip():
            return "invalid", invalid
        seen.add(index)
        statuses.add(status)
    advisory = _advisory_only(raw_issues)
    if payload["review_passed"]:
        if (issues and not advisory) or statuses - {"satisfied"}:
            return "invalid", "Invalid review result: pass contradicts unresolved issues or criteria."
        return "pass", json.dumps(payload, ensure_ascii=True)
    # Resolve unknowns before sending a complete set of concrete defects to repair.
    if "unverified" in statuses:
        return "needs_evidence", json.dumps(payload, ensure_ascii=True)
    if advisory:
        # A severity label never turns an unmet criterion into approval: ask for a consistent verdict.
        unmet = sorted(item["criterion"] for item in evidence if item["status"] == "unmet")
        if unmet:
            return "invalid", (
                "Invalid review result: criteria " + ", ".join(map(str, unmet)) + " are marked unmet, but every "
                'issue is P2/P3. An unmet criterion needs a P0/P1 issue; if only P2/P3 problems remain for it, '
                'mark it "satisfied" with its evidence.')
        return "pass", json.dumps({**payload, "review_passed": True,
                                   "advisory": "Only P2/P3 findings remain; recorded, not blocking."},
                                  ensure_ascii=True)
    # A P0/P1 finding may concern a regression or a wrong test rather than a criterion.
    blocking = any(issue.startswith(tuple(f"[{severity}]" for severity in BLOCKING_SEVERITIES)) for issue in issues)
    if blocking or (issues and "unmet" in statuses):
        return "repair", json.dumps(payload, ensure_ascii=True)
    return "invalid", invalid

