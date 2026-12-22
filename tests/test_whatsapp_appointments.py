import os
import json
import hmac
import hashlib
from datetime import date, datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

from app import (
    app,
    db,
    WhatsAppConversation,
    WhatsAppMessage,
    WhatsAppAppointment,
    WhatsAppConversationEvent
)


class TestWhatsAppAppointments(TestCase):

    TEST_PHONE = '+919777000113'
    TEST_SECRET = 'local_appointment_test_secret'

    def clean_test_data(self):
        with app.app_context():
            conversations = WhatsAppConversation.query.filter_by(
                phone_e164=self.TEST_PHONE
            ).all()

            conversation_ids = [
                item.conversation_id for item in conversations
            ]

            if conversation_ids:
                WhatsAppMessage.query.filter(
                    WhatsAppMessage.conversation_id.in_(conversation_ids)
                ).delete(synchronize_session=False)

                WhatsAppAppointment.query.filter(
                    WhatsAppAppointment.conversation_id.in_(conversation_ids)
                ).delete(synchronize_session=False)

                WhatsAppConversationEvent.query.filter(
                    WhatsAppConversationEvent.conversation_id.in_(conversation_ids)
                ).delete(synchronize_session=False)

                WhatsAppConversation.query.filter(
                    WhatsAppConversation.conversation_id.in_(conversation_ids)
                ).delete(synchronize_session=False)

                db.session.commit()

    def setUp(self):
        self.clean_test_data()

        self.env_patch = patch.dict(
            os.environ,
            {'WHATSAPP_APP_SECRET': self.TEST_SECRET}
        )
        self.env_patch.start()
        self.client = app.test_client()

        with app.app_context():
            self.conversation = WhatsAppConversation(
                phone_e164=self.TEST_PHONE,
                display_name='Appointment Test',
                status='OPEN',
                handling_mode='AI'
            )
            db.session.add(self.conversation)
            db.session.commit()
            self.conversation_id = self.conversation.conversation_id

            self.appointment = WhatsAppAppointment(
                conversation_id=self.conversation_id,
                appointment_type='SERVICE',
                requested_date=date.today() + timedelta(days=5),
                requested_slot='FIRST_HALF',
                proposed_date=date.today() + timedelta(days=7),
                proposed_slot='SECOND_HALF',
                status='ALTERNATIVE_PROPOSED'
            )
            db.session.add(self.appointment)
            db.session.commit()
            self.appointment_id = self.appointment.appointment_id

    def tearDown(self):
        self.clean_test_data()
        self.env_patch.stop()

    def send_reply(self, reply, message_id):
        payload = {
            'object': 'whatsapp_business_account',
            'entry': [{
                'changes': [{
                    'field': 'messages',
                    'value': {
                        'contacts': [{
                            'wa_id': '919777000113',
                            'profile': {'name': 'Appointment Test'}
                        }],
                        'messages': [{
                            'from': '919777000113',
                            'id': message_id,
                            'type': 'text',
                            'text': {'body': reply}
                        }]
                    }
                }]
            }]
        }

        body = json.dumps(payload).encode()
        signature = 'sha256=' + hmac.new(
            self.TEST_SECRET.encode(),
            body,
            hashlib.sha256
        ).hexdigest()

        return self.client.post(
            '/webhook/whatsapp',
            data=body,
            content_type='application/json',
            headers={'X-Hub-Signature-256': signature}
        )

    def test_customer_yes_confirms_alternative(self):
        response = self.send_reply(
            'YES',
            'wamid.APPOINTMENT_YES_TEST'
        )

        self.assertEqual(response.status_code, 200)

        with app.app_context():
            appointment = db.session.get(
                WhatsAppAppointment,
                self.appointment_id
            )
            self.assertEqual(appointment.status, 'CONFIRMED')
            self.assertIsNotNone(appointment.customer_confirmed_at)

    def test_customer_no_requests_another_alternative(self):
        response = self.send_reply(
            'NO',
            'wamid.APPOINTMENT_NO_TEST'
        )

        self.assertEqual(response.status_code, 200)

        with app.app_context():
            appointment = db.session.get(
                WhatsAppAppointment,
                self.appointment_id
            )
            self.assertEqual(appointment.status, 'ALTERNATIVE_REQUIRED')
            self.assertIsNone(appointment.customer_confirmed_at)

    def test_duplicate_yes_webhook_does_not_duplicate_message(self):
        message_id = 'wamid.APPOINTMENT_DUPLICATE_TEST'

        first = self.send_reply('YES', message_id)
        second = self.send_reply('YES', message_id)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)

        with app.app_context():
            count = WhatsAppMessage.query.filter_by(
                wa_message_id=message_id
            ).count()

            appointment = db.session.get(
                WhatsAppAppointment,
                self.appointment_id
            )

            self.assertEqual(count, 1)
            self.assertEqual(appointment.status, 'CONFIRMED')


if __name__ == '__main__':
    import unittest
    unittest.main()
