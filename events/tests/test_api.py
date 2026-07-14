from unittest.mock import patch

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from events.models import EventRecord


RESULT = {
    "phase": {"id": 4, "name": "Collect"},
    "subprocess": {"id": "4.3", "name": "Run collection"},
    "activity": {"id": "4.3.3", "name": "Receive data"},
    "adherence_status": "adherent",
    "reasoning": "Evidence supports the activity.",
    "evidence": ["collect"],
    "confidence": 0.9,
    "detected_gaps": [],
    "recommended_actions": [],
    "review_required": False,
}


class FakeSwarm:
    def invoke(self, event):
        return RESULT


@override_settings(
    GSBPM_API_KEYS={"tenant-a": "test-api-key"},
    SECURE_SSL_REDIRECT=False,
)
class EventAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.url = "/api/v1/events/"
        self.headers = {"HTTP_X_TENANT_ID": "tenant-a", "HTTP_X_API_KEY": "test-api-key"}
        self.payload = {
            "event_id": "evt-1",
            "action": "Collect data",
            "payload": {"records": 42, "email": "person@example.test"},
            "actor": {"id": "user-1", "role": "analyst"},
            "tenant_id": "tenant-a",
            "timestamp": "2026-07-14T18:22:00Z",
            "correlation": {"correlation_id": "corr-1", "trace_id": "trace-1"},
        }

    def test_authentication_is_required(self):
        response = self.client.post(self.url, self.payload, format="json")
        self.assertEqual(response.status_code, 403)

    def test_tenant_must_match_authenticated_tenant(self):
        self.payload["tenant_id"] = "tenant-b"
        response = self.client.post(self.url, self.payload, format="json", **self.headers)
        self.assertEqual(response.status_code, 400)

    @patch("events.views.EventIngestionView.swarm_class", return_value=FakeSwarm())
    def test_ingests_redacts_and_acknowledges_event(self, _swarm):
        response = self.client.post(self.url, self.payload, format="json", **self.headers)

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.data["result"]["phase"]["id"], 4)
        record = EventRecord.objects.get()
        self.assertEqual(record.redacted_payload["email"], "[REDACTED]")
        self.assertNotEqual(record.actor_id, "")

    @patch("events.views.EventIngestionView.swarm_class", return_value=FakeSwarm())
    def test_duplicate_event_returns_original_result(self, _swarm):
        first = self.client.post(self.url, self.payload, format="json", **self.headers)
        second = self.client.post(self.url, self.payload, format="json", **self.headers)

        self.assertEqual(first.status_code, 202)
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.data["duplicate"])
        self.assertEqual(EventRecord.objects.count(), 1)

    @patch("events.views.EventIngestionView.swarm_class", return_value=FakeSwarm())
    def test_records_tenant_scoped_classification_feedback(self, _swarm):
        self.client.post(self.url, self.payload, format="json", **self.headers)
        response = self.client.post(
            "/api/v1/events/evt-1/feedback/",
            {"correct": True},
            format="json",
            **self.headers,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["observed_accuracy"], 1.0)
