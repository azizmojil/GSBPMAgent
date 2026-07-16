from datetime import datetime, timezone

from django.test import SimpleTestCase, override_settings
from langgraph.checkpoint.memory import InMemorySaver

from events.workflow import GSBPMSwarm


class StructuredProvider:
    def __init__(self):
        self.calls = []

    def generate_json(self, messages, schema):
        self.calls.append((messages, schema))
        return {
            "adherence_status": "partial",
            "reasoning": "Evidence is incomplete.",
            "detected_gaps": ["Approval evidence is missing."],
            "recommended_actions": ["Attach approval evidence."],
        }


@override_settings(GSBPM_CONFIDENCE_THRESHOLD=0.0)
class WorkflowTests(SimpleTestCase):
    def event(self, action="Collect data"):
        return {
            "event_id": "evt-1",
            "action": action,
            "payload": {"collection": "completed", "email": "person@example.test"},
            "actor": {"id": "user-1", "role": "analyst"},
            "tenant_id": "tenant-a",
            "timestamp": datetime(2026, 7, 14, tzinfo=timezone.utc),
            "correlation": {"correlation_id": "corr-1"},
        }

    def test_swarm_returns_structured_result_and_uses_provider(self):
        provider = StructuredProvider()
        swarm = GSBPMSwarm(provider=provider, checkpointer=InMemorySaver())
        res = swarm.invoke(self.event())
        result = res["result"]

        self.assertEqual(result["phase"]["id"], 4)
        self.assertEqual(result["adherence_status"], "partial")
        self.assertIn("id", result["subprocess"])
        self.assertIn("id", result["activity"])
        self.assertIn("confidence", result)
        self.assertEqual(len(provider.calls), 1)
        prompt = provider.calls[0][0][0]["content"]
        self.assertNotIn("person@example.test", prompt)
        self.assertIn("[REDACTED]", prompt)

    def test_high_impact_event_routes_to_human_review(self):
        swarm = GSBPMSwarm(provider=StructuredProvider(), checkpointer=InMemorySaver())
        res = swarm.invoke(self.event("Publish dissemination product"))
        result = res["result"]

        self.assertTrue(result["review_required"])
        self.assertEqual(result["adherence_status"], "needs_human_review")
        self.assertIn("authorized GSBPM reviewer", result["recommended_actions"][-1])
