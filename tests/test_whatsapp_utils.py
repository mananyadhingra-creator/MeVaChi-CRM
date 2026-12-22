from unittest import TestCase, main

from whatsapp_utils import extract_phone_numbers


class TestPhoneNumberExtraction(TestCase):

    def test_indian_number_formats(self):
        formats = [
            "9876543210",
            "98765 43210",
            "+91 98765 43210",
            "919876543210",
            "09876543210",
        ]

        for value in formats:
            with self.subTest(value=value):
                result = extract_phone_numbers(value)
                self.assertEqual(len(result), 1)
                self.assertEqual(result[0]["phone_e164"], "+919876543210")

    def test_contact_names(self):
        cases = {
            "9876543210 (Riya)": "Riya",
            "Tirath-9876543210": "Tirath",
            "9876543210 - Rahul": "Rahul",
            "98765 43210- Rajesh Contact Person": "Rajesh",
            "9876543210- Preeti wife": "Preeti wife",
        }

        for value, expected_name in cases.items():
            with self.subTest(value=value):
                result = extract_phone_numbers(value)
                self.assertEqual(len(result), 1)
                self.assertEqual(result[0]["contact_name"], expected_name)

    def test_generic_label_is_not_a_contact_name(self):
        cases = [
            "9876543210-contact person",
            "9876543210-Contact Person",
        ]

        for value in cases:
            with self.subTest(value=value):
                result = extract_phone_numbers(value)
                self.assertEqual(len(result), 1)
                self.assertIsNone(result[0]["contact_name"])

    def test_multiple_numbers(self):
        cases = [
            "9876543210 / 9123456789",
            "9876543210, 9123456789",
            "9876543210\n9123456789",
        ]

        for value in cases:
            with self.subTest(value=value):
                result = extract_phone_numbers(value)
                self.assertEqual(len(result), 2)
                self.assertEqual(
                    [item["phone_e164"] for item in result],
                    ["+919876543210", "+919123456789"]
                )

    def test_multiple_numbers_with_names(self):
        result = extract_phone_numbers(
            "9876543210 (Riya), 9123456789 (Rahul Sharma)"
        )

        self.assertEqual(len(result), 2)
        self.assertEqual(
            [item["contact_name"] for item in result],
            ["Riya", "Rahul Sharma"]
        )

    def test_invalid_numbers_are_rejected(self):
        invalid_values = [
            "98765432109876543210",
            "1234567890",
            "Sir",
            "",
            None,
        ]

        for value in invalid_values:
            with self.subTest(value=value):
                self.assertEqual(extract_phone_numbers(value), [])


if __name__ == "__main__":
    main()
