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

    @patch('app.classify_appointment_reply', return_value='CONFIRM')
    def test_customer_yes_confirms_alternative(self, mock_classifier):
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

    @patch('app.classify_appointment_reply', return_value='DECLINE')
    def test_customer_no_requests_another_alternative(self, mock_classifier):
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

    @patch('app.classify_appointment_reply', return_value='CONFIRM')
    def test_duplicate_yes_webhook_does_not_duplicate_message(self, mock_classifier):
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


    @patch('app.classify_appointment_reply', return_value='CONFIRM')
    def test_hinglish_full_sentence_confirms_appointment(self, mock_classifier):
        response = self.send_reply(
            'Haan ji, ye date mere liye bilkul theek hai.',
            'wamid.APPOINTMENT_HINGLISH_CONFIRM'
        )

        self.assertEqual(response.status_code, 200)

        with app.app_context():
            appointment = db.session.get(
                WhatsAppAppointment,
                self.appointment_id
            )
            self.assertEqual(appointment.status, 'CONFIRMED')
            self.assertIsNotNone(appointment.customer_confirmed_at)

    @patch('app.classify_appointment_reply', return_value='DECLINE')
    def test_hindi_request_for_another_date_declines_slot(self, mock_classifier):
        response = self.send_reply(
            'Nahi ji, us din possible nahi hoga. Koi doosri date bata dijiye.',
            'wamid.APPOINTMENT_HINDI_DECLINE'
        )

        self.assertEqual(response.status_code, 200)

        with app.app_context():
            appointment = db.session.get(
                WhatsAppAppointment,
                self.appointment_id
            )
            self.assertEqual(appointment.status, 'ALTERNATIVE_REQUIRED')

    @patch('app.classify_appointment_reply', return_value='UNCLEAR')
    def test_ambiguous_reply_requires_employee_review(self, mock_classifier):
        response = self.send_reply(
            'Okay ji, main check karke batati hoon.',
            'wamid.APPOINTMENT_UNCLEAR'
        )

        self.assertEqual(response.status_code, 200)

        with app.app_context():
            appointment = db.session.get(
                WhatsAppAppointment,
                self.appointment_id
            )
            conversation = db.session.get(
                WhatsAppConversation,
                self.conversation_id
            )
            event = WhatsAppConversationEvent.query.filter_by(
                conversation_id=self.conversation_id,
                event_type='APPOINTMENT_REPLY_REVIEW_REQUIRED'
            ).first()

            self.assertEqual(appointment.status, 'ALTERNATIVE_PROPOSED')
            self.assertIsNone(appointment.customer_confirmed_at)
            self.assertEqual(conversation.handling_mode, 'HUMAN')
            self.assertIsNotNone(event)


    @patch('app.classify_appointment_reply', return_value='UNCLEAR')
    def test_new_unclear_reply_after_resolution_creates_new_review(self, mock_classifier):
        self.send_reply(
            'Okay, let me check.',
            'wamid.APPOINTMENT_FIRST_UNCLEAR'
        )

        with app.app_context():
            db.session.add(WhatsAppConversationEvent(
                conversation_id=self.conversation_id,
                event_type='APPOINTMENT_REPLY_REVIEW_RESOLVED',
                performed_by=None,
                old_value='REVIEW_REQUIRED',
                new_value='RESOLVED',
                details=f'appointment_id={self.appointment_id}; Employee handled appointment.'
            ))
            db.session.commit()

        self.send_reply(
            'I am not sure, please call me.',
            'wamid.APPOINTMENT_SECOND_UNCLEAR'
        )

        with app.app_context():
            conversation = db.session.get(
                WhatsAppConversation,
                self.conversation_id
            )
            appointment = db.session.get(
                WhatsAppAppointment,
                self.appointment_id
            )

            review_events = WhatsAppConversationEvent.query.filter_by(
                conversation_id=self.conversation_id,
                event_type='APPOINTMENT_REPLY_REVIEW_REQUIRED'
            ).count()

            self.assertEqual(review_events, 2)
            self.assertEqual(appointment.status, 'ALTERNATIVE_PROPOSED')
            self.assertEqual(conversation.handling_mode, 'HUMAN')

    @patch('app.classify_appointment_reply', return_value='UNCLEAR')
    def test_inbox_shows_employee_review_required_badge(self, mock_classifier):
        self.send_reply(
            'Okay ji, main check karke batati hoon.',
            'wamid.APPOINTMENT_REVIEW_BADGE'
        )

        with self.client.session_transaction() as sess:
            sess['user_id'] = 1
            sess['role'] = 'ADMIN'

        response = self.client.get(
            f'/whatsapp?conversation_id={self.conversation_id}'
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            b'Employee Review Required',
            response.data
        )


if __name__ == '__main__':
    import unittest
    unittest.main()
