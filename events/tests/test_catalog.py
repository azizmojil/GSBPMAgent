import json
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from events.catalog import GSBPMCatalog


class CatalogTests(SimpleTestCase):
    def test_representative_event_for_every_phase(self):
        fixture_path = Path(__file__).with_name("phase_events.json")
        cases = json.loads(fixture_path.read_text(encoding="utf-8"))
        catalog = GSBPMCatalog(settings.GSBPM_REFERENCE_PATH)

        for case in cases:
            with self.subTest(case=case):
                match = catalog.phase(case["action"])
                self.assertEqual(match.item["phase_id"], case["expected_phase"])
                self.assertEqual(match.confidence, 1.0)

    def test_catalog_returns_complete_hierarchy(self):
        catalog = GSBPMCatalog(settings.GSBPM_REFERENCE_PATH)
        self.assertEqual(len(catalog.phases), 8)
        for phase in catalog.phases:
            self.assertTrue(phase["sub_processes"])
            for subprocess in phase["sub_processes"]:
                self.assertTrue(subprocess["activities"])
