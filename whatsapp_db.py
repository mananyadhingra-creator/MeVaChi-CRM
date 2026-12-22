
import os

from sqlalchemy import text
from sqlalchemy.engine import make_url

from whatsapp_matching import (
    collect_phone_matches,
    resolve_indirect_matches,
    classify_matches
)


EXPECTED_DATABASE = "mevachi_crm_dev"
EXPECTED_HOSTS = ("localhost", "127.0.0.1")
EXPECTED_DRIVER = "mysql+pymysql"


def match_customer_records(
    incoming_phone,
    clients,
    leads,
    proposals,
    sales_pipeline,
    meetings,
    visits
):
    """
    Run the complete WhatsApp customer-matching pipeline.

    Accepts dictionaries and does not access or modify a database.
    """

    phone_matches = collect_phone_matches(
        incoming_phone=incoming_phone,
        clients=clients,
        leads=leads,
        proposals=proposals,
        sales_pipeline=sales_pipeline,
        meetings=meetings,
        visits=visits
    )

    resolved_matches = resolve_indirect_matches(
        phone_matches=phone_matches,
        clients=clients,
        leads=leads,
        proposals=proposals,
        meetings=meetings,
        sales_pipeline=sales_pipeline,
        visits=visits
    )

    result = classify_matches(resolved_matches)
    result["direct_match_count"] = len(phone_matches)

    return result


def _verify_local_environment():
    """
    Verify development mode before importing the Flask application.
    """

    environment = os.getenv("APP_ENV", "production").lower()

    if environment != "development":
        raise RuntimeError(
            "WhatsApp database reader blocked: "
            "development environment required."
        )


def _verify_local_database(app, db):
    """
    Verify both configured and actual database connection.
    """

    app_environment = app.config.get("APP_ENV")

    if app_environment != "development":
        raise RuntimeError(
            "WhatsApp database reader blocked: "
            "Flask application is not in development mode."
        )

    database_url = make_url(
        app.config["SQLALCHEMY_DATABASE_URI"]
    )

    if database_url.host not in EXPECTED_HOSTS:
        raise RuntimeError(
            "WhatsApp database reader blocked: "
            "database host is not local."
        )

    if database_url.database != EXPECTED_DATABASE:
        raise RuntimeError(
            "WhatsApp database reader blocked: "
            "unexpected database name."
        )

    if database_url.drivername != EXPECTED_DRIVER:
        raise RuntimeError(
            "WhatsApp database reader blocked: "
            "unexpected database driver."
        )

    actual_database = db.session.execute(
        text("SELECT DATABASE()")
    ).scalar_one()

    if actual_database != EXPECTED_DATABASE:
        raise RuntimeError(
            "WhatsApp database reader blocked: "
            "connected database does not match."
        )


def find_customer_by_whatsapp(incoming_phone):
    """
    Read-only WhatsApp number matching.

    Strictly restricted to the local development database.
    Only SELECT queries are performed.
    """

    # Important: block production before importing app.py.
    _verify_local_environment()

    from app import (
        app,
        db,
        APP_ENV,
        Client,
        Lead,
        Proposal,
        SalesPipeline,
        Meeting,
        Visit
    )

    if APP_ENV != "development":
        raise RuntimeError(
            "WhatsApp database reader blocked: "
            "application environment mismatch."
        )

    with app.app_context():

        _verify_local_database(app, db)

        clients = [
            {
                "client_id": row.client_id,
                "client_name": row.client_name,
                "mobile_no": row.mobile_no,
                "proposal_id": row.proposal_id
            }
            for row in db.session.query(
                Client.client_id,
                Client.client_name,
                Client.mobile_no,
                Client.proposal_id
            ).all()
        ]

        leads = [
            {
                "lead_id": row.lead_id,
                "name": row.name,
                "phone": row.phone
            }
            for row in db.session.query(
                Lead.lead_id,
                Lead.name,
                Lead.phone
            ).all()
        ]

        proposals = [
            {
                "proposal_id": row.proposal_id,
                "phone_no_client": row.phone_no_client,
                "meeting_id": row.meeting_id
            }
            for row in db.session.query(
                Proposal.proposal_id,
                Proposal.phone_no_client,
                Proposal.meeting_id
            ).all()
        ]

        sales_pipeline = [
            {
                "sales_id": row.sales_id,
                "proposal_id": row.proposal_id,
                "contact_no": row.contact_no
            }
            for row in db.session.query(
                SalesPipeline.sales_id,
                SalesPipeline.proposal_id,
                SalesPipeline.contact_no
            ).all()
        ]

        meetings = [
            {
                "meeting_id": row.meeting_id,
                "lead_id": row.lead_id,
                "contact_no": row.contact_no
            }
            for row in db.session.query(
                Meeting.meeting_id,
                Meeting.lead_id,
                Meeting.contact_no
            ).all()
        ]

        visits = [
            {
                "visit_id": row.visit_id,
                "meeting_id": row.meeting_id,
                "contact_no": row.contact_no
            }
            for row in db.session.query(
                Visit.visit_id,
                Visit.meeting_id,
                Visit.contact_no
            ).all()
        ]

        return match_customer_records(
            incoming_phone=incoming_phone,
            clients=clients,
            leads=leads,
            proposals=proposals,
            sales_pipeline=sales_pipeline,
            meetings=meetings,
            visits=visits
        )