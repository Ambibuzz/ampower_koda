---
name: desk-page
summary: building a Desk page, dashboard or custom screen in code (frappe.pages, its layout, data loading and controls)
stages: implement
---
Build the page the plan designed: its regions, order, type and colour roles and states. Where
the plan is silent, choose the quieter option. When the app has its own design system (a
Tailwind config, a component library), use its tokens and components instead of the Desk ones
below, as the plan says.

**How the app ships one**
- Files in `<module>/page/<name>/`: `<name>.json` (the Page record: `page_name`, `title`,
  `module`, and the `roles` that may open it), `<name>.js` and `__init__.py`; CSS in
  `<name>.css` beside them. Copy a peer page's JSON for the exact keys.
- When you edit an existing page's JSON, set its `modified` to now, or migrate keeps the site's
  copy.

**Build**
- Frame: `frappe.ui.make_app_page({parent: wrapper, title, single_column: true})`. Filters: the
  page's field bar (`page.add_field`). One primary action (`page.set_primary_action`). Tables:
  `frappe.DataTable`. Charts: `frappe.Chart`. No other chart or table library.
- One class owns the page's state and methods. Page scripts share one global scope, so keep
  top-level names unique to this page.
- One row or node per distinct record, keyed by the record's name, not by the query row.
- State kept between loads (a selection, a drag flag, a timer) is reset when new data arrives.
  Drop a response that arrives after a newer request.

**Look**
- Every colour, size, radius and shadow is a Desk CSS variable, never a fixed value:
  `--text-color`, `--text-muted`, `--heading-color`, `--bg-color`, `--fg-color`,
  `--border-color`; `--text-xs` to `--text-3xl`; `--weight-medium`, `--weight-semibold`;
  `--padding-xs` to `--padding-xl`; `--border-radius-sm` to `--border-radius-lg`.
- Status is Desk's indicator (`indicator-pill green`). Values are formatted with
  `frappe.format`; record names link to their form; numbers are right-aligned in tabular figures.
- Every CSS rule is scoped under one class unique to the page.

**Prove it**
- Open it with check_page on real data, change each control, and add a phone-width step.
