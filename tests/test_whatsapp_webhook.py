import os
import json
import hmac
import hashlib
from unittest import TestCase
from unittest.mock import patch

from app import app, db, WhatsAppConversation, WhatsAppMessage


class TestWhatsAppWebhook(TestCase):

    TEST_PHONE = '+919777000112'
    TEST_WA_ID = 'wamid.WEBHOOK_REGRESSION_TEST_001'
    TEST_SECRET = 'local_webhook_test_secret'

    def setUp(self):
        self.env_patch = patch.dict(
            os.environ,
            {'WHATSAPP_APP_SECRET': self.TEST_SECRET}
        )
        self.env_patch.start()

        self.client = app.test_client()

    def tearDown(self):
        with app.app_context():
            message = WhatsAppMessage.query.filter_by(
                wa_message_id=self.TEST_WA_ID
            ).first()

            conversation = WhatsAppConversation.query.filter_by(
                phone_e164=self.TEST_PHONE
            ).first()

            if message:
                db.session.delete(message)
                db.session.commit()

            if conversation:
                db.session.delete(conversation)
                db.session.commit()

        self.env_patch.stop()

    def make_payload(self):
        return {
            'object': 'whatsapp_business_account',
            'entry': [{
                'changes': [{
                    'field': 'messages',
                    'value': {
                        'contacts': [{
                            'wa_id': '919777000112',
                            'profile': {'name': 'Webhook Test'}
                        }],
                        'messages': [{
                            'from': '919777000112',
                            'id': self.TEST_WA_ID,
                            'type': 'text',
                            'text': {'body': 'Webhook regression test'}
                        }]
                    }
                }]
            }]
        }

    def send_webhook(self, valid_signature=True):
        body = json.dumps(self.make_payload()).encode()

        signature = 'sha256=' + hmac.new(
            self.TEST_SECRET.encode(),
            body,
            hashlib.sha256
        ).hexdigest()

        if not valid_signature:
            signature = 'sha256=invalid'

        return self.client.post(
            '/webhook/whatsapp',
            data=body,
            content_type='application/json',
            headers={'X-Hub-Signature-256': signature}
        )

    def test_unmatched_customer_and_duplicate_delivery(self):
        unmatched_result = {
            'status': 'unmatched',
            'entity_type': None,
            'entities': [],
            'evidence': [],
            'direct_match_count': 0
        }

        with patch(
            'app.match_customer_records',
            return_value=unmatched_result
        ) as matcher:

            first = self.send_webhook()
            second = self.send_webhook()

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        matcher.assert_called_once()

        with app.app_context():
            conversation = WhatsAppConversation.query.filter_by(
                phone_e164=self.TEST_PHONE
            ).first()

            messages = WhatsAppMessage.query.filter_by(
                wa_message_id=self.TEST_WA_ID
            ).all()

            self.assertIsNotNone(conversation)
            self.assertIsNone(conversation.client_id)
            self.assertIsNone(conversation.lead_id)
            self.assertEqual(len(messages), 1)

    def test_invalid_signature_is_rejected(self):
        response = self.send_webhook(valid_signature=False)

        self.assertEqual(response.status_code, 403)

        with app.app_context():
            conversation = WhatsAppConversation.query.filter_by(
                phone_e164=self.TEST_PHONE
            ).first()

            message = WhatsAppMessage.query.filter_by(
                wa_message_id=self.TEST_WA_ID
            ).first()

            self.assertIsNone(conversation)
            self.assertIsNone(message)


if __name__ == '__main__':
    import unittest
    unittest.main()
