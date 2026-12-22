import os
import unittest
from unittest.mock import patch, Mock

from whatsapp_ai import generate_ai_reply, classify_customer_intent


class TestWhatsAppAI(unittest.TestCase):

    @patch.dict(os.environ, {}, clear=True)
    def test_missing_api_key(self):
        with self.assertRaises(RuntimeError):
            generate_ai_reply("Hello")

    @patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"})
    def test_empty_customer_message(self):
        with self.assertRaises(ValueError):
            generate_ai_reply("   ")

    @patch("whatsapp_ai.requests.post")
    @patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"})
    def test_successful_reply(self, mock_post):
        response = Mock()
        response.json.return_value = {
            "choices": [{
                "message": {"content": "Hello! How can I help you?"}
            }]
        }
        mock_post.return_value = response

        result = generate_ai_reply("Hello")

        self.assertEqual(result, "Hello! How can I help you?")
        mock_post.assert_called_once()

    @patch("whatsapp_ai.requests.post")
    @patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"})
    def test_language_instructions_and_history(self, mock_post):
        response = Mock()
        response.json.return_value = {
            "choices": [{
                "message": {"content": "Ji, bilkul!"}
            }]
        }
        mock_post.return_value = response

        result = generate_ai_reply(
            "Mujhe service chahiye",
            [{"role": "assistant", "content": "Namaste!"}]
        )

        sent_messages = mock_post.call_args.kwargs["json"]["messages"]
        system_prompt = sent_messages[0]["content"]

        self.assertIn("Hinglish", system_prompt)
        self.assertIn("Hindi", system_prompt)
        self.assertEqual(sent_messages[1]["content"], "Namaste!")
        self.assertEqual(result, "Ji, bilkul!")

    @patch("whatsapp_ai.requests.post")
    @patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"})
    def test_api_failure_propagates(self, mock_post):
        response = Mock()
        response.raise_for_status.side_effect = Exception("API unavailable")
        mock_post.return_value = response

        with self.assertRaises(Exception):
            generate_ai_reply("Hello")


class TestWhatsAppIntentClassification(unittest.TestCase):

    @patch.dict(os.environ, {}, clear=True)
    def test_missing_api_key(self):
        with self.assertRaises(RuntimeError):
            classify_customer_intent("I need a service appointment")

    @patch("whatsapp_ai.requests.post")
    @patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"})
    def test_service_cmc_classification(self, mock_post):
        mock_post.return_value.json.return_value = {
            "choices": [{"message": {"content": "SERVICE_CMC"}}]
        }
        self.assertEqual(
            classify_customer_intent("Mujhe machine ki servicing chahiye"),
            "SERVICE_CMC"
        )

    @patch("whatsapp_ai.requests.post")
    @patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"})
    def test_product_general_classification(self, mock_post):
        mock_post.return_value.json.return_value = {
            "choices": [{"message": {"content": "PRODUCT_GENERAL"}}]
        }
        self.assertEqual(
            classify_customer_intent("What is the price of your product?"),
            "PRODUCT_GENERAL"
        )

    @patch("whatsapp_ai.requests.post")
    @patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"})
    def test_human_request_classification(self, mock_post):
        mock_post.return_value.json.return_value = {
            "choices": [{"message": {"content": "HUMAN_REQUEST"}}]
        }
        self.assertEqual(
            classify_customer_intent("I want to talk to a real person"),
            "HUMAN_REQUEST"
        )

    @patch("whatsapp_ai.requests.post")
    @patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"})
    def test_other_classification(self, mock_post):
        mock_post.return_value.json.return_value = {
            "choices": [{"message": {"content": "OTHER"}}]
        }
        self.assertEqual(classify_customer_intent("Hello"), "OTHER")

    @patch("whatsapp_ai.requests.post")
    @patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"})
    def test_invalid_category_falls_back_to_other(self, mock_post):
        mock_post.return_value.json.return_value = {
            "choices": [{"message": {"content": "SOMETHING_ELSE"}}]
        }
        self.assertEqual(
            classify_customer_intent("Some message"),
            "OTHER"
        )

    @patch("whatsapp_ai.requests.post")
    @patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"})
    def test_api_failure_propagates(self, mock_post):
        mock_post.return_value.raise_for_status.side_effect = Exception(
            "API unavailable"
        )
        with self.assertRaises(Exception):
            classify_customer_intent("Need help")



if __name__ == "__main__":
    unittest.main()
