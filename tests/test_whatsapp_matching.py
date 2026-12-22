from unittest import TestCase, main

from whatsapp_matching import (
    classify_matches,
    collect_phone_matches
)


class TestWhatsAppMatching(TestCase):

    def test_no_match(self):
        result = classify_matches([])
        self.assertEqual(result["status"], "unmatched")

    def test_single_client(self):
        matches = [
            {
                "source": "Client",
                "entity_type": "client",
                "entity_id": 101,
                "entity_name": "ABC Limited"
            }
        ]

        result = classify_matches(matches)

        self.assertEqual(result["status"], "client")
        self.assertEqual(len(result["entities"]), 1)

    def test_multiple_client_records_same_number(self):
        matches = [
            {
                "source": "Client",
                "entity_type": "client",
                "entity_id": 101,
                "entity_name": "ABC Office"
            },
            {
                "source": "Client",
                "entity_type": "client",
                "entity_id": 205,
                "entity_name": "ABC Residence"
            }
        ]

        result = classify_matches(matches)

        self.assertEqual(result["status"], "client")
        self.assertEqual(len(result["entities"]), 2)

    def test_client_takes_precedence_over_lead(self):
        matches = [
            {
                "source": "Lead",
                "entity_type": "lead",
                "entity_id": 10,
                "entity_name": "ABC Enquiry"
            },
            {
                "source": "Client",
                "entity_type": "client",
                "entity_id": 101,
                "entity_name": "ABC Limited"
            }
        ]

        result = classify_matches(matches)

        self.assertEqual(result["status"], "client")
        self.assertEqual(result["entity_type"], "client")

    def test_single_lead(self):
        matches = [
            {
                "source": "Lead",
                "entity_type": "lead",
                "entity_id": 10,
                "entity_name": "XYZ Enterprises"
            }
        ]

        result = classify_matches(matches)

        self.assertEqual(result["status"], "lead")

    def test_multiple_leads_require_review(self):
        matches = [
            {
                "source": "Lead",
                "entity_type": "lead",
                "entity_id": 10,
                "entity_name": "XYZ Enterprises"
            },
            {
                "source": "Lead",
                "entity_type": "lead",
                "entity_id": 20,
                "entity_name": "PQR Enterprises"
            }
        ]

        result = classify_matches(matches)

        self.assertEqual(result["status"], "review")
        self.assertEqual(len(result["entities"]), 2)

    def test_phone_matches_across_all_six_modules(self):
        phone = "9876543210"

        matches = collect_phone_matches(
            incoming_phone=phone,
            clients=[
                {"client_id": 1, "mobile_no": "9876543210"}
            ],
            leads=[
                {"lead_id": 2, "phone": "98765 43210"}
            ],
            proposals=[
                {"proposal_id": 3, "phone_no_client": "+91 9876543210"}
            ],
            sales_pipeline=[
                {"sales_id": 4, "contact_no": "9876543210"}
            ],
            meetings=[
                {"meeting_id": 5, "contact_no": "9876543210"}
            ],
            visits=[
                {"visit_id": 6, "contact_no": "9876543210"}
            ]
        )

        self.assertEqual(len(matches), 6)

        sources = {match["source"] for match in matches}

        self.assertEqual(
            sources,
            {
                "Client",
                "Lead",
                "Proposal",
                "SalesPipeline",
                "Meeting",
                "Visit"
            }
        )

    def test_collector_returns_multiple_client_records_same_number(self):
        matches = collect_phone_matches(
            incoming_phone="9876543210",
            clients=[
                {"client_id": 1, "mobile_no": "9876543210"},
                {"client_id": 2, "mobile_no": "9876543210"}
            ],
            leads=[],
            proposals=[],
            sales_pipeline=[],
            meetings=[],
            visits=[]
        )

        self.assertEqual(len(matches), 2)

    def test_multiple_numbers_in_one_record(self):
        matches = collect_phone_matches(
            incoming_phone="9876543210",
            clients=[
                {
                    "client_id": 1,
                    "mobile_no": "9876543210, 9876543211"
                }
            ],
            leads=[],
            proposals=[],
            sales_pipeline=[],
            meetings=[],
            visits=[]
        )

        self.assertEqual(len(matches), 1)

    def test_duplicate_number_in_same_record(self):
        matches = collect_phone_matches(
            incoming_phone="9876543210",
            clients=[
                {
                    "client_id": 1,
                    "mobile_no": "9876543210, 9876543210"
                }
            ],
            leads=[],
            proposals=[],
            sales_pipeline=[],
            meetings=[],
            visits=[]
        )

        self.assertEqual(len(matches), 1)

    def test_unmatched_phone(self):
        matches = collect_phone_matches(
            incoming_phone="9876543210",
            clients=[],
            leads=[],
            proposals=[],
            sales_pipeline=[],
            meetings=[],
            visits=[]
        )

        self.assertEqual(matches, [])

    def test_invalid_incoming_phone(self):
        matches = collect_phone_matches(
            incoming_phone="1234567890",
            clients=[
                {"client_id": 1, "mobile_no": "9876543210"}
            ],
            leads=[],
            proposals=[],
            sales_pipeline=[],
            meetings=[],
            visits=[]
        )

        self.assertEqual(matches, [])


    def test_contact_name_is_preserved_from_client_phone(self):
        matches = collect_phone_matches(
            incoming_phone="9876543210",
            clients=[
                {
                    "client_id": 1,
                    "mobile_no": "9876543210 (Riya)"
                }
            ],
            leads=[],
            proposals=[],
            sales_pipeline=[],
            meetings=[],
            visits=[]
        )

        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["contact_name"], "Riya")
        self.assertEqual(matches[0]["contact_names"], ["Riya"])

    def test_client_display_name_includes_contact_person(self):
        matches = [
            {
                "source": "Client",
                "entity_type": "client",
                "entity_id": 1,
                "entity_name": "ABC Limited",
                "matched_phone": "+919876543210",
                "contact_name": "Riya",
                "contact_names": ["Riya"]
            }
        ]

        result = classify_matches(matches)

        self.assertEqual(
            result["entities"][0]["display_name"],
            "ABC Limited (Riya)"
        )

    def test_display_name_without_contact_person(self):
        matches = [
            {
                "source": "Client",
                "entity_type": "client",
                "entity_id": 1,
                "entity_name": "ABC Limited",
                "contact_names": []
            }
        ]

        result = classify_matches(matches)

        self.assertEqual(
            result["entities"][0]["display_name"],
            "ABC Limited"
        )

    def test_multiple_contact_names_require_name_review(self):
        matches = [
            {
                "source": "Client",
                "entity_type": "client",
                "entity_id": 1,
                "entity_name": "ABC Limited",
                "contact_names": ["Riya", "Rahul"]
            }
        ]

        result = classify_matches(matches)

        entity = result["entities"][0]

        self.assertIsNone(entity["contact_name"])
        self.assertTrue(entity["contact_name_review"])
        self.assertEqual(
            entity["contact_names"],
            ["Riya", "Rahul"]
        )
        self.assertEqual(
            entity["display_name"],
            "ABC Limited"
        )

    def test_multiple_clients_require_manual_verification(self):
        matches = [
            {
                "source": "Client",
                "entity_type": "client",
                "entity_id": 1,
                "entity_name": "ABC Limited"
            },
            {
                "source": "Client",
                "entity_type": "client",
                "entity_id": 2,
                "entity_name": "ABC Enterprises"
            }
        ]

        result = classify_matches(matches)

        self.assertTrue(
            result["requires_manual_verification"]
        )
        self.assertEqual(len(result["entities"]), 2)

if __name__ == "__main__":
    main()
