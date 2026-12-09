# Writing a Koda skill

A skill is guidance for one kind of work. When the agent calls `declare_work` with a description of
its work, a small model call (the picker) reads the `name` and `summary` of every skill for the
current phase and chooses the ones that fit. Their text is the tool's answer. This file is the
guide; the loader skips it.

## The file

One skill per `.md` file in this folder. The file starts with a header between two `---` lines,
then the guidance:

```markdown
---
name: page-design
summary: designing the layout and look of a new Desk page, dashboard or screen, before building it
stages: plan
---
The guidance, in Markdown.
```

The header takes only these three lines:

- `name`: lower-case letters, digits, `-` or `_`. Unique in this folder.
- `summary`: one line that says when the skill applies, in the words the agent uses to describe
  its work ("a new Desk page or dashboard", not "UI best practices"). The picker sees only the name
  and this line, so the summary decides whether the skill is ever chosen.
- `stages`: one or more of `plan`, `implement`, `review`, separated by commas. The picker offers a
  skill only in these phases: a `review` skill only when the reviewer asks, an `implement` skill
  only after the plan is approved.

## The guidance

- Say what good looks like and how to judge it. Do not repeat what a capable model already knows
  about Frappe, Python or JavaScript: keep only what this site, these tools or a past failure add.
- Keep it short: about 1,000 to 4,000 characters. Up to three skills can arrive together.
- One concern per skill. If a narrower skill refines another (for example Vue style over general
  code style), say in its text that it overrides the other where they differ, and make its summary
  name exactly where it applies.
- No lists of tool cautions ("do not call X"). A fact about a tool that would otherwise cause a
  false finding can be one line.
- Never name a call that removes records (a delete, a truncate, dropping a table).
- A file with a bad header or a duplicate name is left out of the run.

## The skills in this folder

| Skill | Phases | Covers |
|---|---|---|
| `page-design` | plan | the layout and look of a new page, dashboard or screen, before it is built |
| `script-report` | plan, implement | Script Reports: files and roles, columns and rows, proving it before migrate |
| `doctype-change` | plan, implement | new DocTypes and fields, child tables, Custom Fields on ERPNext DocTypes, patches |
| `print-format` | plan, implement | print formats and printed documents: the record, the Jinja template, layout |
| `server-logic` | plan, implement | server and client code: validations, document events, endpoints, scheduled jobs, form scripts |
| `desk-page` | implement | building a Desk page in code from the planned design |
| `code-style` | implement | how code is written: function and file size, structure, names, comments |
| `review-code` | review | two axes: does the change meet the review contract, and does it follow the app's standards |
| `review-ui` | review | the screen as its user meets it: the approved design, and craft (hierarchy, density, states) |

Add a row here when you add a skill.
