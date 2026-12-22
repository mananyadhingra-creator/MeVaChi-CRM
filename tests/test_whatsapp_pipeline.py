
from unittest import TestCase, main

from whatsapp_db import match_customer_records


class TestWhatsAppPipeline(TestCase):

    def empty_records(self):
        return {
            "clients": [],
            "leads": [],
            "proposals": [],
            "sales_pipeline": [],
            "meetings": [],
            "visits": []
        }

    def test_direct_client_match_with_contact_name(self):
        records = self.empty_records()

        records["clients"] = [
            {
                "client_id": 101,
                "client_name": "ABC Limited",
                "mobile_no": "9876543210 (Riya)",
                "proposal_id": None
            }
        ]

        result = match_customer_records(
            incoming_phone="9876543210",
            **records
        )

        self.assertEqual(result["status"], "client")
        self.assertEqual(result["direct_match_count"], 1)
        self.assertEqual(
            result["entities"][0]["display_name"],
            "ABC Limited (Riya)"
        )

    def test_direct_lead_match(self):
        records = self.empty_records()

        records["leads"] = [
            {
                "lead_id": 10,
                "name": "XYZ Enterprises",
                "phone": "9876543210"
            }
        ]

        result = match_customer_records(
            incoming_phone="9876543210",
            **records
        )

        self.assertEqual(result["status"], "lead")
        self.assertEqual(
            result["entities"][0]["display_name"],
            "XYZ Enterprises"
        )

    def test_proposal_to_client_with_contact_name(self):
        records = self.empty_records()

        records["clients"] = [
            {
                "client_id": 101,
                "client_name": "ABC Limited",
                "mobile_no": None,
                "proposal_id": 501
            }
        ]

        records["proposals"] = [
            {
                "proposal_id": 501,
                "phone_no_client": "9876543210 (Riya)",
                "meeting_id": None
            }
        ]

        result = match_customer_records(
            incoming_phone="9876543210",
            **records
        )

        self.assertEqual(result["status"], "client")
        self.assertEqual(
            result["entities"][0]["display_name"],
            "ABC Limited (Riya)"
        )

    def test_proposal_to_lead_with_contact_name(self):
        records = self.empty_records()

        records["leads"] = [
            {
                "lead_id": 10,
                "name": "XYZ Enterprises",
                "phone": None
            }
        ]

        records["meetings"] = [
            {
                "meeting_id": 201,
                "lead_id": 10,
                "contact_no": None
            }
        ]

        records["proposals"] = [
            {
                "proposal_id": 501,
                "phone_no_client": "9876543210 (Rahul)",
                "meeting_id": 201
            }
        ]

        result = match_customer_records(
            incoming_phone="9876543210",
            **records
        )

        self.assertEqual(result["status"], "lead")
        self.assertEqual(
            result["entities"][0]["display_name"],
            "XYZ Enterprises (Rahul)"
        )

    def test_unmatched_number(self):
        records = self.empty_records()

        result = match_customer_records(
            incoming_phone="9876543210",
            **records
        )

        self.assertEqual(result["status"], "unmatched")
        self.assertEqual(result["entities"], [])

    def test_multiple_client_records_require_verification(self):
        records = self.empty_records()

        records["clients"] = [
            {
                "client_id": 101,
                "client_name": "ABC Office",
                "mobile_no": "9876543210",
                "proposal_id": None
            },
            {
                "client_id": 102,
                "client_name": "ABC Residence",
                "mobile_no": "9876543210",
                "proposal_id": None
            }
        ]

        result = match_customer_records(
            incoming_phone="9876543210",
            **records
        )

        self.assertEqual(result["status"], "client")
        self.assertTrue(result["requires_manual_verification"])
        self.assertEqual(len(result["entities"]), 2)


if __name__ == "__main__":
    main()
