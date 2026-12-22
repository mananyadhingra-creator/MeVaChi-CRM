import os
from unittest import TestCase
from unittest.mock import Mock, patch

from app import app, db
from whatsapp_db import find_customer_by_whatsapp


class TestWhatsAppDatabaseSafety(TestCase):

    def test_production_environment_is_blocked(self):
        with patch.dict(os.environ, {"APP_ENV": "production"}):
            with self.assertRaisesRegex(
                RuntimeError,
                "development environment required"
            ):
                find_customer_by_whatsapp("9876543210")

    def test_azure_host_is_blocked(self):
        azure_url = (
            "mysql+pymysql://test:test@"
            "mevachi-crm-db.mysql.database.azure.com:3306/"
            "mevachi_crm"
        )

        with patch.dict(os.environ, {"APP_ENV": "development"}):
            with patch.dict(app.config, {
                "SQLALCHEMY_DATABASE_URI": azure_url
            }):
                with self.assertRaisesRegex(
                    RuntimeError,
                    "database host is not local"
                ):
                    find_customer_by_whatsapp("9876543210")

    def test_wrong_database_name_is_blocked(self):
        wrong_url = (
            "mysql+pymysql://test:test@"
            "127.0.0.1:3306/mevachi_crm"
        )

        with patch.dict(os.environ, {"APP_ENV": "development"}):
            with patch.dict(app.config, {
                "SQLALCHEMY_DATABASE_URI": wrong_url
            }):
                with self.assertRaisesRegex(
                    RuntimeError,
                    "unexpected database name"
                ):
                    find_customer_by_whatsapp("9876543210")

    def test_correct_local_database_uses_read_only_queries(self):

        empty_result = Mock()
        empty_result.all.return_value = []

        database_result = Mock()
        database_result.scalar_one.return_value = "mevachi_crm_dev"

        with patch.dict(os.environ, {"APP_ENV": "development"}):
            with patch.dict(app.config, {
                "SQLALCHEMY_DATABASE_URI": (
                    "mysql+pymysql://root:local@"
                    "127.0.0.1:3306/mevachi_crm_dev"
                )
            }):
                with patch.object(
                    db.session,
                    "execute",
                    return_value=database_result
                ) as mock_execute:

                    with patch.object(
                        db.session,
                        "query",
                        return_value=empty_result
                    ) as mock_query:

                        result = find_customer_by_whatsapp(
                            "1234567890"
                        )

        self.assertEqual(result["status"], "unmatched")
        self.assertEqual(result["direct_match_count"], 0)
        self.assertEqual(result["entities"], [])

        mock_execute.assert_called_once()
        self.assertEqual(mock_query.call_count, 6)


if __name__ == "__main__":
    from unittest import main
    main()
