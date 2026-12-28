import os
import json
import hmac
import hashlib
import unittest
from unittest.mock import patch

from app import (
    app, db, User, WhatsAppConversation,
    WhatsAppMessage, WhatsAppConversationEvent
)


class TestWhatsAppRouting(unittest.TestCase):

    TEST_PHONE = '+919777000114'
    TEST_SECRET = 'local_routing_test_secret'

    def setUp(self):
        self.old_env = {
            key: os.environ.get(key)
            for key in (
                'WHATSAPP_APP_SECRET',
                'WHATSAPP_ACCESS_TOKEN',
                'WHATSAPP_PHONE_NUMBER_ID',
                'WHATSAPP_GRAPH_API_VERSION',
                'OPENAI_API_KEY'
            )
        }

        os.environ['WHATSAPP_APP_SECRET'] = self.TEST_SECRET
        os.environ['OPENAI_API_KEY'] = 'mock-routing-key'

        for key in (
            'WHATSAPP_ACCESS_TOKEN',
            'WHATSAPP_PHONE_NUMBER_ID',
            'WHATSAPP_GRAPH_API_VERSION'
        ):
            os.environ.pop(key, None)

        self.client = app.test_client()
        self.temporary_user_ids = []

        with app.app_context():
            self.clean_test_data()

    def tearDown(self):
        with app.app_context():
            self.clean_test_data()

            if self.temporary_user_ids:
                User.query.filter(
                    User.user_id.in_(self.temporary_user_ids)
                ).delete(synchronize_session=False)
                db.session.commit()

        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def clean_test_data(self):
        conversations = WhatsAppConversation.query.filter_by(
            phone_e164=self.TEST_PHONE
        ).all()

        conversation_ids = [c.conversation_id for c in conversations]

        if conversation_ids:
            WhatsAppMessage.query.filter(
                WhatsAppMessage.conversation_id.in_(conversation_ids)
            ).delete(synchronize_session=False)

            WhatsAppConversationEvent.query.filter(
                WhatsAppConversationEvent.conversation_id.in_(conversation_ids)
            ).delete(synchronize_session=False)

            WhatsAppConversation.query.filter(
                WhatsAppConversation.conversation_id.in_(conversation_ids)
            ).delete(synchronize_session=False)

        db.session.commit()

    def create_employee(self, username, name):
        employee = User(
            username=username,
            password='temporary-test-password',
            full_name=name,
            role='COMMERCIALS',
            email=f'{username}@routing-test.invalid',
            is_active='YES'
        )
        db.session.add(employee)
        db.session.flush()
        self.temporary_user_ids.append(employee.user_id)
        return employee

    def send_message(self, message_text, intent):
        payload = {
            'object': 'whatsapp_business_account',
            'entry': [{
                'changes': [{
                    'field': 'messages',
                    'value': {
                        'contacts': [{
                            'wa_id': '919777000114',
                            'profile': {'name': 'Routing Test'}
                        }],
                        'messages': [{
                            'from': '919777000114',
                            'id': f'w?amid.ROUTING_{intent}',
                            'type': 'text',
                            'text': {'body': message_text}
                        }]
                    }
                }]
            }]
        }

        # Remove any accidental zero-width character from the test ID.
        payload['entry'][0]['changes'][0]['value']['messages'][0]['id'] = (
            f'wamid.ROUTING_{intent}'
        )

        body = json.dumps(payload).encode()
        signature = 'sha256=' + hmac.new(
            self.TEST_SECRET.encode(),
            body,
            hashlib.sha256
        ).hexdigest()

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
        ), patch(
            'app.classify_customer_intent',
            return_value=intent
        ) as classifier:
            response = self.client.post(
                '/webhook/whatsapp',
                data=body,
                content_type='application/json',
                headers={'X-Hub-Signature-256': signature}
            )

        classifier.assert_called_once()
        return response

    def test_service_cmc_routes_to_gungun_without_meta_credentials(self):
        response = self.send_message(
            'Mujhe machine ki servicing chahiye',
            'SERVICE_CMC'
        )

        self.assertEqual(response.status_code, 200)

        with app.app_context():
            conversation = WhatsAppConversation.query.filter_by(
                phone_e164=self.TEST_PHONE
            ).first()

            gungun = User.query.filter(
                User.full_name.ilike('%Gungun%'),
                User.role == 'COMMERCIALS',
                User.is_active == 'YES'
            ).first()

            self.assertIsNotNone(gungun)
            self.assertEqual(conversation.assigned_to, gungun.user_id)
            self.assertEqual(conversation.handling_mode, 'HUMAN')

    def test_product_general_routes_to_sushmita_or_minakshi(self):
        with app.app_context():
            sushmita = self.create_employee(
                'routing_sushmita_test',
                'Sushmita Routing Test'
            )
            minakshi = self.create_employee(
                'routing_minakshi_test',
                'Minakshi Routing Test'
            )
            db.session.commit()

            allowed_ids = {sushmita.user_id, minakshi.user_id}

        response = self.send_message(
            'What products do you offer?',
            'PRODUCT_GENERAL'
        )

        self.assertEqual(response.status_code, 200)

        with app.app_context():
            conversation = WhatsAppConversation.query.filter_by(
                phone_e164=self.TEST_PHONE
            ).first()

            self.assertIn(conversation.assigned_to, allowed_ids)
            self.assertEqual(conversation.handling_mode, 'HUMAN')
    def test_service_cmc_without_employee_switches_to_human_mode(self):
        with app.app_context():
            empty_query = User.query.filter(False)

            with patch.object(
                User,
                'query',
                new=empty_query
            ):
                response = self.send_message(
                    'Mujhe machine ki servicing chahiye',
                    'SERVICE_CMC'
                )

        self.assertEqual(response.status_code, 200)

        with app.app_context():
            conversation = WhatsAppConversation.query.filter_by(
                phone_e164=self.TEST_PHONE
            ).first()

            self.assertEqual(conversation.handling_mode, 'HUMAN')
            self.assertIsNone(conversation.assigned_to)

            event = WhatsAppConversationEvent.query.filter_by(
                conversation_id=conversation.conversation_id,
                event_type='ROUTING_FAILED'
            ).first()

            self.assertIsNotNone(event)
    def test_human_request_switches_mode_without_assignment(self):
        response = self.send_message(
            'Please connect me to a human',
            'HUMAN_REQUEST'
        )

        self.assertEqual(response.status_code, 200)

        with app.app_context():
            conversation = WhatsAppConversation.query.filter_by(
                phone_e164=self.TEST_PHONE
            ).first()

            self.assertEqual(conversation.handling_mode, 'HUMAN')
            self.assertIsNone(conversation.assigned_to)


if __name__ == '__main__':
    unittest.main()
