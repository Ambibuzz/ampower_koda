---
name: print-format
summary: a print format or printed document (an invoice, delivery note, voucher, label or certificate layout, its PDF)
stages: plan, implement
---
A printed document is read on paper, often by someone outside the company. It must be correct,
complete and calm before it is pretty.

**How the app ships one**
- A Print Format in the app is two files in `<module>/print_format/<name>/`: `<name>.json` (the
  record: `doc_type`, `module`, `standard: "Yes"`, `print_format_type: "Jinja"`) and
  `<name>.html` (the Jinja template). Copy a peer print format's JSON for the exact keys.
- The record reaches the site at bench migrate, after approval. Once it exists, the `.html` is
  read from disk each time the document is printed.

**The template**
- `doc` is the document; child rows are `doc.items`. Print values formatted, not raw:
  `doc.get_formatted("grand_total")` and `row.get_formatted("rate", doc)` give the currency,
  date and number format the site uses.
- Translate fixed text with `_("Invoice")`. Escape free text the user typed.
- Long item tables continue on the next page: repeat the table header, keep a row on one page
  (`page-break-inside: avoid`), and put totals after the last row, not in a fixed footer.
- Plain CSS in the template's `<style>`: print has no Desk variables or Bootstrap theme. Sizes
  in `mm` or `pt`; leave the page margins to Print Settings.
- Show only what the reader needs: who, what, how much, when, and the reference numbers they
  will quote back. Empty fields leave no blank label behind.

**Plan**
- Name the document, its sections in reading order (header, parties, items, totals, terms,
  signature), which fields each shows, and one real document to check it on.

**Prove it**
- Before migrate the format is not on the site, so prove the template with a test in run_tests
  that loads a real document, renders the `.html` with `frappe.render_template(html, {"doc":
  doc})`, and checks the totals and key values appear, formatted.
