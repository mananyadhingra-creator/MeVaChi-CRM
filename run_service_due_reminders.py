import os
import sys
from app import (
    app,
    get_service_due_reminder_dry_run,
    process_service_due_reminders
)

def main():
    with app.app_context():
        if os.getenv("SERVICE_REMINDERS_SEND_ENABLED") == "YES":
            result = process_service_due_reminders()
            print("LIVE SEND RESULT:", result)
            if result.get("failed", 0) > 0:
                sys.exit(1)
            return

        report = get_service_due_reminder_dry_run()
        print("\nSERVICE REMINDER DRY-RUN")
        print("No WhatsApp messages sent.")
        print("Eligible:", report["eligible"])
        print("Already sent:", report["already_sent"])
        print("Skipped:", report["skipped"])

        for customer in report["customers"]:
            print(
                f'Client ID: {customer["client_id"]} | '
                f'{customer["client_name"]} | '
                f'Due: {customer["due_date"]}'
            )

if __name__ == "__main__":
    main()
