"""graph.skill_declarer: the picker call behind declare_work, and what it charges to the request.

Needs the bench's Python environment (graph imports frappe and the provider SDKs) but no site.
Run with: bench --site <site> run-tests --module ampower_koda.agent.test_skill_wiring
"""

import unittest
from unittest import mock

from langchain_core.messages import AIMessage

from ampower_koda.agent import graph

REQUEST_NAME = "AGENT-TEST"

PICKER_USAGE = {
    "input_tokens": 300,
    "output_tokens": 20,
    "total_tokens": 320,
    "input_token_details": {"cache_read": 100},
}


def picker_reply(text: str) -> AIMessage:
    return AIMessage(content=text, usage_metadata=PICKER_USAGE)


class TestSkillDeclarer(unittest.TestCase):
    def setUp(self):
        graph._SIDE_TOKENS.pop(REQUEST_NAME, None)
        self.addCleanup(graph._SIDE_TOKENS.pop, REQUEST_NAME, None)
        self.persist = self.patch(graph, "_persist_token_usage")
        self.log_error = self.patch(graph, "log_agent_error")
        self.patch(graph, "_publish_agent_log")
        self.patch(graph.frappe, "get_traceback", return_value="traceback")
        # frappe.db is an unbound proxy outside a site, so it is replaced outright, not inspected.
        fake_db = mock.MagicMock()
        fake_db.get_value.return_value = 5000
        self.patch(graph.frappe, "db", new=fake_db)
        self.state = {"request_name": REQUEST_NAME, "ai_provider": "OpenAI", "ai_model": "gpt-6-luna"}

    def patch(self, target, name, **kwargs):
        patcher = mock.patch.object(target, name, **kwargs)
        patched = patcher.start()
        self.addCleanup(patcher.stop)
        return patched

    def declarer_with_reader(self, reader):
        with mock.patch.object(graph, "tool_reader", return_value=reader):
            return graph.skill_declarer(self.state, "plan")

    def test_picked_skill_text_is_the_answer_and_the_call_is_charged(self):
        declare = self.declarer_with_reader(lambda messages: picker_reply("page-design"))

        answer = declare("a Desk page with a filter bar and a chart")

        self.assertIn("### page-design", answer)
        self.assertEqual(graph._SIDE_TOKENS.get(REQUEST_NAME), PICKER_USAGE["total_tokens"])
        self.persist.assert_called_once()
        persisted_name, persisted_total = self.persist.call_args.args
        self.assertEqual(persisted_name, REQUEST_NAME)
        # The running loop owns tokens_used, so the recorded value is written back unchanged.
        self.assertEqual(persisted_total, 5000)
        self.assertEqual(self.persist.call_args.kwargs["input_tokens"], 300)
        self.assertEqual(self.persist.call_args.kwargs["cache_read_tokens"], 100)

    def test_failed_picker_call_picks_nothing_and_charges_nothing(self):
        def failing_reader(messages):
            raise RuntimeError("provider down")

        declare = self.declarer_with_reader(failing_reader)

        answer = declare("a Desk page with a filter bar and a chart")

        self.assertIn("No guidance fits", answer)
        self.log_error.assert_called_once()
        self.persist.assert_not_called()
        self.assertNotIn(REQUEST_NAME, graph._SIDE_TOKENS)

    def test_failed_charge_still_returns_the_pick(self):
        graph.frappe.db.get_value.side_effect = RuntimeError("database gone")
        declare = self.declarer_with_reader(lambda messages: picker_reply("page-design"))

        answer = declare("a Desk page with a filter bar and a chart")

        self.assertIn("### page-design", answer)
        self.log_error.assert_called_once()
        self.persist.assert_not_called()

    def test_reply_without_usage_adds_no_tokens_and_writes_no_ledger(self):
        declare = self.declarer_with_reader(lambda messages: AIMessage(content="NONE"))

        answer = declare("rename a variable")

        self.assertIn("No guidance fits", answer)
        self.persist.assert_not_called()
        self.assertNotIn(REQUEST_NAME, graph._SIDE_TOKENS)

    def test_picker_only_sees_the_skills_of_its_stage(self):
        prompts = []

        def recording_reader(messages):
            prompts.append(messages[-1].content)
            return picker_reply("NONE")

        declare = self.declarer_with_reader(recording_reader)

        declare("a Desk page with a filter bar and a chart")

        self.assertIn("page-design", prompts[0])
        self.assertNotIn("review-code", prompts[0])


if __name__ == "__main__":
    unittest.main()
