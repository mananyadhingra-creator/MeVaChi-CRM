import os
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app import (
    app,
    db,
    Client,
    WhatsAppServiceReminder,
    process_service_due_reminders
)


class TestWhatsAppServiceReminders(TestCase):

    TEST_PHONE = "9876543210"

    def setUp(self):
        self.env = patch.dict(os.environ, {
            "WHATSAPP_OUTBOUND_ENABLED": "YES",
            "WHATSAPP_ACCESS_TOKEN": "test_token",
            "WHATSAPP_PHONE_NUMBER_ID": "test_phone_id",
            "WHATSAPP_GRAPH_API_VERSION": "vXX.X",
            "WHATSAPP_SERVICE_TEMPLATE_NAME": "service_due_reminder",
            "WHATSAPP_SERVICE_TEMPLATE_LANGUAGE": "en"
        })
        self.env.start()

        with app.app_context():
            self.client_record = Client(
                client_name="Service Reminder Test",
                mobile_no=self.TEST_PHONE,
                activation_date=date.today() - timedelta(days=400),
                service_interval_days=365
            )
            db.session.add(self.client_record)
            db.session.commit()
            self.client_id = self.client_record.client_id

    def tearDown(self):
        with app.app_context():
            WhatsAppServiceReminder.query.filter_by(
                client_id=self.client_id
            ).delete(synchronize_session=False)

            Client.query.filter_by(
                client_id=self.client_id
            ).delete(synchronize_session=False)

            db.session.commit()

        self.env.stop()

    def get_client(self):
        with app.app_context():
            return db.session.get(Client, self.client_id)

    def test_successful_reminder_is_recorded(self):
        fake_response = SimpleNamespace(
            ok=True,
            json=lambda: {
                "messages": [{"id": "wamid.TEST_SERVICE_001"}]
            }
        )

        with app.app_context(), patch(
            "app.requests.post",
            return_value=fake_response
        ) as mock_post:
            client_record = db.session.get(Client, self.client_id)

            result = process_service_due_reminders(
                clients=[client_record]
            )

            reminder = WhatsAppServiceReminder.query.filter_by(
                client_id=self.client_id
            ).one()

            self.assertEqual(result["sent"], 1)
            self.assertEqual(reminder.status, "SENT")
            self.assertEqual(
                reminder.wa_message_id,
                "wamid.TEST_SERVICE_001"
            )
            mock_post.assert_called_once()

    def test_successful_reminder_is_not_sent_twice(self):
        fake_response = SimpleNamespace(
            ok=True,
            json=lambda: {
                "messages": [{"id": "wamid.TEST_SERVICE_002"}]
            }
        )

        with app.app_context(), patch(
            "app.requests.post",
            return_value=fake_response
        ) as mock_post:
            client_record = db.session.get(Client, self.client_id)

            first = process_service_due_reminders(
                clients=[client_record]
            )
            second = process_service_due_reminders(
                clients=[client_record]
            )

            self.assertEqual(first["sent"], 1)
            self.assertEqual(second["skipped"], 1)
            mock_post.assert_called_once()

    def test_multiple_phone_numbers_are_skipped(self):
        with app.app_context(), patch(
            "app.requests.post"
        ) as mock_post:
            client_record = db.session.get(Client, self.client_id)
            client_record.mobile_no = (
                "9876543210, 9876543211"
            )
            db.session.commit()

            result = process_service_due_reminders(
                clients=[client_record]
            )

            self.assertEqual(result["sent"], 0)
            self.assertEqual(result["skipped"], 1)
            mock_post.assert_not_called()

    def test_missing_template_prevents_sending(self):
        with patch.dict(os.environ, {
            "WHATSAPP_SERVICE_TEMPLATE_NAME": ""
        }):
            with app.app_context(), patch(
                "app.requests.post"
            ) as mock_post:
                client_record = db.session.get(
                    Client, self.client_id
                )

                result = process_service_due_reminders(
                    clients=[client_record]
                )

                self.assertIn("reason", result)
                mock_post.assert_not_called()

    def test_missing_service_interval_is_skipped(self):
        with app.app_context(), patch(
            "app.requests.post"
        ) as mock_post:
            client_record = db.session.get(
                Client, self.client_id
            )
            client_record.service_interval_days = None
            db.session.commit()

            result = process_service_due_reminders(
                clients=[client_record]
            )

            self.assertEqual(result["sent"], 0)
            self.assertEqual(result["skipped"], 1)
            mock_post.assert_not_called()



    def test_stale_sending_reminder_requires_manual_review(self):
        with app.app_context(), patch(
            "app.requests.post"
        ) as mock_post:
            reminder = WhatsAppServiceReminder(
                client_id=self.client_id,
                service_due_date=date.today() - timedelta(days=35),
                recipient_phone="+919876543210",
                status="SENDING",
                attempt_started_at=datetime.utcnow() - timedelta(hours=1)
            )
            db.session.add(reminder)
            db.session.commit()

            client_record = db.session.get(Client, self.client_id)
            result = process_service_due_reminders(
                clients=[client_record]
            )

            db.session.refresh(reminder)
            self.assertEqual(result["sent"], 0)
            self.assertEqual(result["skipped"], 1)
            self.assertEqual(reminder.status, "REVIEW_REQUIRED")
            mock_post.assert_not_called()

if __name__ == "__main__":
    import unittest
    unittest.main()
