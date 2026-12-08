"""The skill loader, picker and declare_work. Needs no site.

Run with: bench --site <site> run-tests --module ampower_koda.agent.test_skills
or: python -m unittest ampower_koda.agent.test_skills (from the app folder)
"""

import tempfile
import unittest
from pathlib import Path

from ampower_koda.agent import skills

REPORT_SKILL = """---
name: script-report
summary: building a Script Report
stages: plan, implement
---
Reports return columns and data.
"""

REVIEW_SKILL = """---
name: review-data
summary: reviewing code that writes records
stages: review
---
A write needs a filter that cannot be empty.
"""

HOOKS_SKILL = """---
name: hooks
summary: changing hooks.py
stages: implement
---
Every dotted path must resolve.
"""


class FakePicker:
    """Stands in for the picker call: answers with fixed text and records what it was shown."""

    def __init__(self, answer):
        self.answer = answer
        self.prompts = []

    def __call__(self, system, prompt):
        self.prompts.append(prompt)
        return self.answer


class TestSkills(unittest.TestCase):
    def setUp(self):
        self.report = skills.parse_skill(REPORT_SKILL, "script-report.md")
        self.review = skills.parse_skill(REVIEW_SKILL, "review-data.md")
        self.hooks = skills.parse_skill(HOOKS_SKILL, "hooks.md")
        self.all_skills = [self.hooks, self.review, self.report]

    def names(self, selected):
        return [skill.name for skill in selected]

    def test_render_is_empty_without_skills(self):
        self.assertEqual(skills.render_skills([]), "")
        rendered = skills.render_skills([self.report])
        self.assertIn("### script-report\nReports return columns and data.", rendered)

    def test_malformed_header_raises(self):
        with self.assertRaises(ValueError):
            skills.parse_skill(REPORT_SKILL.replace("stages:", "stage:"), "typo.md")
        with self.assertRaises(ValueError):
            skills.parse_skill(REPORT_SKILL.replace("plan, implement", "planning"), "bad-stage.md")
        with self.assertRaises(ValueError):
            skills.parse_skill(REPORT_SKILL.replace("summary: building a Script Report\n", ""), "no-summary.md")
        with self.assertRaises(ValueError):
            skills.parse_skill(REPORT_SKILL.replace("name: script-report", "name: Script Report"), "name.md")

    def test_byte_order_mark_and_trailing_space_still_parse(self):
        with_mark = skills.parse_skill("﻿" + REPORT_SKILL, "mark.md")
        self.assertEqual(with_mark.name, "script-report")
        spaced = REPORT_SKILL.replace("plan, implement\n---", "plan, implement\n--- ")
        self.assertEqual(skills.parse_skill(spaced, "spaced.md").body, "Reports return columns and data.")

    def test_duplicate_names_raise_when_strict(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "a.md").write_bytes(REPORT_SKILL.encode())
            Path(folder, "b.md").write_bytes(REPORT_SKILL.encode())
            with self.assertRaises(ValueError):
                skills.load_skills(Path(folder), strict=True)

    def test_a_bad_file_is_left_out_and_the_guide_is_skipped(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "good.md").write_bytes(REPORT_SKILL.encode())
            Path(folder, "bad.md").write_bytes(HOOKS_SKILL.replace("stages:", "stage:").encode())
            Path(folder, skills.GUIDE_FILE).write_bytes(b"# How to write a skill\n")
            with self.assertLogs(skills.logger, level="ERROR") as logged:
                loaded = skills.load_skills(Path(folder))
            self.assertEqual(self.names(loaded), ["script-report"])
            self.assertEqual(len(logged.output), 1)
            self.assertIn("bad.md", logged.output[0])

    def test_picker_sees_only_the_stage_menu_and_keeps_known_names(self):
        picker = FakePicker("review-data\nnot-a-skill\nscript-report")
        picked = skills.pick_skills("change old sync logs", "review", picker, skills=self.all_skills)
        self.assertEqual(self.names(picked), ["review-data"])
        self.assertIn("- review-data: reviewing code that writes records", picker.prompts[0])
        self.assertNotIn("script-report", picker.prompts[0])

    def test_picker_none_and_empty_work_pick_nothing(self):
        self.assertEqual(skills.pick_skills("a page", "plan", FakePicker("NONE"), skills=self.all_skills), [])
        unused = FakePicker("script-report")
        self.assertEqual(skills.pick_skills("  ", "plan", unused, skills=self.all_skills), [])
        self.assertEqual(unused.prompts, [])

    def test_picker_ignores_a_name_inside_a_sentence(self):
        for answer in ["NONE. The work does not touch hooks.",
                       "script-report\n(no hooks needed)",
                       "script-report, but not hooks"]:
            picked = skills.pick_skills("a report", "implement", FakePicker(answer), skills=self.all_skills)
            self.assertNotIn("hooks", self.names(picked), answer)

    def test_picker_reads_the_usual_list_forms(self):
        for answer in ["1. script-report\n2. hooks",
                       "- `script-report`\n- **hooks**",
                       "Script-Report, Hooks.",
                       "script-report: building a Script Report\nhooks: changing hooks.py"]:
            picked = skills.pick_skills("a report", "implement", FakePicker(answer), skills=self.all_skills)
            self.assertEqual(self.names(picked), ["script-report", "hooks"], answer)

    def test_picker_caps_the_number_of_skills(self):
        picker = FakePicker("hooks, script-report")
        picked = skills.pick_skills("work", "implement", picker, skills=self.all_skills, limit=1)
        self.assertEqual(self.names(picked), ["hooks"])

    def test_declare_work_returns_the_picked_skills_text(self):
        result = skills.declare_work("a Desk page with a stock summary", "plan", FakePicker("page-design"))
        self.assertIn("### page-design", result)

    def test_declare_work_says_when_nothing_fits(self):
        result = skills.declare_work("rename a variable", "plan", FakePicker("NONE"))
        self.assertIn("No guidance fits", result)

    def test_declare_work_sends_each_skill_once(self):
        given = set()
        first = skills.declare_work("a Desk page", "plan", FakePicker("page-design"), given)
        self.assertIn("### page-design", first)

        repeat = skills.declare_work("a Desk page again", "plan", FakePicker("page-design"), given)
        self.assertIn("already given", repeat)
        self.assertNotIn("### page-design", repeat)

    def test_declare_work_needs_a_description(self):
        picker = FakePicker("page-design")
        result = skills.declare_work("", "plan", picker)
        self.assertTrue(result.startswith("SKILLS_FAILED"))
        self.assertEqual(picker.prompts, [])

    def test_shipped_skills_load(self):
        shipped = self.names(skills.load_skills(strict=True))
        self.assertEqual(shipped, ["code-style", "desk-page", "doctype-change", "page-design", "print-format",
                                   "review-code", "review-ui", "script-report", "server-logic"])

    def test_no_shipped_skill_names_a_call_that_removes_records(self):
        # A skill that spells out a delete call teaches the agent to write one against real data.
        removal_calls = ["db.delete", "delete_doc", "truncate", "delete from", "drop table"]
        for skill in skills.load_skills(strict=True):
            body = skill.body.lower()
            for call in removal_calls:
                self.assertNotIn(call, body, skill.name)


if __name__ == "__main__":
    unittest.main()
