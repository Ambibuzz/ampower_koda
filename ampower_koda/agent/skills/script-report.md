---
name: script-report
summary: a report (a Script Report with filters, columns, totals or a chart; analytics or a summary of records)
stages: plan, implement
---
A report answers one question with numbers someone will act on. Its totals must match the
records, and it must say nothing misleading when there are no rows.

**How the app ships one**
- Three files in `<module>/report/<name>/`: `<name>.json` (the Report record: `report_type`
  "Script Report", `ref_doctype`, `module`, and the `roles` that may run it), `<name>.py`
  (`execute(filters=None)` returning `columns, data`, optionally `message, chart,
  report_summary`) and `<name>.js` (`frappe.query_reports["<Report Name>"] = {filters: [...]}`).
  Copy a peer report's JSON for the exact keys.
- The record reaches the site at bench migrate, after approval, so a new report cannot be
  opened before then. Prove it by running `execute` with call_method.
- When you edit an existing report's JSON, set its `modified` to now, or migrate keeps the
  site's copy.

**Columns and rows**
- Columns are dicts with `label`, `fieldname`, `fieldtype`, `width`, and `options` for a Link
  (the DocType) or a Currency (the currency field). Return raw numbers and dates and let the
  fieldtype format them; record names as Link columns so they open their form.
- Every row key matches a column fieldname. No matching rows returns the columns with empty
  data, never an error.

**Data**
- Aggregate in SQL (`frappe.qb` or the app's SQL style), not by looping in Python, and bound
  date ranges. `frappe.get_all` ignores the user's permissions: use `frappe.get_list` when the
  report shows records the user may not see.
- Filters default to something useful: a date range ending today, the user's default company.

**Plan**
- Name every column (label, fieldname, fieldtype), every filter with its default, and one row of
  example output for a real record found with a read probe.

**Prove it**
- Run `execute` on real filters, on empty filters and on a range with no data. Check one total
  against a direct read probe.
