# Copyright (c) 2026, Ambibuzz Technologies LLP and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from ampower_koda.agent import koda_core, reasoning_catalog


class AgentSettings(Document):
    def validate(self):
        self._validate_provider_key()
        self._fill_blank_default_model()
        self._validate_langsmith()
        if self.has_value_changed("default_ai_model") or self.has_value_changed("default_ai_provider"):
            reasoning_catalog.refuse_older_model(self.default_ai_provider, self.default_ai_model)

    def _validate_provider_key(self):
        if not self.enable_ai_agent:
            return

        provider = self.default_ai_provider or "OpenAI"
        if not koda_core.provider_api_key(provider, settings=self):
            label = koda_core.provider_key_source(provider).label
            frappe.throw(
                _("{0} is required when {1} is the default provider").format(label, provider)
            )

    def _fill_blank_default_model(self):
        # Filled rather than refused, so a site saved before the model was required can still save other changes.
        if not self.enable_ai_agent:
            return

        if not (self.default_ai_model or "").strip():
            provider = self.default_ai_provider or "OpenAI"
            fallback_model = koda_core.PROVIDER_DEFAULT_MODELS["OpenAI"]
            self.default_ai_model = koda_core.PROVIDER_DEFAULT_MODELS.get(provider, fallback_model)

    def _validate_langsmith(self):
        """Tracing on with no key is the failure worth catching here.

        LangChain does not raise when its tracer cannot authenticate — it drops
        the trace and carries on — so the symptom is an empty project rather than
        an error, which is the kind of thing nobody notices for weeks.
        """
        if not self.enable_langsmith:
            return

        if not self.langsmith_api_key:
            frappe.throw(_("LangSmith API Key is required when LangSmith tracing is enabled"))

        self.langsmith_endpoint = (
            self.langsmith_endpoint or "https://api.smith.langchain.com"
        ).strip().rstrip("/")
        self.langsmith_project = (self.langsmith_project or "Koda").strip()
