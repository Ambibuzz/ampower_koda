---
name: server-logic
summary: business logic in server or client code (validations, calculations, document events, whitelisted endpoints, scheduled jobs, form scripts, buttons and field behaviour)
stages: plan, implement
---
Logic belongs where it cannot be skipped: rules that must always hold run on the server; the
form script only makes the screen helpful.

**Server**
- A rule about one of this app's DocTypes lives in its controller (`validate`, `before_submit`,
  `on_submit`, `on_cancel`). For another app's DocType, use `doc_events` in hooks.py, a handler
  `handler(doc, method)`. Raise with `frappe.throw` to stop the save; never commit inside it.
- A whitelisted function is a public endpoint: anyone signed in can call it with any arguments.
  Type-hint every parameter, check permission before returning or changing a document
  (`frappe.get_list` for lists, `doc.check_permission("read")`), and declare
  `methods=["POST"]` on one that writes: Frappe rolls back the writes of a GET request.
- Keep the endpoint thin and the logic in a function or controller method it calls.
- Know the largest set of rows a write can touch and refuse an empty filter. No code removes
  records unless the request asks for that in its own words.
- A scheduled job (`scheduler_events`) runs with no user and may run twice: make it safe to
  repeat, and commit after each complete batch.
- Frappe caches hooks, so a new `doc_events` entry may not fire until the cache is cleared.
  Prove a handler with a test that calls it with a real document.

**Client**
- A form script is `frappe.ui.form.on("<DocType>", {refresh(frm) {...}, <fieldname>(frm) {...}})`
  in the DocType's `.js`; for another app's DocType, a file registered in hooks.py `doctype_js`.
- Buttons with `frm.add_custom_button` in `refresh`, shown only when they apply (the right
  status, saved, permitted). Link filters with `frm.set_query`. Visibility and required fields
  with `frm.toggle_display` and `frm.toggle_reqd`, or `depends_on` in the field when it is static.
- Server calls with `frappe.call({method: "<dotted.path>", args})`; the path must match where
  the function lives. Disable a button while its call runs and show the server's error.

**Plan**
- For each rule: where it runs and why there. For each endpoint: dotted path, HTTP method, typed
  parameters, the returned keys with one example, and who may call it.

**Prove it**
- Call each endpoint and handler with call_method on real records, and with an empty argument.
  Open the form with check_page on a real record and use each button and field the change added.
