# Copyright (c) 2026, Ambibuzz Technologies LLP and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from ampower_koda.agent import koda_core, reasoning_catalog
from ampower_koda.agent.errors import log_agent_error
from ampower_koda.agent.execution_contract import load_plan
from ampower_koda.agent.plan_contract import PlanValidationError, plan_to_markdown


class AgentRequest(Document):
    def before_insert(self):
        if not self.owner:
            self.owner = frappe.session.user
        self._set_defaults_from_settings()

    def _normalize_json_fields(self):
        """Blank JSON fields must be NULL, not '' — empty strings fail json_valid()."""
        for df in self.meta.get("fields", {"fieldtype": "JSON"}):
            value = self.get(df.fieldname)
            if isinstance(value, str) and not value.strip():
                self.set(df.fieldname, None)

    def _set_defaults_from_settings(self):
        """Populate provider/model defaults from Agent Settings if not already set."""
        try:
            settings = frappe.get_single("Agent Settings")
            # Neither field has a DocType default (the provider's first option is
            # blank so Frappe does not default it to OpenAI), so an empty one was not chosen.
            if not self.ai_provider:
                self.ai_provider = settings.default_ai_provider or "OpenAI"
            # After the provider: the model default depends on it.
            if not self.ai_model:
                self.ai_model = koda_core.default_model_for(self.ai_provider, settings)
        except Exception:
            log_agent_error(
                "Agent Request: defaults from settings",
                frappe.get_traceback(),
            )

    def validate(self):
        self._normalize_json_fields()
        # Only when it is chosen: a saved request keeps the model it was run with.
        if self.is_new() or self.has_value_changed("ai_model") or self.has_value_changed("ai_provider"):
            reasoning_catalog.refuse_older_model(self.ai_provider, self.ai_model)
        if self.get("plan_json"):
            try:
                plan = load_plan(self.plan_json)
            except PlanValidationError as exc:
                frappe.throw(str(exc))
            self.agent_plan = plan_to_markdown(plan)

        if not (self.target_app_name or "").strip():
            frappe.throw(_("Target App Name is required"))
        if not (self.github_repo_url or "").strip():
            frappe.throw(_("GitHub Repo URL is required"))

        token = self.github_token
        if not self.is_new():
            token = self.get_password("github_token", raise_exception=False)
        if not token:
            frappe.throw(_("GitHub Token is required"))

        if not self.use_default_prompts:
            seen = set()
            for row in self.prompts:
                if row.prompt_key in seen:
                    frappe.throw(_("Duplicate prompt type not allowed: {0}").format(row.prompt_key))
                seen.add(row.prompt_key)
