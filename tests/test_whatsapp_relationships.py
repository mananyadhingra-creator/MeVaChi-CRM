from unittest import TestCase, main

from whatsapp_matching import resolve_indirect_matches


class TestWhatsAppRelationships(TestCase):

    def setUp(self):
        self.clients = [
            {
                "client_id": 101,
                "client_name": "ABC Office",
                "proposal_id": 501
            }
        ]

        self.leads = [
            {
                "lead_id": 10,
                "name": "XYZ Enterprises"
            }
        ]

        self.proposals = [
            {
                "proposal_id": 501,
                "meeting_id": 201
            },
            {
                "proposal_id": 502,
                "meeting_id": 202
            }
        ]

        self.meetings = [
            {
                "meeting_id": 201,
                "lead_id": 10
            },
            {
                "meeting_id": 202,
                "lead_id": 10
            }
        ]

        self.sales_pipeline = [
            {
                "sales_id": 301,
                "proposal_id": 501
            }
        ]

        self.visits = [
            {
                "visit_id": 401,
                "meeting_id": 202
            }
        ]

    def resolve(self, source, record_id, contact_name=None):
        return resolve_indirect_matches(
            phone_matches=[
                {
                    "source": source,
                    "source_record_id": record_id,
                    "matched_phone": "+919876543210",
                    "contact_name": contact_name,
                    "contact_names": (
                        [contact_name] if contact_name else []
                    )
                }
            ],
            clients=self.clients,
            leads=self.leads,
            proposals=self.proposals,
            meetings=self.meetings,
            sales_pipeline=self.sales_pipeline,
            visits=self.visits
        )

    def test_proposal_resolves_to_client(self):
        result = self.resolve("Proposal", 501)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["entity_type"], "client")
        self.assertEqual(result[0]["entity_id"], 101)

    def test_proposal_resolves_to_lead_through_meeting(self):
        result = self.resolve("Proposal", 502)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["entity_type"], "lead")
        self.assertEqual(result[0]["entity_id"], 10)

    def test_sales_pipeline_resolves_to_client(self):
        result = self.resolve("SalesPipeline", 301)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["entity_type"], "client")
        self.assertEqual(result[0]["entity_id"], 101)

    def test_meeting_resolves_to_lead(self):
        result = self.resolve("Meeting", 202)

        self.assertTrue(
            any(
                item["entity_type"] == "lead"
                and item["entity_id"] == 10
                for item in result
            )
        )

    def test_visit_resolves_to_lead(self):
        result = self.resolve("Visit", 401)

        self.assertTrue(
            any(
                item["entity_type"] == "lead"
                and item["entity_id"] == 10
                for item in result
            )
        )

    def test_proposal_to_client_preserves_contact_name(self):
        result = self.resolve("Proposal", 501, "Riya")

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["contact_name"], "Riya")
        self.assertEqual(result[0]["contact_names"], ["Riya"])

    def test_proposal_to_lead_preserves_contact_name(self):
        result = self.resolve("Proposal", 502, "Rahul")

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["entity_type"], "lead")
        self.assertEqual(result[0]["contact_name"], "Rahul")

    def test_sales_pipeline_preserves_contact_name(self):
        result = self.resolve("SalesPipeline", 301, "Amit")

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["entity_type"], "client")
        self.assertEqual(result[0]["contact_name"], "Amit")

    def test_visit_preserves_contact_name(self):
        result = self.resolve("Visit", 401, "Neha")

        lead_matches = [
            item for item in result
            if item["entity_type"] == "lead"
        ]

        self.assertTrue(lead_matches)
        self.assertEqual(lead_matches[0]["contact_name"], "Neha")

if __name__ == "__main__":
    main()
