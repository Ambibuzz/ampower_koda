---
name: doctype-change
summary: a new DocType, new or changed fields, a child table, custom fields on an ERPNext DocType, or a data patch
stages: plan, implement
---
A schema change has to work on sites that already hold data, not only on a fresh install.

**Whose DocType**
- Edit the JSON only for DocTypes this app owns (`<module>/doctype/<name>/<name>.json`, with
  its `.py` controller). Copy a peer DocType's JSON for the exact keys.
- Fields on another app's DocType (ERPNext, Frappe) are Custom Fields made from code:
  `create_custom_fields` from `frappe.custom.doctype.custom_field.custom_field`, called from an
  install hook or a patch, or fixtures filtered to this app's fields. Prefix their fieldnames
  with a short app prefix so they never collide with future standard fields.
- A new DocType needs `permissions` rows for the roles that use it, or only Administrator can
  open it. A child table has `istable: 1` and is added to its parent as a Table field.

**Before migrate**
- The site gets a schema change only at bench migrate, after approval. Until then a new DocType
  or field does not exist there, so a call or test that uses it fails with an unknown DocType
  or column. That is expected, not a defect. Prove the change by reading the JSON against a
  peer's, and a patch by running its selection as a read probe; list in the report what only
  migrate can prove.

**Existing data**
- A new mandatory field leaves every existing record without a value: give it a default or fill
  it in a patch. A renamed field or changed fieldtype does not move or convert stored values.
- A patch is a module with `execute()`, listed in `patches.txt` (`[post_model_sync]` when it
  reads the new fields). It never removes records, and running it a second time changes nothing.

**Plan**
- Name every field (fieldname, label, fieldtype, options, mandatory, default), the roles in
  `permissions`, the naming rule, and what happens to records that already exist.
