from flask import Flask, flash, render_template, request, redirect, url_for, session, send_file, jsonify, abort
from flask_login import login_required, current_user
from flask_sqlalchemy import SQLAlchemy
from datetime import datetime, timedelta, date, UTC
import os
import secrets
import hmac
from PIL import Image
from werkzeug.utils import secure_filename
from sqlalchemy import func, extract, text
from sqlalchemy import or_
from werkzeug.security import (
    generate_password_hash,
    check_password_hash
)
from docxtpl import DocxTemplate
from num2words import num2words
from openpyxl import Workbook
from flask import send_file
from io import BytesIO
import time
from helpers import (
    export_to_excel,
    apply_export_filters,
    export_filtered_query
)
from decimal import Decimal, ROUND_HALF_UP

from whatsapp_media_utils import (
    validate_product_media,
    generate_product_media_filename
)
from whatsapp_db import match_customer_records
from whatsapp_utils import extract_phone_numbers, normalize_indian_mobile
from whatsapp_ai import generate_ai_reply, classify_customer_intent, classify_appointment_reply

from zoneinfo import ZoneInfo

import requests

import platform

from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)

def whatsapp_outbound_enabled():
    return os.getenv(
        'WHATSAPP_OUTBOUND_ENABLED', 'NO'
    ).strip().upper() == 'YES'

app.add_template_filter(
    normalize_indian_mobile,
    "phone_e164"
)

UPLOAD_FOLDER = os.path.join(
    app.root_path,
    'static'
)

app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER

PRODUCT_MEDIA_FOLDER = os.path.join(
    app.instance_path,
    'product_media'
)

app.config['PRODUCT_MEDIA_FOLDER'] = PRODUCT_MEDIA_FOLDER

os.makedirs(
    PRODUCT_MEDIA_FOLDER,
    exist_ok=True
)

os.makedirs(
    os.path.join(
        app.config['UPLOAD_FOLDER'],
        'drawings'
    ),
    exist_ok=True
)

os.makedirs(
    os.path.join(
        app.config['UPLOAD_FOLDER'],
        'proposals'
    ),
    exist_ok=True
)

os.makedirs(
    os.path.join(
        app.config['UPLOAD_FOLDER'],
        'invoices'
    ),
    exist_ok=True
)

os.makedirs(
    os.path.join(
        app.config['UPLOAD_FOLDER'],
        'installations'
    ),
    exist_ok=True
)

app.config["SECRET_KEY"] = os.getenv("SECRET_KEY")

if not app.config["SECRET_KEY"]:
    raise RuntimeError("SECRET_KEY environment variable is not configured.")

APP_ENV = os.getenv(
    "APP_ENV",
    "production"
).lower()

app.config["APP_ENV"] = APP_ENV

if APP_ENV == "development":

    DATABASE_URL = os.getenv("DATABASE_URL")

    if not DATABASE_URL:
        raise RuntimeError(
            "DATABASE_URL is missing in development environment."
        )

else:

    if platform.system() == "Windows":

        DATABASE_URL = (
            "mysql+pymysql://mevachiadmin:MananyaCRM%23123@"
            "mevachi-crm-db.mysql.database.azure.com:3306/mevachi_crm"
        )

        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
            "connect_args": {
                "ssl": {"check_hostname": False}
            }
        }

    else:

        DATABASE_URL = (
            "mysql+pymysql://mevachiadmin:MananyaCRM%23123@"
            "mevachi-crm-db.mysql.database.azure.com:3306/mevachi_crm"
            "?ssl_ca=/etc/ssl/certs/ca-certificates.crt"
        )

app.config["SQLALCHEMY_DATABASE_URI"] = DATABASE_URL
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)

def normalize_discard_reason(reason):

    reason = (reason or '').strip()

    allowed_reasons = {
        'Price Issue',
        'Purchased from Somewhere Else',
        'Not Planning to Buy Right Now',
        'Declined by MeVaChi',
        'None'
    }

    if reason in allowed_reasons:
        return reason

    if reason.startswith('Others:'):

        other_text = reason[len('Others:'):].strip()

        if other_text:
            return f'Others: {other_text}'

    raise ValueError('Please select a valid discard reason.')

def archive_record(
    source_module,
    source_record_id,
    archive_type,
    discard_reason=None
):

    source_module = source_module.upper()
    archive_type = archive_type.upper()

    allowed_modules = {
        'LEAD',
        'MEETING',
        'PROPOSAL'
    }

    allowed_archive_types = {
        'NEVER_PICKS',
        'DISCARDED',
        'INSTALLED'
    }

    if source_module not in allowed_modules:
        raise ValueError("Invalid archive module.")

    if archive_type not in allowed_archive_types:
        raise ValueError("Invalid archive type.")

    if archive_type == 'DISCARDED':

        discard_reason = normalize_discard_reason(
            discard_reason
        )

    else:

        discard_reason = None

    if archive_type in (
        'NEVER_PICKS',
        'INSTALLED'
    ):
        discard_reason = None

    archive = RecordArchive.query.filter_by(
        source_module=source_module,
        source_record_id=source_record_id
    ).first()

    if archive:

        archive.archive_type = archive_type
        archive.archived_by = session.get('username')
        archive.discard_reason = discard_reason

    else:

        archive = RecordArchive(
            source_module=source_module,
            source_record_id=source_record_id,
            archive_type=archive_type,
            archived_by=session.get('username'),
            discard_reason=discard_reason
        )

        db.session.add(archive)

    return archive

def is_record_archived(source_module, source_record_id):

    return RecordArchive.query.filter_by(
        source_module=source_module.upper(),
        source_record_id=source_record_id
    ).first() is not None

MONTH_NAMES = [
    'Jan','Feb','Mar','Apr',
    'May','Jun','Jul','Aug',
    'Sep','Oct','Nov','Dec'
]



def get_greeting():

    hour = datetime.now(
        ZoneInfo("Asia/Kolkata")
    ).hour

    if 5 <= hour < 12:

        return "Good Morning"

    elif 12 <= hour < 17:

        return "Good Afternoon"

    elif 17 <= hour < 19:

        return "Good Evening"

    else:

        return "Working Late"

def update_client_status(client):

    today = datetime.today().date()

# ---------- CMC ----------

    if client.next_cmc_renewal_date:

        days_remaining = (
            client.next_cmc_renewal_date - today
        ).days

        client.cmc_due_days = max(0, 365 - days_remaining)

        client.cmc_due = (
            "YES"
            if client.cmc_due_days >= 345
            else "NO"
        )

    else:

        client.cmc_due_days = None
        client.cmc_due = "NO"

    if client.last_service_date:

        client.last_service_days = (
            today -
            client.last_service_date
        ).days

    elif client.activation_date:

        client.last_service_days = (
            today -
            client.activation_date
        ).days

    else:

        client.last_service_days = 0

    client.service_due = (
        'YES'
        if (
            client.service_interval_days is not None
            and client.service_interval_days > 0
            and client.last_service_days >= client.service_interval_days
        )
        else 'NO'
    )

def get_dashboard_notifications(

    username,

    role

):

    today = date.today()

    notifications = []



    if role == 'SALES':

        lead_base = Lead.query.filter(
            Lead.record_owner == username
        )

        meeting_base = Meeting.query.filter(
            Meeting.record_owner == username
        )

        proposal_base = Proposal.query.filter(
            Proposal.record_owner == username
        )

        pipeline_base = SalesPipeline.query.filter(
            SalesPipeline.record_owner == username
        )

    elif role == 'COMMERCIALS':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [

            user.username

            for user in commercial_users

        ]

        lead_base = Lead.query.filter(
            Lead.record_owner.in_(usernames)
        )

        meeting_base = Meeting.query.filter(
            Meeting.record_owner.in_(usernames)
        )

        proposal_base = Proposal.query.filter(
            Proposal.record_owner.in_(usernames)
        )

        pipeline_base = SalesPipeline.query.filter(
            SalesPipeline.record_owner.in_(usernames)
        )



    else:

        lead_base = Lead.query.filter(
            Lead.record_owner == username
        )

        meeting_base = Meeting.query.filter(
            Meeting.record_owner == username
        )

        proposal_base = Proposal.query.filter(
            Proposal.record_owner == username
        )

        pipeline_base = SalesPipeline.query.filter(
            SalesPipeline.record_owner == username
        )

    lead_base = lead_base.filter(
        or_(
            Lead.status.is_(None),
            ~Lead.status.in_([
                'Proposal Sent',
                'Advance Received'
            ])
        )
    )

    # ========================================
    # EXCLUDE ARCHIVED RECORDS FROM NOTIFICATIONS
    # ========================================

    archived_leads = db.session.query(
        RecordArchive.source_record_id
    ).filter(
        RecordArchive.source_module == 'LEAD'
    )

    archived_meetings = db.session.query(
        RecordArchive.source_record_id
    ).filter(
        RecordArchive.source_module == 'MEETING'
    )

    archived_proposals = db.session.query(
        RecordArchive.source_record_id
    ).filter(
        RecordArchive.source_module == 'PROPOSAL'
    )

    lead_base = lead_base.filter(
        ~Lead.lead_id.in_(archived_leads)
    )

    meeting_base = meeting_base.filter(
        ~Meeting.meeting_id.in_(archived_meetings)
    )

    proposal_base = proposal_base.filter(
        ~Proposal.proposal_id.in_(archived_proposals)
    )
    # ========================================
    # PERSONAL REMINDERS
    # ========================================

    reminders = (
        Reminder.query
        .filter(
            Reminder.created_by == username,
            Reminder.status == "PENDING",
            Reminder.is_dismissed == False,
            or_(
                Reminder.snooze_until == None,
                Reminder.snooze_until <= datetime.now()
            )
        )
        .order_by(
            Reminder.reminder_date.asc(),
            Reminder.reminder_time.asc()
        )
        .limit(25)
        .all()
    )

    for reminder in reminders:

        if reminder.reminder_date < today:

            status = 'OVERDUE'

        elif reminder.reminder_date == today:

            status = 'TODAY'

        else:

            status = 'UPCOMING'

        notifications.append({

            'module': 'REMINDER',

            'title': reminder.title,

            'subtitle': reminder.description,

            'date': reminder.reminder_date,

            'priority': reminder.priority,

            'status': status,

            'record_id': reminder.reminder_id

        })

    # ========================================
    # LEAD FOLLOWUPS
    # ========================================

    leads = lead_base.filter(

        Lead.next_to_call != None,

        Lead.next_to_call <= today + timedelta(days=30)

    ).all()

    for lead in leads:

        if lead.next_to_call < today:

            status = 'OVERDUE'

        elif lead.next_to_call == today:

            status = 'TODAY'

        else:

            status = 'UPCOMING'

        notifications.append({

            'module': 'LEAD',

            'title': lead.name,

            'subtitle': lead.next_action or 'Lead Follow-up',

            'date': lead.next_to_call,

            'priority': 'HIGH',

            'status': status,

            'record_id': lead.lead_id

        })

    # ========================================
    # MEETING FOLLOWUPS
    # ========================================

    meetings = meeting_base.filter(

        Meeting.date_to_call_next != None,

        Meeting.date_to_call_next <= today + timedelta(days=30)

    ).all()

    for meeting in meetings:

        if meeting.date_to_call_next < today:

            status = 'OVERDUE'

        elif meeting.date_to_call_next == today:

            status = 'TODAY'

        else:

            status = 'UPCOMING'

        notifications.append({

            'module': 'MEETING',

            'title': meeting.name,

            'subtitle': meeting.next_action or 'Meeting Follow-up',

            'date': meeting.date_to_call_next,

            'priority': 'HIGH',

            'status': status,

            'record_id': meeting.meeting_id

        })

    # ========================================
    # PROPOSAL FOLLOWUPS
    # ========================================

    proposals = proposal_base.filter(

        Proposal.next_to_call != None,

        Proposal.next_to_call <= today + timedelta(days=30)

    ).all()

    for proposal in proposals:

        if proposal.next_to_call < today:

            status = 'OVERDUE'

        elif proposal.next_to_call == today:

            status = 'TODAY'

        else:

            status = 'UPCOMING'

        notifications.append({

            'module': 'PROPOSAL',

            'title': proposal.name,

            'subtitle': proposal.next_action or 'Proposal Follow-up',

            'date': proposal.next_to_call,

            'priority': 'HIGH',

            'status': status,

            'record_id': proposal.proposal_id

        })

    pipelines = pipeline_base.filter(

        SalesPipeline.followup_date != None,

        SalesPipeline.followup_date <= today + timedelta(days=30)

    ).all()

    for pipeline in pipelines:

        if pipeline.followup_date < today:

            status = 'OVERDUE'

        elif pipeline.followup_date == today:

            status = 'TODAY'

        else:

            status = 'UPCOMING'

        notifications.append({

            'module': 'PIPELINE',

            'title': f'{pipeline.reference_no} - {pipeline.name}',

            'subtitle': pipeline.next_action or 'Pipeline Follow-up',

            'date': pipeline.followup_date,

            'priority': 'HIGH',

            'status': status,

            'record_id': pipeline.sales_id

        })

    # ========================================
    # SERVICE DUE
    # ========================================

    if role == 'COMMERCIALS':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [
            user.username
            for user in commercial_users
        ]

        clients = Client.query.filter(

            Client.record_owner.in_(
                usernames
            ),

            or_(

                Client.last_service_date.isnot(None),

                Client.activation_date.isnot(None)

            )

        ).all()

    else:

        clients = Client.query.filter(

        Client.record_owner == username,

        or_(

            Client.last_service_date.isnot(None),

            Client.activation_date.isnot(None)

        )

    ).all()

    for client in clients:

        base_date = (
            client.last_service_date
            or client.activation_date
        )

        due_date = base_date + timedelta(
            days=client.service_interval_days
        )

        if due_date <= today:

            notifications.append({

                'module': 'SERVICE',

                'title': client.client_name,

                'subtitle': 'Service Due',

                'date': due_date,

                'priority': 'HIGH',

                'status': 'TODAY',

                'record_id': client.client_id

            })

    # ========================================
    # CMC DUE
    # ========================================

    if role == 'COMMERCIALS':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [
            user.username
            for user in commercial_users
        ]

        cmc_clients = Client.query.filter(

            Client.record_owner.in_(
                usernames
            ),

            Client.cmc_applicable == 'YES',

            Client.next_cmc_renewal_date != None,

            Client.next_cmc_renewal_date <= (

                today + timedelta(days=20)

            )

        ).all()

    else:

        cmc_clients = Client.query.filter(

        Client.record_owner == username,

        Client.cmc_applicable == 'YES',

        Client.next_cmc_renewal_date != None,

        Client.next_cmc_renewal_date <= (

            today + timedelta(days=20)

        )

    ).all()

    for client in cmc_clients:

        notifications.append({

            'module': 'CMC',

            'title': client.client_name,

            'subtitle': 'CMC Renewal Due',

            'date': client.next_cmc_renewal_date,

            'priority': 'MEDIUM',

            'status': 'UPCOMING',

            'record_id': client.client_id

        })

    notifications.sort(

        key=lambda x: (

            x['date'] is None,

            x['date']

        )

    )

    return notifications


def get_role_queries(username, role):

    def active_query(model, id_column, module_name):

        return model.query.filter(
            ~id_column.in_(
                db.session.query(
                    RecordArchive.source_record_id
                ).filter_by(
                    source_module=module_name
                )
            )
        )

    if role == "SALES":

        shared_leads = [
            s.record_id
            for s in RecordSharing.query.filter_by(
                module_name="LEAD",
                cohost_username=username
            ).all()
        ]

        shared_meetings = [
            s.record_id
            for s in RecordSharing.query.filter_by(
                module_name="MEETING",
                cohost_username=username
            ).all()
        ]

        shared_proposals = [
            s.record_id
            for s in RecordSharing.query.filter_by(
                module_name="PROPOSAL",
                cohost_username=username
            ).all()
        ]

        shared_pipeline = [
            s.record_id
            for s in RecordSharing.query.filter_by(
                module_name="SALES",
                cohost_username=username
            ).all()
        ]

        return (

            active_query(
                Lead,
                Lead.lead_id,
                'LEAD'
            ).filter(
                or_(
                    Lead.record_owner == username,
                    Lead.lead_id.in_(shared_leads)
                )
            ),

            active_query(
                Meeting,
                Meeting.meeting_id,
                'MEETING'
            ).filter(
                or_(
                    Meeting.record_owner == username,
                    Meeting.meeting_id.in_(shared_meetings)
                )
            ),

            active_query(
                Proposal,
                Proposal.proposal_id,
                'PROPOSAL'
            ).filter(
                or_(
                    Proposal.record_owner == username,
                    Proposal.proposal_id.in_(shared_proposals)
                )
            ),

            SalesPipeline.query.filter(
                or_(
                    SalesPipeline.record_owner == username,
                    SalesPipeline.sales_id.in_(shared_pipeline)
                )
            ),

            Client.query.filter_by(
                record_owner=username
            ),

            Invoice.query.filter_by(
                record_owner=username
            )

        )

    elif role == "COMMERCIALS":

        usernames = [
            u for (u,) in db.session.query(
                User.username
            ).filter(
                User.role == "COMMERCIALS"
            ).all()
        ]

        shared_leads = [
            s.record_id
            for s in RecordSharing.query.filter_by(
                module_name="LEAD",
                cohost_username=username
            ).all()
        ]

        shared_meetings = [
            s.record_id
            for s in RecordSharing.query.filter_by(
                module_name="MEETING",
                cohost_username=username
            ).all()
        ]

        shared_proposals = [
            s.record_id
            for s in RecordSharing.query.filter_by(
                module_name="PROPOSAL",
                cohost_username=username
            ).all()
        ]

        shared_pipeline = [
            s.record_id
            for s in RecordSharing.query.filter_by(
                module_name="SALES",
                cohost_username=username
            ).all()
        ]

        return (

            active_query(
                Lead,
                Lead.lead_id,
                'LEAD'
            ).filter(
                or_(
                    Lead.record_owner.in_(usernames),
                    Lead.lead_id.in_(shared_leads)
                )
            ),

            active_query(
                Meeting,
                Meeting.meeting_id,
                'MEETING'
            ).filter(
                or_(
                    Meeting.record_owner.in_(usernames),
                    Meeting.meeting_id.in_(shared_meetings)
                )
            ),

            active_query(
                Proposal,
                Proposal.proposal_id,
                'PROPOSAL'
            ).filter(
                or_(
                    Proposal.record_owner.in_(usernames),
                    Proposal.proposal_id.in_(shared_proposals)
                )
            ),

            SalesPipeline.query.filter(
                or_(
                    SalesPipeline.record_owner.in_(usernames),
                    SalesPipeline.sales_id.in_(shared_pipeline)
                )
            ),

            Client.query.filter(
                Client.record_owner.in_(usernames)
            ),

            Invoice.query.filter(
                Invoice.record_owner.in_(usernames)
            )

        )

    elif role == "ADMIN":

        return (

            active_query(
                Lead,
                Lead.lead_id,
                'LEAD'
            ),

            active_query(
                Meeting,
                Meeting.meeting_id,
                'MEETING'
            ),

            active_query(
                Proposal,
                Proposal.proposal_id,
                'PROPOSAL'
            ),

            SalesPipeline.query,

            Client.query,

            Invoice.query

        )

def categorize_followups(query, column, today):

    tomorrow = today + timedelta(days=1)
    week_end = today + timedelta(days=7)

    records = query.filter(
        column != None,
        column <= week_end
    ).all()

    overdue = []
    today_list = []
    tomorrow_list = []
    week = []

    for record in records:

        followup_date = getattr(record, column.key)

        if followup_date < today:
            overdue.append(record)

        elif followup_date == today:
            today_list.append(record)

        elif followup_date == tomorrow:
            tomorrow_list.append(record)

        elif tomorrow < followup_date <= week_end:
            week.append(record)

    return (
        overdue,
        today_list,
        tomorrow_list,
        week
    )

def generate_csrf_token():

    if '_csrf_token' not in session:
        session['_csrf_token'] = secrets.token_hex(32)

    return session['_csrf_token']


def validate_csrf_token():

    session_token = session.get('_csrf_token')
    submitted_token = request.form.get('csrf_token', '')

    if not session_token or not submitted_token:
        return False

    return hmac.compare_digest(
        session_token,
        submitted_token
    )


app.jinja_env.globals['csrf_token'] = generate_csrf_token

def has_access(*allowed_roles):

    return session.get(
        'role'
    ) in allowed_roles

def can_access_record(owner):

    if session.get(
        'role'
    ) == 'ADMIN':

        return True

    if session.get(
        'role'
    ) == 'SALES':

        return owner == session[
            'username'
        ]

    if session.get(
        'role'
    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [

            user.username

            for user in commercial_users

        ]

        return owner in usernames

    return False

def can_view_record(
    record_owner
):

    if session.get(
        'role'
    ) in [
        'ADMIN',
        'COMMERCIALS'
    ]:

        return True

    return session.get(
        'username'
    ) == record_owner

def can_edit_record(record_owner):

    if session.get(
        'role'
    ) == 'ADMIN':

        return True

    return (
        record_owner ==
        session.get(
            'username'
        )
    )


def can_delete_record(record_owner):

    if session.get(
        'role'
    ) == 'ADMIN':

        return True

    return (
        record_owner ==
        session.get(
            'username'
        )
    )

def get_record_query(model):

    role = session.get(
        'role'
    )

    username = session.get(
        'username'
    )

    if role == 'ADMIN':

        return model.query

    if model == Installation:

        return model.query

    if role == 'SALES':

        if model in [

            Client,

            CustomerCareCard

        ]:

            return model.query.filter(
                False
            )

        return model.query.filter(

            model.record_owner ==
            username

        )

    if role == 'COMMERCIALS':

        if model in [

            Client,

            CustomerCareCard

        ]:

            return model.query

        return model.query

    return model.query.filter(
        False
    )

def can_view_search_result(
    module,
    record
):

    role = session.get(
        'role'
    )

    username = session.get(
        'username'
    )

    if role == 'ADMIN':

        return True

    if module == 'INSTALLATION':

        return True

    if role == 'SALES':

        if module in [

            'CLIENT',

            'SERVICE'

        ]:

            return False

        return (

            record.record_owner ==
            username

        )

    if role == 'COMMERCIALS':

        return True

    return False

def can_edit_search_result(record):

    role = session.get(
        'role'
    )

    username = session.get(
        'username'
    )

    if role == 'ADMIN':

        return True

    if isinstance(
        record,
        Installation
    ):

        return True

    if role == 'COMMERCIALS':

        return True

    return (

        record.record_owner ==
        username

    )

def can_delete_search_result(record):

    role = session.get(
        'role'
    )

    username = session.get(
        'username'
    )

    if role == 'ADMIN':

        return True

    if isinstance(
        record,
        Installation
    ):

        return True

    if role == 'COMMERCIALS':

        if isinstance(
            record,
            (
                Client,
                CustomerCareCard
            )
        ):

            return True

    return (

        record.record_owner ==
        username

    )

def search_records(
    model,
    columns,
    search
):

    query = get_record_query(
        model
    )

    conditions = []

    for column in columns:

        conditions.append(

            column.ilike(

                f'%{search}%'

            )

        )

    query = query.filter(

        or_(

            *conditions

        )

    )

    return query.all()

def parse_date(value):

    if not value:

        return None

    # Already a datetime object

    if isinstance(

        value,

        datetime

    ):

        return value.date()

    # Already a date object

    if hasattr(

        value,

        "year"

    ) and hasattr(

        value,

        "month"

    ) and hasattr(

        value,

        "day"

    ):

        return value

    value = str(

        value

    ).strip()

    formats = [

        "%Y-%m-%d",

        "%d-%m-%Y",

        "%d/%m/%Y",

        "%d-%b-%Y",

        "%d-%B-%Y",

        "%d.%m.%Y",

        "%m/%d/%Y",

        "%Y/%m/%d"

    ]

    for fmt in formats:

        try:

            return datetime.strptime(

                value,

                fmt

            ).date()

        except ValueError:

            continue

    return None

def log_activity(

    module_name,

    record_id,

    action,

    details=None

):

    log = ActivityLog(

        module_name=module_name,

        record_id=record_id,

        action=action,

        details=details,

        performed_by=session.get(
            'username'
        )

    )

    db.session.add(log)


def admin_delete_or_request(
    model,
    record_id,
    module_name
):

    record = model.query.get_or_404(
        record_id
    )

    if session.get(
        'role'
    ) == 'ADMIN':

        try:

            db.session.delete(
                record
            )

            log_activity(

                module_name,

                record_id,

                'DELETED'

            )

            db.session.commit()

            flash(
                'Record deleted successfully.',
                'success'
            )

        except Exception:

            db.session.rollback()

            flash(

                'Cannot delete this record because it is linked with other records.',

                'danger'

            )

    else:

        delete_request = DeleteRequest(

            module_name=
                module_name,

            record_id=
                record_id,

            requested_by=
                session['username']

        )

        db.session.add(
            delete_request
        )

        db.session.commit()

        flash(

            'Delete request sent to Admin.',

            'success'

        )

AIR_QUALITY = {

    "West Delhi": (94, 117),

    "East Delhi": (110, 137),

    "South Delhi": (87, 112),

    "North Delhi": (96, 137),

    "Gurgaon": (94, 124),

    "Ghaziabad": (100, 128),

    "Greater Noida": (97, 125),

    "Noida": (90, 114),

    "Others": (119, 219)

}

def get_current_quarter():

    month = datetime.now().month

    if month in [

        1,
        2,
        3

    ]:

        return 1

    elif month in [

        4,
        5,
        6

    ]:

        return 2

    elif month in [

        7,
        8,
        9

    ]:

        return 3

    return 4

def get_air_quality(location):



    pm25, pm10 = AIR_QUALITY.get(
        location,
        AIR_QUALITY["Others"]
    )



    quarter = get_current_quarter()

    multiplier = {

        1: 1.15,

        2: 1.00,

        3: 1.05,

        4: 1.10

    }

    factor = multiplier[quarter]

    pm25 = round(pm25 * factor)

    pm10 = round(pm10 * factor)

    return {

        "pm25": pm25,

        "pm10": pm10,

        "co2": 500

    }

def get_proposal_template(proposal):

    company_name = (
        proposal.company_name or ''
    ).strip()

    total_discount = Decimal(
        str(proposal.discount or 0)
    )

    has_discount = total_discount > 0

    if company_name == 'MeVaChi Solutions':

        if has_discount:
            return 'proposal_ms_discount_template.docx'

        return 'proposal_ms_template.docx'

    elif company_name == 'MeVaChi Solutions Private Limited':

        if has_discount:
            return 'proposal_mspl_discount_template.docx'

        return 'proposal_mspl_template.docx'

    raise ValueError(
        f'Unsupported proposal company name: {company_name}'
    )

def indian_format(number):

    number = int(float(number))

    s = str(number)

    if len(s) <= 3:

        return s

    last3 = s[-3:]

    rest = s[:-3]

    parts = []

    while len(rest) > 2:

        parts.insert(
            0,
            rest[-2:]
        )

        rest = rest[:-2]

    if rest:

        parts.insert(
            0,
            rest
        )

    return ",".join(
        parts + [last3]
    )



from sqlalchemy import text
import re

AREA_CACHE = None


def normalize(text):

    if not text:
        return ""

    text = text.lower()

    # Common abbreviations
    replacements = {
        " sec ": " sector ",
        " sec. ": " sector ",
        " sec-": " sector ",
        "sector-": "sector ",
        " ext ": " extension ",
        " ext. ": " extension ",
        ",": " ",
        "-": " ",
        "/": " ",
        "(": " ",
        ")": " "
    }

    text = " " + text + " "

    for old, new in replacements.items():
        text = text.replace(old, new)

    text = re.sub(r'[^a-z0-9 ]', ' ', text)
    text = re.sub(r'\s+', ' ', text).strip()

    text = text.replace(" u p ", " uttar pradesh ")
    text = text.replace(" up ", " uttar pradesh ")
    text = text.replace(" ncr ", " delhi ncr ")

    return text


def load_area_cache():

    global AREA_CACHE

    if AREA_CACHE is None:

        sql = text("""
            SELECT
                area_name,
                city,
                state,
                latitude,
                longitude
            FROM area_master
            ORDER BY CHAR_LENGTH(area_name) DESC
        """)

        AREA_CACHE = []

        for row in db.session.execute(sql):

            AREA_CACHE.append({

                "area": normalize(row.area_name),

                "city": normalize(row.city),

                "state": normalize(row.state),

                "lat": float(row.latitude),

                "lon": float(row.longitude)

            })

    return AREA_CACHE


def get_coordinates_from_address(address, state=None):

    if not address:
        return None, None

    address = normalize(address)
    state = normalize(state)

    rows = load_area_cache()

    matches = []

    # ---------- Match by area + state ----------

    for row in rows:

        if row["area"] in address:

            if not state or row["state"] == state:

                score = len(row["area"])

                matches.append({
                    "score": score,
                    "lat": row["lat"],
                    "lon": row["lon"]
                })

    if matches:

        matches.sort(
            key=lambda x: x["score"],
            reverse=True
        )

        return matches[0]["lat"], matches[0]["lon"]

    # ---------- Match only by area ----------

    matches = []

    for row in rows:

        if row["area"] in address:

            score = len(row["area"])

            matches.append({
                "score": score,
                "lat": row["lat"],
                "lon": row["lon"]
            })

    if matches:

        matches.sort(
            key=lambda x: x["score"],
            reverse=True
        )

        return matches[0]["lat"], matches[0]["lon"]

    return None, None

class User(db.Model):

    __tablename__ = 'users'

    user_id = db.Column(
        db.Integer,
        primary_key=True
    )

    username = db.Column(
        db.String(100),
        unique=True
    )

    password = db.Column(
        db.String(255)
    )

    role = db.Column(
        db.String(50)
    )
    full_name = db.Column(
        db.String(100)
    )

    email = db.Column(
        db.String(100)
    )

    is_active = db.Column(
        db.String(10)
    )

    must_change_password = db.Column(
        db.String(10),
        default='YES'
    )

def get_lead_assignment_users():

    incharge_users = User.query.filter(
        User.role.in_(['ADMIN', 'COMMERCIALS']),
        User.is_active == 'YES'
    ).order_by(
        User.full_name.asc()
    ).all()

    sales_users = User.query.filter(
        User.role == 'SALES',
        User.is_active == 'YES'
    ).order_by(
        User.full_name.asc()
    ).all()

    return incharge_users, sales_users
def get_proposal_shared_by_users():

    shared_by_users = User.query.filter(
        User.role.in_(['ADMIN', 'SALES', 'COMMERCIALS']),
        User.is_active == 'YES'
    ).order_by(
        User.full_name.asc()
    ).all()

    return shared_by_users
class Lead(db.Model):

    __tablename__ = 'leads'

    lead_id = db.Column(db.Integer, primary_key=True)
    company_name = db.Column(
        db.String(100),
        nullable=True
    )
    name = db.Column(db.String(100))

    reference = db.Column(db.String(200))

    location = db.Column(db.String(200))

    phone = db.Column(db.String(200))

    responses = db.Column(db.Text)

    next_action = db.Column(
        db.Text
    )

    date_of_1st_followup = db.Column(db.Date)

    record_owner = db.Column(
        db.String(100),
        index=True
    )

    next_to_call = db.Column(
        db.Date,
        index=True
    )

    lead_incharge = db.Column(db.String(100), nullable=True)
    sales_executive = db.Column(
        db.String(100),
        nullable=True,
        index=True
    )
    recent = db.Column(db.Text)

    status = db.Column(
       db.String(50),
       nullable=True
    )

class RecordArchive(db.Model):

    __tablename__ = 'record_archives'

    archive_id = db.Column(
        db.Integer,
        primary_key=True
    )

    source_module = db.Column(
        db.String(30),
        nullable=False
    )

    source_record_id = db.Column(
        db.Integer,
        nullable=False
    )

    archive_type = db.Column(
        db.String(30),
        nullable=False
    )

    archived_by = db.Column(
        db.String(100),
        nullable=True
    )

    discard_reason = db.Column(
        db.Text,
        nullable=True
    )

    archived_at = db.Column(
        db.DateTime,
        nullable=False,
        server_default=db.func.current_timestamp()
    )

    __table_args__ = (
        db.UniqueConstraint(
            'source_module',
            'source_record_id',
            name='uq_record_archive_source'
        ),
    )

class Meeting(db.Model):

    __tablename__ = 'meetings'

    meeting_id = db.Column(db.Integer, primary_key=True)

    meeting_fixed_by = db.Column(db.String(100))

    source = db.Column(db.String(100))

    name = db.Column(db.String(100))

    reference = db.Column(db.String(200))

    firm_name = db.Column(db.String(200))

    designation = db.Column(db.String(100))

    address = db.Column(db.Text)

    state = db.Column(db.String(100))

    contact_no = db.Column(db.String(200))

    email = db.Column(db.String(100))

    company_info_shared = db.Column(db.String(10))

    meeting_fixed = db.Column(db.String(10))

    date_of_meeting = db.Column(db.Date)

    mode_of_meeting = db.Column(db.String(50))

    meeting_status = db.Column(
        db.String(50),
        index=True
    )

    meeting_conducted_by = db.Column(db.String(100))

    floor_plan_shared = db.Column(db.String(10))

    site_visit = db.Column(db.String(10))

    post_meeting_mail = db.Column(db.String(10))

    date_of_last_followup = db.Column(db.Date)

    date_to_call_next = db.Column(
        db.Date,
        index=True
    )

    final_remarks = db.Column(db.Text)

    reschedule_date = db.Column(db.Date)

    reason_for_reschedule = db.Column(db.Text)

    remarks = db.Column(db.Text)

    next_action = db.Column(
        db.Text
    )

    lead_id = db.Column(
        db.Integer,
        db.ForeignKey('leads.lead_id'),
        nullable=True
    )

    history = db.relationship(

        'MeetingHistory',

        backref='meeting',

        cascade='all, delete-orphan'

    )

    record_owner = db.Column(
        db.String(100),
        index=True
    )



class MeetingHistory(db.Model):

    __tablename__ = 'meeting_history'

    history_id = db.Column(
        db.Integer,
        primary_key=True
    )

    meeting_id = db.Column(
        db.Integer,
        db.ForeignKey(
            'meetings.meeting_id'
        )
    )

    name = db.Column(
        db.String(100)
    )

    designation = db.Column(
        db.String(100)
    )

    contact_no = db.Column(
        db.String(200)
    )

    email = db.Column(
        db.String(100)
    )

    meeting_fixed_by = db.Column(
        db.String(100)
    )

    company_info_shared = db.Column(
        db.String(10)
    )

    meeting_fixed = db.Column(
        db.String(10)
    )

    date_of_meeting = db.Column(
        db.Date
    )

    mode_of_meeting = db.Column(
        db.String(50)
    )

    meeting_status = db.Column(
        db.String(50)
    )

    meeting_conducted_by = db.Column(
        db.String(100)
    )

    floor_plan_shared = db.Column(
        db.String(10)
    )

    site_visit = db.Column(
        db.String(10)
    )

    post_meeting_mail = db.Column(
        db.String(10)
    )

    date_of_last_followup = db.Column(
        db.Date
    )

    date_to_call_next = db.Column(
        db.Date
    )

    reschedule_date = db.Column(
        db.Date
    )

    reason_for_reschedule = db.Column(
        db.Text
    )
    next_action = db.Column(
        db.Text
    )

    remarks = db.Column(
        db.Text
    )

    final_remarks = db.Column(
        db.Text
    )

    record_owner = db.Column(
        db.String(100)
    )

class Visit(db.Model):

    __tablename__ = 'visits'

    visit_id = db.Column(
        db.Integer,
        primary_key=True
    )

    meeting_id = db.Column(
        db.Integer,
        db.ForeignKey('meetings.meeting_id'),
        nullable=True
    )

    state = db.Column(
        db.String(100)
    )

    region = db.Column(
        db.String(100)
    )

    abc = db.Column(
        db.String(100)
    )

    company_name = db.Column(
        db.String(200)
    )

    person_name = db.Column(
        db.String(100)
    )

    designation = db.Column(
        db.String(100)
    )

    contact_no = db.Column(
        db.String(200)
    )

    address = db.Column(
        db.Text
    )

    brief = db.Column(
        db.Text
    )

    visit_date = db.Column(
        db.Date
    )

    leads_generated = db.Column(
        db.Integer
    )

    m2 = db.Column(
        db.Text
    )

    m3 = db.Column(
        db.Text
    )

    record_owner = db.Column(
        db.String(100)
    )

    last_updated = db.Column(

        db.DateTime,

        default=datetime.utcnow,

        onupdate=datetime.utcnow

    )

class VisitHistory(db.Model):

    __tablename__ = 'visit_history'

    history_id = db.Column(

        db.Integer,

        primary_key=True

    )

    visit_id = db.Column(

        db.Integer,

        db.ForeignKey(

            'visits.visit_id'

        ),
        nullable=True
    )

    meeting_id = db.Column(

        db.Integer,

        db.ForeignKey(

            'meetings.meeting_id'

        ),
        nullable=True
    )

    state = db.Column(

        db.String(100)

    )

    region = db.Column(

        db.String(100)

    )

    abc = db.Column(

        db.String(100)

    )

    company_name = db.Column(

        db.String(200)

    )

    person_name = db.Column(

        db.String(100)

    )

    designation = db.Column(

        db.String(100)

    )

    contact_no = db.Column(

        db.String(200)

    )

    address = db.Column(

        db.Text

    )

    brief = db.Column(

        db.Text

    )

    visit_date = db.Column(

        db.Date

    )

    leads_generated = db.Column(

        db.Integer

    )

    m2 = db.Column(

        db.Text

    )

    m3 = db.Column(

        db.Text

    )

    record_owner = db.Column(

        db.String(100)

    )

    last_updated = db.Column(

        db.DateTime,

        default=datetime.utcnow

    )

class Drawing(db.Model):

    __tablename__ = 'drawings'

    drawing_id = db.Column(
        db.Integer,
        primary_key=True
    )

    visit_id = db.Column(
        db.Integer,
        db.ForeignKey('visits.visit_id'),
        nullable=True
    )

    name = db.Column(
        db.String(100)
    )

    address = db.Column(
        db.Text
    )

    iterations = db.Column(
        db.Integer
    )

    moca = db.Column(
        db.String(100)
    )

    files = db.relationship(

        'DrawingFile',

        backref='drawing',

        cascade='all, delete-orphan'

    )

    record_owner = db.Column(
        db.String(100)
    )

class DrawingFile(db.Model):

    __tablename__ = 'drawing_files'

    file_id = db.Column(

        db.Integer,

        primary_key=True

    )

    drawing_id = db.Column(

        db.Integer,

        db.ForeignKey(

            'drawings.drawing_id'

        )

    )

    file_name = db.Column(

        db.String(255)

    )

    file_path = db.Column(

        db.String(500)

    )

    file_type = db.Column(

        db.String(500)

    )

class Proposal(db.Model):

    __tablename__ = 'proposals'

    proposal_id = db.Column(db.Integer, primary_key=True)
    company_name = db.Column(
        db.String(100),
        nullable=True
    )
    reference_no = db.Column(db.String(50))

    name = db.Column(db.String(100))

    phone_no_client = db.Column(db.String(200))

    source = db.Column(db.String(100))

    type = db.Column(db.String(100))

    reference_source_details = db.Column(db.Text)

    phone_no_source = db.Column(db.String(200))

    contact_person = db.Column(db.String(100))

    phone_no_contact_person = db.Column(db.String(200))

    email = db.Column(db.String(100))

    site_address = db.Column(db.Text)

    state = db.Column(db.String(100))

    total_area_sqft = db.Column(db.Numeric(10,2))

    type_of_units = db.Column(db.String(100))

    no_of_mvd_units = db.Column(db.Integer)

    no_of_mvd_max_units = db.Column(db.Integer)

    total_no_of_units = db.Column(db.Integer)

    product = db.Column(db.String(200))

    cost_total_per_unit = db.Column(
        db.String(100)
    )

    no_of_monitors = db.Column(db.Integer)

    cmc = db.Column(db.String(10))

    per_unit_cost = db.Column(db.Numeric(10,2))

    per_unit_cost_max_unit = db.Column(db.Numeric(10,2))

    discount_per_unit = db.Column(
        db.Numeric(10,2)
    )

    discount_per_max_unit = db.Column(
        db.Numeric(10,2)
    )

    cmc_cost = db.Column(db.Numeric(10,2))

    monitor_cost = db.Column(db.Numeric(10,2))

    installation_cost = db.Column(db.Numeric(10,2))

    total_amount = db.Column(db.Numeric(12,2))

    cmc_starting_period = db.Column(db.String(100))

    discount = db.Column(db.Numeric(10,2))

    gst_percentage = db.Column(
        db.Numeric(5,2),
        nullable=False,
        default=18.00
    )

    final_amount = db.Column(db.Numeric(12,2))

    date_of_proposal_sent = db.Column(db.Date)

    proposal_prepared_by = db.Column(db.String(100))

    proposal_shared_by = db.Column(db.String(100))
    proposal_incharge = db.Column(
        db.String(100),
        nullable=True,
        index=True
    )

    sales_executive = db.Column(
        db.String(100),
        nullable=True,
        index=True
    )
    status = db.Column(
        db.String(50),
        index=True
    )

    date_of_last_followup = db.Column(db.Date)

    next_to_call = db.Column(
        db.Date,
        index=True
    )

    remarks = db.Column(db.Text)

    next_action = db.Column(
        db.Text
    )

    area_covered = db.Column(db.String(400))

    area_not_covered = db.Column(db.String(400))

    meeting_id = db.Column(
        db.Integer,
        db.ForeignKey('meetings.meeting_id'),
        nullable=True
    )

    drawing_id = db.Column(
        db.Integer,
        db.ForeignKey('drawings.drawing_id'),
        nullable=True
    )

    files = db.relationship(

        'ProposalFile',

        backref='proposal',

        cascade='all, delete-orphan'

    )

    record_owner = db.Column(
        db.String(100),
        index=True
    )



class ProposalFile(db.Model):

    __tablename__ = 'proposal_files'

    file_id = db.Column(

        db.Integer,

        primary_key=True

    )

    proposal_id = db.Column(

        db.Integer,

        db.ForeignKey(

            'proposals.proposal_id'

        )

    )

    file_name = db.Column(

        db.String(500)

    )

    file_path = db.Column(

        db.String(500)

    )

    file_type = db.Column(

        db.String(500)

    )

class SalesPipeline(db.Model):

    __tablename__ = 'sales_pipeline'

    sales_id = db.Column(
        db.Integer,
        primary_key=True
    )

    proposal_id = db.Column(
        db.Integer,
        db.ForeignKey(
            'proposals.proposal_id'
        ),
        nullable=True
    )

    name = db.Column(
        db.String(100)
    )

    reference_no = db.Column(
        db.String(50)
    )

    project_stage = db.Column(
        db.String(100)
    )

    moc = db.Column(
        db.String(100)
    )

    source = db.Column(
        db.String(100)
    )

    next_action = db.Column(
        db.Text
    )

    address = db.Column(
        db.Text
    )

    contact_no = db.Column(
        db.String(200)
    )

    project_type = db.Column(
        db.String(100)
    )

    category = db.Column(
        db.String(100)
    )

    email_id = db.Column(
        db.String(100)
    )

    site_incharge = db.Column(
        db.String(100)
    )

    site_incharge_contact = db.Column(
        db.String(20)
    )

    first_contact = db.Column(
        db.Date
    )

    last_contact = db.Column(
        db.Date
    )

    followup_date = db.Column(
        db.Date
    )

    no_of_site_visits = db.Column(
        db.Integer
    )

    area_covered = db.Column(
        db.Numeric(12,2)
    )

    total_units = db.Column(
        db.Integer
    )

    price_of_units = db.Column(
        db.Numeric(12,2)
    )

    first_year_cmc = db.Column(
        db.Numeric(12,2)
    )

    installation = db.Column(
        db.Numeric(12,2)
    )

    total_sensor = db.Column(
        db.Integer
    )

    sensor_cost = db.Column(
        db.Numeric(12,2)
    )

    discount = db.Column(
        db.Numeric(12,2)
    )

    revenue = db.Column(
        db.Numeric(12,2)
    )

    amount_received = db.Column(
        db.Numeric(12,2)
    )

    amount_due = db.Column(
        db.Numeric(12,2)
    )

    total_revenue = db.Column(
        db.Numeric(12,2)
    )

    gst_no = db.Column(
        db.String(50)
    )

    cmc_onwards = db.Column(
        db.Numeric(12,2)
    )

    total_cmc = db.Column(
        db.Numeric(12,2)
    )

    sales_person = db.Column(
        db.String(100)
    )

    record_owner = db.Column(
        db.String(100)
    )

class PaymentHistory(db.Model):

    __tablename__ = 'payment_history'

    payment_id = db.Column(
        db.Integer,
        primary_key=True
    )

    sales_id = db.Column(
        db.Integer,
        db.ForeignKey(
            'sales_pipeline.sales_id'
        ),
        nullable=False
    )

    payment_date = db.Column(
        db.Date,
        nullable=False
    )

    payment_amount = db.Column(
        db.Numeric(12,2),
        nullable=False
    )

    payment_mode = db.Column(
        db.String(50),
        nullable=False
    )

    transaction_reference = db.Column(
        db.String(100)
    )

    remarks = db.Column(
        db.Text
    )

    created_by = db.Column(
        db.String(100)
    )

    sale = db.relationship(

        'SalesPipeline',

        backref=db.backref(

            'payments',

            lazy=True,

            cascade='all, delete-orphan'

        )

    )

class ProposalPaymentHistory(db.Model):

    __tablename__ = 'proposal_payment_history'

    payment_id = db.Column(
        db.Integer,
        primary_key=True
    )

    proposal_id = db.Column(
        db.Integer,
        db.ForeignKey('proposals.proposal_id'),
        nullable=False
    )

    payment_date = db.Column(
        db.Date,
        nullable=False
    )

    payment_amount = db.Column(
        db.Numeric(12, 2),
        nullable=False
    )

    payment_mode = db.Column(
        db.String(50),
        nullable=False
    )

    transaction_reference = db.Column(
        db.String(100)
    )

    remarks = db.Column(
        db.Text
    )

    created_by = db.Column(
        db.String(100)
    )

    collected_by = db.Column(
        db.String(100)
    )

    proposal = db.relationship(
        'Proposal',
        backref=db.backref(
            'payment_records',
            lazy=True,
            cascade='all, delete-orphan'
        )
    )

class Invoice(db.Model):

    __tablename__ = 'invoices'

    invoice_id = db.Column(
        db.Integer,
        primary_key=True
    )

    sales_id = db.Column(
        db.Integer,
        db.ForeignKey('sales_pipeline.sales_id'),
        nullable=True
    )

    name = db.Column(
        db.String(100)
    )

    doi = db.Column(
        db.Date
    )

    invoice_no = db.Column(
        db.String(100)
    )

    gst_no = db.Column(
        db.String(50)
    )

    product_sold = db.Column(
        db.String(200)
    )

    total_units = db.Column(
        db.Integer
    )

    price_of_units = db.Column(
        db.Numeric(12,2)
    )

    first_year_cmc = db.Column(
        db.Numeric(12,2)
    )

    installation = db.Column(
        db.Numeric(12,2)
    )

    total_sensor = db.Column(
        db.Integer
    )

    sensor_cost = db.Column(
        db.Numeric(12,2)
    )

    revenue = db.Column(
        db.Numeric(12,2)
    )

    total_revenue = db.Column(
        db.Numeric(12,2)
    )



    record_owner = db.Column(
        db.String(100)
    )

    files = db.relationship(

    'InvoiceFile',

    backref='invoice',

    cascade='all, delete-orphan'

)

class InvoiceFile(db.Model):

    __tablename__ = 'invoice_files'

    file_id = db.Column(
        db.Integer,
        primary_key=True
    )

    invoice_id = db.Column(
        db.Integer,
        db.ForeignKey(
            'invoices.invoice_id'
        )
    )

    file_name = db.Column(
        db.String(500)
    )

    file_path = db.Column(
        db.String(500)
    )

    file_type = db.Column(
        db.String(500)
    )

class MolecularFilterProject(db.Model):

    __tablename__ = 'molecular_filter_projects'

    project_id = db.Column(db.Integer, primary_key=True)

    project_type = db.Column(db.String(100), nullable=False)
    project_type_other = db.Column(db.String(200), nullable=True)

    client_name = db.Column(db.String(200), nullable=True)
    client_address = db.Column(db.Text, nullable=True)
    concerned_person = db.Column(db.String(200), nullable=True)
    department = db.Column(db.String(200), nullable=True)

    total_units = db.Column(db.Integer, nullable=False, default=0)

    gst_percent = db.Column(db.Numeric(6, 2), nullable=False, default=0)
    total_amount = db.Column(db.Numeric(14, 2), nullable=False, default=0)
    gst_amount = db.Column(db.Numeric(14, 2), nullable=False, default=0)
    final_amount = db.Column(db.Numeric(14, 2), nullable=False, default=0)

    record_owner = db.Column(db.String(100), nullable=False, index=True)

    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow
    )

    units = db.relationship(
        'MolecularFilterUnit',
        backref='project',
        cascade='all, delete-orphan'
    )

    products = db.relationship(
        'MolecularFilterProduct',
        backref='project',
        cascade='all, delete-orphan'
    )

    filter_types = db.relationship(
        'MolecularFilterType',
        backref='project',
        cascade='all, delete-orphan'
    )

    costing = db.relationship(
        'MolecularFilterCosting',
        backref='project',
        cascade='all, delete-orphan'
    )

    revenue_items = db.relationship(
        'MolecularFilterRevenue',
        backref='project',
        cascade='all, delete-orphan'
    )

    documents = db.relationship(
        'MolecularFilterProjectFile',
        backref='project',
        cascade='all, delete-orphan'
    )

class MolecularFilterProjectFile(db.Model):
    __tablename__ = 'molecular_filter_project_files'

    file_id = db.Column(db.Integer, primary_key=True)

    project_id = db.Column(
        db.Integer,
        db.ForeignKey('molecular_filter_projects.project_id'),
        nullable=False
    )

    file_name = db.Column(db.String(500))
    file_path = db.Column(db.String(500))
    file_type = db.Column(db.String(500))

class MolecularFilterUnit(db.Model):

    __tablename__ = 'molecular_filter_units'

    id = db.Column(db.Integer, primary_key=True)

    project_id = db.Column(
        db.Integer,
        db.ForeignKey('molecular_filter_projects.project_id'),
        nullable=False
    )

    unit_type = db.Column(db.String(100), nullable=False)
    custom_unit_type = db.Column(db.String(200), nullable=True)
    quantity = db.Column(db.Integer, nullable=False, default=0)


class MolecularFilterProduct(db.Model):

    __tablename__ = 'molecular_filter_products'

    id = db.Column(db.Integer, primary_key=True)

    project_id = db.Column(
        db.Integer,
        db.ForeignKey('molecular_filter_projects.project_id'),
        nullable=False
    )

    product_name = db.Column(db.String(100), nullable=False)


class MolecularFilterType(db.Model):

    __tablename__ = 'molecular_filter_types'

    id = db.Column(db.Integer, primary_key=True)

    project_id = db.Column(
        db.Integer,
        db.ForeignKey('molecular_filter_projects.project_id'),
        nullable=False
    )

    filter_type = db.Column(db.String(100), nullable=False)
    custom_filter_type = db.Column(db.String(200), nullable=True)


class MolecularFilterCosting(db.Model):

    __tablename__ = 'molecular_filter_costing'

    id = db.Column(db.Integer, primary_key=True)

    project_id = db.Column(
        db.Integer,
        db.ForeignKey('molecular_filter_projects.project_id'),
        nullable=False
    )

    filter_type = db.Column(db.String(100), nullable=True)
    filter_size = db.Column(db.String(100), nullable=True)

    cost_per_filter = db.Column(db.Numeric(12, 2), nullable=True)
    cost_of_testing = db.Column(db.Numeric(12, 2), nullable=True)


class MolecularFilterRevenue(db.Model):

    __tablename__ = 'molecular_filter_revenue'

    id = db.Column(db.Integer, primary_key=True)

    project_id = db.Column(
        db.Integer,
        db.ForeignKey('molecular_filter_projects.project_id'),
        nullable=False
    )

    item_name = db.Column(db.String(200), nullable=False)
    quantity = db.Column(db.Integer, nullable=False, default=0)

    price_per_item = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    amount = db.Column(db.Numeric(14, 2), nullable=False, default=0)

class Installation(db.Model):

    __tablename__ = 'installation'

    installation_id = db.Column(
        db.Integer,
        primary_key=True
    )

    sales_id = db.Column(
        db.Integer,
        db.ForeignKey(
            'sales_pipeline.sales_id'
        ),
        nullable=True
    )
    client_name = db.Column(
        db.String(200)
    )

    address = db.Column(
        db.Text
    )

    installation_for = db.Column(
        db.String(200)
    )

    installation_type = db.Column(
        db.String(100)
    )

    piping_type = db.Column(
        db.String(100)
    )

    machine_position = db.Column(
        db.String(100)
    )

    installation_status = db.Column(
        db.String(50),
        default='PENDING'
    )

    installation_notes = db.Column(
        db.Text
    )

    created_by = db.Column(
        db.String(100)
    )

    created_on = db.Column(
        db.DateTime,
        default=datetime.now
    )

    record_owner = db.Column(
        db.String(100)
    )

    files = db.relationship(
        'InstallationFile',
        backref='installation',
        cascade='all, delete-orphan'
    )

    cuttings = db.relationship(

        'InstallationCutting',

        backref='installation',

        cascade='all, delete-orphan'

    )

    sales = db.relationship(

        'SalesPipeline',

        backref='installations'

    )

class InstallationFile(db.Model):

    __tablename__ = 'installation_files'

    file_id = db.Column(
        db.Integer,
        primary_key=True
    )

    installation_id = db.Column(
        db.Integer,
        db.ForeignKey(
            'installation.installation_id'
        )
    )

    file_name = db.Column(
        db.String(255)
    )

    file_path = db.Column(
        db.String(500)
    )

    file_type = db.Column(
        db.String(500)
    )

class InstallationCutting(db.Model):

    __tablename__ = 'installation_cuttings'

    cutting_id = db.Column(
        db.Integer,
        primary_key=True
    )

    installation_id = db.Column(
        db.Integer,
        db.ForeignKey(
            'installation.installation_id'
        )
    )

    cutting_type = db.Column(
        db.String(50)
    )

    size = db.Column(
        db.String(150)
    )

    quantity = db.Column(
        db.Integer,
        default=1
    )

class Client(db.Model):

    __tablename__ = 'client'

    client_id = db.Column(db.Integer, primary_key=True)
    company_name = db.Column(
        db.String(100),
        nullable=True
    )
    client_name = db.Column(db.String(100))

    monitor_present = db.Column(db.String(20))

    property_type = db.Column(db.String(200))

    address = db.Column(db.Text)

    location_link = db.Column(db.Text)

    nearest_metrostation = db.Column(db.String(100))

    mail_id = db.Column(db.String(100))

    state = db.Column(db.String(100))

    mobile_no = db.Column(db.String(200))

    product = db.Column(db.String(200))

    installation_date = db.Column(db.Date)

    activation_date = db.Column(db.Date)

    filter_colour = db.Column(db.String(50))

    no_of_units_installed = db.Column(db.Integer)

    solution_working = db.Column(db.String(20))

    cmc_applicable = db.Column(
        db.String(10),
        index=True
    )

    cmc_due_days = db.Column(db.Integer)

    cmc_due = db.Column(db.String(10))

    next_cmc_renewal_date = db.Column(
        db.Date,
        index=True
    )

    cmc_amount = db.Column(db.Numeric(10,2))

    last_service_days = db.Column(db.Integer)

    last_service_date = db.Column(db.Date)

    service_interval_days = db.Column(db.Integer)

    service_due = db.Column(db.String(10))

    filter_clean = db.Column(
        db.Date
    )

    service_for = db.Column(db.String(200))

    no_of_filters_replaced = db.Column(db.Integer)

    pre_service_msg = db.Column(db.String(10))

    post_service_msg = db.Column(db.String(10))

    remark = db.Column(db.Text)

    proposal_id = db.Column(
        db.Integer,
        db.ForeignKey('proposals.proposal_id'),
        nullable=True
    )

    invoice_id = db.Column(
        db.Integer,
        db.ForeignKey('invoices.invoice_id'),
        nullable=True
    )

    record_owner = db.Column(
        db.String(100),
        index=True
    )

    latitude = db.Column(db.Float)
    longitude = db.Column(db.Float)

class CustomerCareCard(db.Model):

    __tablename__ = 'customer_care_card'

    card_id = db.Column(db.Integer, primary_key=True)

    client_id = db.Column(
        db.Integer,
        db.ForeignKey('client.client_id'),
        nullable=False
    )
    client = db.relationship(
        'Client',
        backref='services'
    )

    service_date = db.Column(db.Date)

    service_of = db.Column(db.String(100))

    no_of_filters = db.Column(db.Integer)

    no_of_filters_cleaned = db.Column(
        db.Integer
    )

    controller_changed = db.Column(db.String(10))

    fan_changed = db.Column(db.String(10))

    serviced_by = db.Column(db.String(100))

    pre_service_msgd = db.Column(db.String(10))

    post_service_report_sent = db.Column(db.String(10))

    miscellaneous_messages = db.Column(db.Text)

    tips_and_tricks = db.Column(db.Text)

    referrals_program = db.Column(db.String(100))

    news_sent = db.Column(db.String(10))

    communication_date = db.Column(db.Date)

    remark = db.Column(db.Text)

    record_owner = db.Column(
        db.String(100)
    )


class Complaint(db.Model):

    __tablename__ = 'complaints'

    complaint_id = db.Column(
        db.Integer,
        primary_key=True
    )

    client_id = db.Column(
        db.Integer,
        db.ForeignKey('client.client_id'),
        nullable=False,
        index=True
    )

    complaint_date = db.Column(
        db.Date,
        nullable=False,
        index=True
    )

    issue = db.Column(
        db.Text,
        nullable=False
    )

    resolved = db.Column(
        db.String(3),
        nullable=False,
        default='NO'
    )

    record_owner = db.Column(
        db.String(100)
    )

    client = db.relationship(
        'Client',
        backref='complaints'
    )

class CMCRecord(db.Model):

    __tablename__ = 'cmc_records'

    cmc_record_id = db.Column(
        db.Integer,
        primary_key=True
    )

    client_id = db.Column(
        db.Integer,
        db.ForeignKey('client.client_id'),
        nullable=False,
        index=True
    )

    cmc_date = db.Column(
        db.Date,
        nullable=False,
        index=True
    )

    cmc_amount = db.Column(
        db.Numeric(12, 2),
        nullable=False
    )

    remark = db.Column(
        db.Text
    )

    record_owner = db.Column(
        db.String(100)
    )

    client = db.relationship(
        'Client',
        backref='cmc_records'
    )

class CompletedTask(db.Model):

    __tablename__ = 'completed_tasks'

    completed_task_id = db.Column(
        db.Integer,
        primary_key=True
    )

    module_type = db.Column(
        db.String(20),
        nullable=False
    )

    record_id = db.Column(
        db.Integer,
        nullable=False
    )

    task_name = db.Column(
        db.String(255)
    )

    completed_by = db.Column(
        db.String(100)
    )

    completed_on = db.Column(
        db.DateTime,
        default=datetime.now
    )

class ActivityLog(db.Model):

    __tablename__ = 'activity_logs'

    log_id = db.Column(
        db.Integer,
        primary_key=True
    )

    module_name = db.Column(
        db.String(50)
    )

    record_id = db.Column(
        db.Integer
    )

    action = db.Column(
        db.String(50)
    )

    performed_by = db.Column(
        db.String(100)
    )

    performed_on = db.Column(
        db.DateTime,
        default=datetime.now
    )

    details = db.Column(
        db.String(500)
    )

class DeleteRequest(db.Model):

    __tablename__ = 'delete_requests'

    request_id = db.Column(
        db.Integer,
        primary_key=True
    )

    module_name = db.Column(
        db.String(50)
    )

    record_id = db.Column(
        db.Integer
    )

    requested_by = db.Column(
        db.String(100)
    )

    requested_on = db.Column(
        db.DateTime,
        default=datetime.now
    )

    status = db.Column(
        db.String(20),
        default='PENDING'
    )

    reason = db.Column(
        db.String(500)
    )

class Reminder(db.Model):

    __tablename__ = 'reminders'

    reminder_id = db.Column(

        db.Integer,

        primary_key=True

    )

    title = db.Column(

        db.String(200),

        nullable=False

    )

    description = db.Column(

        db.Text

    )

    reminder_date = db.Column(
        db.Date,
        nullable=False,
        index=True
    )

    reminder_time = db.Column(

        db.Time

    )

    priority = db.Column(

        db.String(20),

        default='MEDIUM'

    )

    repeat_type = db.Column(

        db.String(20),

        default='NONE'

    )

    status = db.Column(
        db.String(20),
        default='PENDING',
        index=True
    )

    snooze_until = db.Column(

        db.DateTime

    )

    created_by = db.Column(
        db.String(100),
        nullable=False,
        index=True
    )

    created_on = db.Column(

        db.DateTime,

        default=datetime.utcnow

    )

    is_dismissed = db.Column(
        db.Boolean,
        default=False,
        index=True
    )

class RecordSharing(db.Model):

    __tablename__ = "record_sharing"

    share_id = db.Column(
        db.Integer,
        primary_key=True
    )

    module_name = db.Column(
        db.String(30),
        nullable=False
    )

    record_id = db.Column(
        db.Integer,
        nullable=False
    )

    host_username = db.Column(
        db.String(100),
        nullable=False
    )

    cohost_username = db.Column(
        db.String(100),
        nullable=False
    )

    created_at = db.Column(
        db.DateTime,
        default=datetime.utcnow
    )

class WhatsAppConversation(db.Model):

    __tablename__ = "whatsapp_conversations"

    conversation_id = db.Column(
        db.Integer,
        primary_key=True
    )

    phone_e164 = db.Column(
        db.String(20),
        nullable=False,
        index=True
    )

    display_name = db.Column(
        db.String(200),
        nullable=True
    )

    client_id = db.Column(
        db.Integer,
        db.ForeignKey("client.client_id"),
        nullable=True,
        index=True
    )

    lead_id = db.Column(
        db.Integer,
        db.ForeignKey("leads.lead_id"),
        nullable=True,
        index=True
    )

    assigned_to = db.Column(
        db.Integer,
        db.ForeignKey("users.user_id"),
        nullable=True,
        index=True
    )

    status = db.Column(
        db.String(30),
        nullable=False,
        default="OPEN",
        index=True
    )

    handling_mode = db.Column(
        db.String(30),
        nullable=False,
        default="AI"
    )

    last_message_at = db.Column(
        db.DateTime,
        nullable=True,
        index=True
    )

    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow
    )

    updated_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow
    )

class WhatsAppMessage(db.Model):

    __tablename__ = "whatsapp_messages"

    message_id = db.Column(
        db.Integer,
        primary_key=True
    )

    conversation_id = db.Column(
        db.Integer,
        db.ForeignKey(
            "whatsapp_conversations.conversation_id"
        ),
        nullable=False,
        index=True
    )

    # WhatsApp's unique message ID for deduplication
    wa_message_id = db.Column(
        db.String(255),
        unique=True,
        nullable=True
    )

    direction = db.Column(
        db.String(20),
        nullable=False
    )

    sender_type = db.Column(
        db.String(20),
        nullable=False
    )

    sender_user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.user_id"),
        nullable=True
    )

    message_type = db.Column(
        db.String(30),
        nullable=False,
        default="TEXT"
    )

    body = db.Column(
        db.Text,
        nullable=True
    )

    media_id = db.Column(
        db.String(255),
        nullable=True
    )

    media_mime_type = db.Column(
        db.String(100),
        nullable=True
    )

    media_filename = db.Column(
        db.String(255),
        nullable=True
    )

    source = db.Column(
        db.String(30),
        nullable=False
    )

    delivery_status = db.Column(
        db.String(30),
        nullable=False,
        default="PENDING",
        index=True
    )

    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow,
        index=True
    )

    sent_at = db.Column(
        db.DateTime,
        nullable=True
    )

    delivered_at = db.Column(
        db.DateTime,
        nullable=True
    )

    read_at = db.Column(
        db.DateTime,
        nullable=True
    )

class WhatsAppConversationEvent(db.Model):

    __tablename__ = "whatsapp_conversation_events"

    event_id = db.Column(
        db.Integer,
        primary_key=True
    )

    conversation_id = db.Column(
        db.Integer,
        db.ForeignKey(
            "whatsapp_conversations.conversation_id"
        ),
        nullable=False,
        index=True
    )

    event_type = db.Column(
        db.String(50),
        nullable=False,
        index=True
    )

    performed_by = db.Column(
        db.Integer,
        db.ForeignKey("users.user_id"),
        nullable=True
    )

    old_value = db.Column(
        db.Text,
        nullable=True
    )

    new_value = db.Column(
        db.Text,
        nullable=True
    )

    details = db.Column(
        db.Text,
        nullable=True
    )

    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow,
        index=True
    )

class WhatsAppSupportTicket(db.Model):

    __tablename__ = "whatsapp_support_tickets"

    ticket_id = db.Column(
        db.Integer,
        primary_key=True
    )

    ticket_number = db.Column(
        db.String(30),
        unique=True,
        nullable=False,
        index=True
    )

    conversation_id = db.Column(
        db.Integer,
        db.ForeignKey("whatsapp_conversations.conversation_id"),
        nullable=False,
        index=True
    )

    client_id = db.Column(
        db.Integer,
        db.ForeignKey("client.client_id"),
        nullable=True
    )

    lead_id = db.Column(
        db.Integer,
        db.ForeignKey("leads.lead_id"),
        nullable=True
    )

    customer_name = db.Column(
        db.String(200),
        nullable=True
    )

    phone_e164 = db.Column(
        db.String(20),
        nullable=False
    )

    category = db.Column(
        db.String(50),
        nullable=False,
        default="OTHER"
    )

    subject = db.Column(
        db.String(255),
        nullable=False
    )

    description = db.Column(
        db.Text,
        nullable=False
    )

    priority = db.Column(
        db.String(20),
        nullable=False,
        default="MEDIUM"
    )

    assigned_to = db.Column(
        db.Integer,
        db.ForeignKey("users.user_id"),
        nullable=True,
        index=True
    )

    status = db.Column(
        db.String(30),
        nullable=False,
        default="OPEN",
        index=True
    )

    resolution_notes = db.Column(
        db.Text,
        nullable=True
    )

    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow
    )

    updated_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow
    )

    resolved_at = db.Column(
        db.DateTime,
        nullable=True
    )

class WhatsAppContactNumber(db.Model):

    __tablename__ = "whatsapp_contact_numbers"

    contact_number_id = db.Column(
        db.Integer,
        primary_key=True
    )

    phone_e164 = db.Column(
        db.String(20),
        nullable=False,
        unique=True,
        index=True
    )

    client_id = db.Column(
        db.Integer,
        db.ForeignKey("client.client_id"),
        nullable=True,
        index=True
    )

    lead_id = db.Column(
        db.Integer,
        db.ForeignKey("leads.lead_id"),
        nullable=True,
        index=True
    )

    contact_name = db.Column(
        db.String(100),
        nullable=True
    )

    verified_by = db.Column(
        db.Integer,
        db.ForeignKey("users.user_id"),
        nullable=False
    )

    verified_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow
    )

    is_active = db.Column(
        db.Boolean,
        nullable=False,
        default=True
    )

    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow
    )

class ProductMedia(db.Model):

    __tablename__ = "product_media"

    media_id = db.Column(
        db.Integer,
        primary_key=True
    )

    product_name = db.Column(
        db.String(150),
        nullable=False,
        index=True
    )

    category = db.Column(
        db.String(100),
        nullable=True,
        index=True
    )

    media_type = db.Column(
        db.String(20),
        nullable=False
    )

    original_filename = db.Column(
        db.String(255),
        nullable=False
    )

    stored_filename = db.Column(
        db.String(255),
        nullable=False,
        unique=True
    )

    description = db.Column(
        db.Text,
        nullable=True
    )

    caption = db.Column(
        db.Text,
        nullable=True
    )

    version_number = db.Column(
        db.Integer,
        nullable=False,
        default=1
    )

    previous_version_id = db.Column(
        db.Integer,
        db.ForeignKey("product_media.media_id"),
        nullable=True
    )

    is_technical = db.Column(
        db.Boolean,
        nullable=False,
        default=False
    )

    is_active = db.Column(
        db.Boolean,
        nullable=False,
        default=True,
        index=True
    )

    uploaded_by = db.Column(
        db.Integer,
        db.ForeignKey("users.user_id"),
        nullable=False
    )

    uploaded_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow
    )

    archived_at = db.Column(
        db.DateTime,
        nullable=True
    )

    archived_by = db.Column(
        db.Integer,
        db.ForeignKey("users.user_id"),
        nullable=True
    )

class WhatsAppAppointment(db.Model):

    __tablename__ = "whatsapp_appointments"

    appointment_id = db.Column(
        db.Integer,
        primary_key=True
    )

    conversation_id = db.Column(
        db.Integer,
        db.ForeignKey("whatsapp_conversations.conversation_id"),
        nullable=False,
        index=True
    )

    client_id = db.Column(
        db.Integer,
        db.ForeignKey("client.client_id"),
        nullable=True,
        index=True
    )

    appointment_type = db.Column(
        db.String(20),
        nullable=False,
        default="SERVICE"
    )

    requested_date = db.Column(
        db.Date,
        nullable=False
    )

    requested_slot = db.Column(
        db.String(20),
        nullable=False
    )

    proposed_date = db.Column(
        db.Date,
        nullable=True
    )

    proposed_slot = db.Column(
        db.String(20),
        nullable=True
    )

    status = db.Column(
        db.String(30),
        nullable=False,
        default="PENDING_EMPLOYEE",
        index=True
    )

    employee_id = db.Column(
        db.Integer,
        db.ForeignKey("users.user_id"),
        nullable=True,
        index=True
    )

    employee_note = db.Column(
        db.Text,
        nullable=True
    )

    customer_confirmed_at = db.Column(
        db.DateTime,
        nullable=True
    )

    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow
    )

    updated_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow
    )

class WhatsAppServiceReminder(db.Model):

    __tablename__ = "whatsapp_service_reminders"

    __table_args__ = (
        db.UniqueConstraint(
            "client_id",
            "service_due_date",
            name="uq_whatsapp_service_reminder_cycle"
        ),
    )

    reminder_id = db.Column(
        db.Integer,
        primary_key=True
    )

    client_id = db.Column(
        db.Integer,
        db.ForeignKey("client.client_id"),
        nullable=False,
        index=True
    )

    service_due_date = db.Column(
        db.Date,
        nullable=False
    )

    recipient_phone = db.Column(
        db.String(30),
        nullable=False
    )

    status = db.Column(
        db.String(20),
        nullable=False,
        default="PENDING"
    )

    wa_message_id = db.Column(
        db.String(255),
        nullable=True
    )

    sent_at = db.Column(
        db.DateTime,
        nullable=True
    )

    error = db.Column(
        db.Text,
        nullable=True
    )

    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow
    )

    attempt_started_at = db.Column(
        db.DateTime,
        nullable=True
    )

class WhatsAppFeedback(db.Model):

    __tablename__ = "whatsapp_feedback"

    feedback_id = db.Column(db.Integer, primary_key=True)

    conversation_id = db.Column(
        db.Integer,
        db.ForeignKey("whatsapp_conversations.conversation_id"),
        nullable=False,
        index=True
    )

    client_id = db.Column(
        db.Integer,
        db.ForeignKey("client.client_id"),
        nullable=True
    )

    employee_id = db.Column(
        db.Integer,
        db.ForeignKey("users.user_id"),
        nullable=True
    )

    status = db.Column(
        db.String(30),
        nullable=False,
        default="PENDING",
        index=True
    )

    rating = db.Column(db.Integer, nullable=True)
    comment = db.Column(db.Text, nullable=True)

    requested_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow
    )

    responded_at = db.Column(db.DateTime, nullable=True)
    comment_received_at = db.Column(db.DateTime, nullable=True)

    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow
    )

    updated_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow
    )

@app.route('/')
def root():

    return redirect(url_for('login'))

@app.route('/login',
           methods=['GET','POST'])

def login():

    if request.method == 'POST':

        username = request.form['username']

        password=request.form['password']


        user = User.query.filter_by(
            username=username,
        ).first()

        if (

            user

            and

            check_password_hash(
                user.password,
                password
            )

            and

            user.is_active == 'YES'

        ):

            session['user_id'] = user.user_id

            session['username'] = user.username

            session['role'] = user.role

            session['show_morning_brief'] = True

            if user.must_change_password == 'YES':

                return redirect(
                    url_for(
                        'change_password'
                    )
                )

            return redirect(
                url_for('dashboard')
            )

        return "Invalid Username or Password"

    return render_template(
        'login.html'
    )

@app.route('/dashboard')
def dashboard():

    if 'user_id' not in session:

        return redirect(
            url_for('login')
        )

    start = time.perf_counter()

    today = date.today()

    now = datetime.now()
    current_year = now.year
    current_month = now.month

    greeting = get_greeting()

    show_morning_brief = session.get(

        'show_morning_brief',

        False

    )

    my_notifications = get_dashboard_notifications(

        session['username'],

        session['role']

    )


    notifications = my_notifications

    notification_count = len(

        my_notifications

    )



    team_notifications = []

    commercial_notifications = []



    overdue_notifications = [

        item

        for item in notifications

        if item['status'] == 'OVERDUE'

    ]

    today_notifications = [

        item

        for item in notifications

        if item['status'] == 'TODAY'

    ]

    upcoming_notifications = [

        item

        for item in notifications

        if item['status'] == 'UPCOMING'

    ]

    lead_query, meeting_query, proposal_query, pipeline_query, client_query, invoice_query = get_role_queries(
        session['username'],
        session['role']
    )

    lead_base = lead_query
    meeting_base = meeting_query
    proposal_base = proposal_query
    pipeline_base = pipeline_query

    commercial_count = (

        lead_base.count()

        +

        meeting_base.count()

        +

        proposal_base.count()

        +

        pipeline_base.count()

    )

    (
        overdue_leads,
        today_leads,
        tomorrow_leads,
        week_leads
    ) = categorize_followups(
        lead_base,
        Lead.next_to_call,
        today
    )

    (
        overdue_meetings,
        today_meetings,
        tomorrow_meetings,
        week_meetings
    ) = categorize_followups(
        meeting_base,
        Meeting.date_to_call_next,
        today
    )

    (
        overdue_proposals,
        today_proposals,
        tomorrow_proposals,
        week_proposals
    ) = categorize_followups(
        proposal_base,
        Proposal.next_to_call,
        today
    )

    (
        overdue_pipeline,
        today_pipeline,
        tomorrow_pipeline,
        week_pipeline
    ) = categorize_followups(
        pipeline_query,
        SalesPipeline.followup_date,
        today
    )

    clients = Client.query.filter(
        or_(
            Client.last_service_date.isnot(None),
            Client.activation_date.isnot(None)
        )
    ).all()

    service_due_clients = []

    for client in clients:

        base_date = (
            client.last_service_date
            if client.last_service_date
            else client.activation_date
        )



        due_date = base_date + timedelta(
            days=client.service_interval_days
        )

        if due_date <= today:

            client.days_since_service = (
                today - base_date
            ).days

            service_due_clients.append(client)

    service_due_clients.sort(
        key=lambda c: (
            c.last_service_date
            or c.activation_date
        )
    )

    cmc_due_clients = Client.query.filter(
        Client.cmc_applicable == 'YES',
        Client.next_cmc_renewal_date != None,
        Client.next_cmc_renewal_date <= today + timedelta(days=20)
    ).order_by(
        Client.next_cmc_renewal_date.asc()
    ).all()

    overdue_count = (
        len(overdue_leads)
        + len(overdue_meetings)
        + len(overdue_proposals)
        + len(overdue_pipeline)
    )

    today_count = (
        len(today_leads)
        + len(today_meetings)
        + len(today_proposals)
        + len(today_pipeline)
    )

    tomorrow_count = (
        len(tomorrow_leads)
        + len(tomorrow_meetings)
        + len(tomorrow_proposals)
        + len(tomorrow_pipeline)
    )

    week_count = (
        len(week_leads)
        + len(week_meetings)
        + len(week_proposals)
        + len(week_pipeline)
    )

    # ADMIN follow-up summary ? based strictly on record_owner.
    # Service and CMC are intentionally excluded.

    sales_followup_summary = []

    commercials_followup_summary = {
        'overdue': 0,
        'today': 0,
        'tomorrow': 0,
        'week': 0,
        'total': 0
    }

    if session.get('role') == 'ADMIN':

        def owner_followup_counts(owner_usernames):

            counts = {
                'overdue': 0,
                'today': 0,
                'tomorrow': 0,
                'week': 0,
                'total': 0
            }

            if not owner_usernames:
                return counts

            model_fields = (
                (
                    Lead,
                    Lead.lead_id,
                    Lead.next_to_call,
                    'LEAD'
                ),
                (
                    Meeting,
                    Meeting.meeting_id,
                    Meeting.date_to_call_next,
                    'MEETING'
                ),
                (
                    Proposal,
                    Proposal.proposal_id,
                    Proposal.next_to_call,
                    'PROPOSAL'
                ),
                (
                    SalesPipeline,
                    SalesPipeline.sales_id,
                    SalesPipeline.followup_date,
                    None
                )
            )

            for model, id_column, date_column, module_name in model_fields:

                owner_query = model.query.filter(
                    model.record_owner.in_(owner_usernames),
                    date_column.isnot(None),
                    date_column <= today + timedelta(days=7)
                )

                if module_name:

                    owner_query = owner_query.filter(
                        ~id_column.in_(
                            db.session.query(
                                RecordArchive.source_record_id
                            ).filter_by(
                                source_module=module_name
                            )
                        )
                    )

                counts['overdue'] += owner_query.filter(
                    date_column < today
                ).count()

                counts['today'] += owner_query.filter(
                    date_column == today
                ).count()

                counts['tomorrow'] += owner_query.filter(
                    date_column == today + timedelta(days=1)
                ).count()

                counts['week'] += owner_query.filter(
                    date_column > today + timedelta(days=1)
                ).count()

            counts['total'] = (
                counts['overdue']
                + counts['today']
                + counts['tomorrow']
                + counts['week']
            )

            return counts

        sales_users = User.query.filter_by(
            role='SALES'
        ).order_by(
            User.full_name.asc(),
            User.username.asc()
        ).all()

        for sales_user in sales_users:

            counts = owner_followup_counts([
                sales_user.username
            ])

            sales_followup_summary.append({
                'name': sales_user.full_name or sales_user.username,
                'username': sales_user.username,
                **counts
            })

        commercial_usernames = [
            user.username
            for user in User.query.filter_by(
                role='COMMERCIALS'
            ).all()
        ]

        commercials_followup_summary = owner_followup_counts(
            commercial_usernames
        )

    services_due = len(service_due_clients)

    cmc_due = len(cmc_due_clients)

    monthly_filters = db.session.query(
        func.sum(
            CustomerCareCard.no_of_filters
        )
    ).filter(
        extract(
            'month',
            CustomerCareCard.service_date
        ) == current_month,

        extract(
            'year',
            CustomerCareCard.service_date
        ) == current_year
    ).scalar()

    monthly_filters = monthly_filters or 0

    yearly_filters = db.session.query(
        func.sum(
            CustomerCareCard.no_of_filters
        )
    ).filter(
        extract(
            'year',
            CustomerCareCard.service_date
        ) == current_year
    ).scalar()

    yearly_filters = yearly_filters or 0
    pending_delete_requests = DeleteRequest.query.filter_by(
        status='PENDING'
    ).count()


    lead_count, meeting_count, proposal_count, client_count = (
        lead_query.count(),
        meeting_query.count(),
        proposal_query.count(),
        client_query.count()
    )

# ==========================================
# MEETING SOURCE PIE CHART
# ==========================================

    meeting_records = meeting_query.with_entities(
        Meeting.source
    ).all()

    meeting_counts = {}

    source_aliases = {
        'cold call': 'Cold Calling',
        'cold calling': 'Cold Calling',
        'gate crashing': 'Gate Crashing',
        'customer ref': 'Customer Reference',
        'customer reference': 'Customer Reference'
    }

    source_display_names = {
        'linkedin': 'LinkedIn',
        'instagram': 'Instagram'
    }

    for (source,) in meeting_records:

        raw_source = (source or '').strip()

        normalized_source = ' '.join(
            raw_source.lower().replace('-', ' ').split()
        )

        if normalized_source in ('', 'none', 'unknown', 'null'):
            display_source = 'Unknown'

        else:
            display_source = source_aliases.get(
                normalized_source,
                source_display_names.get(
                    normalized_source,
                    normalized_source.title()
                )
            )

        meeting_counts[display_source] = (
            meeting_counts.get(display_source, 0) + 1
        )

    meeting_labels = list(meeting_counts.keys())

    meeting_values = list(meeting_counts.values())

# ==========================================
# PROPOSAL STATUS BAR CHART
# ==========================================

    proposal_status = proposal_query.with_entities(

        Proposal.status,

        func.count(Proposal.proposal_id)

    ).group_by(

        Proposal.status

    ).all()

    proposal_labels = [
        status or "Unknown"
        for status, _ in proposal_status
    ]

    proposal_values = [
        count
        for _, count in proposal_status
    ]

    available_years = list(

        range(

            current_year-5,

            current_year+1

        )

    )
    # ==========================================
    # MONTHLY INSTALLED UNITS TREND
    # ==========================================

    installed_year = request.args.get(
        'installed_year',
        current_year,
        type=int
    )

    installed_data = []

    if session.get('role') in ['ADMIN', 'COMMERCIALS']:

        installed_data = (
            db.session.query(
                extract('month', Client.installation_date),
                func.sum(Client.no_of_units_installed)
            )
            .filter(
                Client.installation_date.isnot(None),
                extract('year', Client.installation_date) == installed_year
            )
            .group_by(
                extract('month', Client.installation_date)
            )
            .order_by(
                extract('month', Client.installation_date)
            )
            .all()
        )

    installed_dict = {
        int(month): int(total or 0)
        for month, total in installed_data
    }

    installed_months = MONTH_NAMES

    installed_values = [
        installed_dict.get(i, 0)
        for i in range(1, 13)
    ]

# ==========================================
# FILTER REPLACEMENT TREND
# ==========================================

    selected_year = request.args.get(

        'year',

        current_year,

        type=int

    )

    filter_data = []

    if session.get('role') in ['ADMIN', 'COMMERCIALS']:

        filter_data = (
            db.session.query(
                extract('month', CustomerCareCard.service_date),
                func.sum(CustomerCareCard.no_of_filters)
            )
            .filter(
                extract('year', CustomerCareCard.service_date) == selected_year
            )
            .group_by(
                extract('month', CustomerCareCard.service_date)
            )
            .order_by(
                extract('month', CustomerCareCard.service_date)
            )
            .all()
        )


    filter_dict = {

        int(month): int(value or 0)

        for month, value in filter_data

    }

    filter_months = MONTH_NAMES

    filter_values = [
        int(filter_dict.get(i, 0))
        for i in range(1, 13)
    ]

# ==========================================
# FILTER CLEANING TREND
# ==========================================

    filter_clean_data = []

    if session.get('role') in ['ADMIN', 'COMMERCIALS']:

        filter_clean_data = (

            db.session.query(

                extract(

                    'month',

                    CustomerCareCard.service_date

                ),

                func.sum(

                    CustomerCareCard.no_of_filters_cleaned

                )

            )

            .filter(

                extract(

                    'year',

                    CustomerCareCard.service_date

                ) == selected_year

            )

            .group_by(

                extract(

                    'month',

                    CustomerCareCard.service_date

                )

            )

            .order_by(

                extract(

                    'month',

                    CustomerCareCard.service_date

                )

            )

            .all()

        )

    filter_clean_dict = {

        int(month): int(value or 0)

        for month, value in filter_clean_data

    }

    filter_clean_months = MONTH_NAMES

    filter_clean_values = [

        int(

            filter_clean_dict.get(i, 0)

        )

        for i in range(1, 13)

    ]

# ==========================================
# MONTHLY REVENUE TREND
# ==========================================

    revenue_year = request.args.get(

        'revenue_year',

        current_year,

        type=int

    )

    monthly_revenue = []

    if session.get('role') == 'ADMIN':

        monthly_revenue = invoice_query.with_entities(

            extract(

                'month',

                Invoice.doi

            ),

            func.sum(

                Invoice.total_revenue

            )

        ).filter(

            extract(

                'year',

                Invoice.doi

            ) == revenue_year

        ).group_by(

            extract(

                'month',

                Invoice.doi

            )

        ).order_by(

            extract(

                'month',

                Invoice.doi

            )

        ).all()

    month_names = [

        'Jan','Feb','Mar','Apr','May','Jun',

        'Jul','Aug','Sep','Oct','Nov','Dec'

    ]

    revenue_dict = {

        int(month): float(amount or 0)

        for month, amount in monthly_revenue

    }

    months = MONTH_NAMES

    revenues = [
        revenue_dict.get(i, 0)
        for i in range(1, 13)
    ]

    response = render_template(
        'index.html',
        lead_count=lead_count,
        meeting_count=meeting_count,
        proposal_count=proposal_count,
        client_count=client_count,
        meeting_labels=meeting_labels,
        meeting_values=meeting_values,
        proposal_labels=proposal_labels,
        proposal_values=proposal_values,
        months=months,
        available_years=available_years,
        selected_year=selected_year,
        installed_year=installed_year,
        installed_months=installed_months,
        installed_values=installed_values,
        filter_months=filter_months,
        filter_values=filter_values,
        filter_clean_months=filter_clean_months,

        filter_clean_values=filter_clean_values,
        revenue_year=revenue_year,
        revenues=revenues,
        greeting=greeting,
        show_morning_brief=show_morning_brief,
        commercial_notifications=commercial_notifications,
        notifications=notifications,
        my_notifications=my_notifications,
        team_notifications=team_notifications,
        overdue_notifications=overdue_notifications,
        today_notifications=today_notifications,
        upcoming_notifications=upcoming_notifications,
        notification_count=notification_count,
        monthly_filters=monthly_filters,
        yearly_filters=yearly_filters,
        overdue_leads=overdue_leads,
        overdue_meetings=overdue_meetings,
        overdue_proposals=overdue_proposals,
        overdue_pipeline=overdue_pipeline,

        today_leads=today_leads,
        today_meetings=today_meetings,
        today_proposals=today_proposals,
        today_pipeline=today_pipeline,

        tomorrow_leads=tomorrow_leads,
        tomorrow_meetings=tomorrow_meetings,
        tomorrow_proposals=tomorrow_proposals,
        tomorrow_pipeline=tomorrow_pipeline,

        week_leads=week_leads,
        week_meetings=week_meetings,
        week_proposals=week_proposals,
        week_pipeline=week_pipeline,

        overdue_count=overdue_count,
        today_count=today_count,
        tomorrow_count=tomorrow_count,
        week_count=week_count,
        sales_followup_summary=sales_followup_summary,
        commercials_followup_summary=commercials_followup_summary,
        service_due_clients=service_due_clients,
        cmc_due_clients=cmc_due_clients,
        services_due=services_due,
        cmc_due=cmc_due,
        pending_delete_requests=pending_delete_requests
    )

    session['show_morning_brief'] = False



    return response

@app.route('/whatsapp-support-tickets')
def whatsapp_support_tickets():

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if not has_access('ADMIN', 'COMMERCIALS', 'SALES'):
        return redirect(url_for('dashboard'))

    search = request.args.get('search', '').strip()

    query = WhatsAppSupportTicket.query

    if search:
        query = query.filter(
            or_(
                WhatsAppSupportTicket.ticket_number.ilike(f'%{search}%'),
                WhatsAppSupportTicket.customer_name.ilike(f'%{search}%'),
                WhatsAppSupportTicket.phone_e164.ilike(f'%{search}%'),
                WhatsAppSupportTicket.category.ilike(f'%{search}%'),
                WhatsAppSupportTicket.subject.ilike(f'%{search}%'),
                WhatsAppSupportTicket.status.ilike(f'%{search}%')
            )
        )

    tickets = query.order_by(
        WhatsAppSupportTicket.created_at.desc()
    ).all()

    employees = {
        employee.user_id: employee.full_name
        for employee in User.query.filter_by(is_active='YES').all()
    }

    return render_template(
        'whatsapp_support_tickets.html',
        tickets=tickets,
        employees=employees,
        search=search
    )
@app.route(
    '/whatsapp-support-tickets/<int:ticket_id>',
    methods=['GET', 'POST']
)
def view_whatsapp_support_ticket(ticket_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if not has_access('ADMIN', 'COMMERCIALS', 'SALES'):
        return redirect(url_for('dashboard'))

    ticket = WhatsAppSupportTicket.query.get_or_404(ticket_id)
    ticket_events = WhatsAppConversationEvent.query.filter(
        WhatsAppConversationEvent.conversation_id == ticket.conversation_id,
        WhatsAppConversationEvent.event_type.in_([
            'TICKET_CREATED',
            'TICKET_STATUS_CHANGED',
            'TICKET_ASSIGNED',
            'TICKET_PRIORITY_CHANGED'
        ])
    ).order_by(
        WhatsAppConversationEvent.created_at.desc()
    ).all()
    employees = User.query.filter_by(
        is_active='YES'
    ).order_by(User.full_name).all()

    if request.method == 'POST':

        if not validate_csrf_token():
            flash('Security validation failed. Please try again.')
            return redirect(url_for(
                'view_whatsapp_support_ticket',
                ticket_id=ticket_id
            ))

        allowed_statuses = {
            'OPEN', 'ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED'
        }

        allowed_priorities = {
            'LOW', 'MEDIUM', 'HIGH', 'URGENT'
        }

        new_status = request.form.get('status', '').upper()
        new_priority = request.form.get('priority', '').upper()
        employee_id = request.form.get('assigned_to', type=int)
        resolution_notes = request.form.get(
            'resolution_notes', ''
        ).strip()

        if new_status not in allowed_statuses:
            flash('Invalid ticket status.')
            return redirect(url_for(
                'view_whatsapp_support_ticket',
                ticket_id=ticket_id
            ))

        if new_priority not in allowed_priorities:
            flash('Invalid ticket priority.')
            return redirect(url_for(
                'view_whatsapp_support_ticket',
                ticket_id=ticket_id
            ))

        employee = None

        if employee_id:
            employee = User.query.filter_by(
                user_id=employee_id,
                is_active='YES'
            ).first()

            if not employee:
                flash('Selected employee is invalid.')
                return redirect(url_for(
                    'view_whatsapp_support_ticket',
                    ticket_id=ticket_id
                ))
        old_status = ticket.status
        old_assigned_to = ticket.assigned_to
        old_priority = ticket.priority
        ticket.status = new_status
        ticket.priority = new_priority
        ticket.assigned_to = employee_id or None
        ticket.resolution_notes = resolution_notes or None
        if old_status != new_status:
            db.session.add(WhatsAppConversationEvent(
                conversation_id=ticket.conversation_id,
                event_type='TICKET_STATUS_CHANGED',
                performed_by=session.get('user_id'),
                old_value=old_status,
                new_value=new_status,
                details=f'Ticket status changed from {old_status} to {new_status}.'
            ))

        if old_assigned_to != ticket.assigned_to:
            db.session.add(WhatsAppConversationEvent(
                conversation_id=ticket.conversation_id,
                event_type='TICKET_ASSIGNED',
                performed_by=session.get('user_id'),
                old_value=str(old_assigned_to) if old_assigned_to else None,
                new_value=str(ticket.assigned_to) if ticket.assigned_to else None,
                details='Ticket employee assignment updated.'
            ))

        if old_priority != new_priority:
            db.session.add(WhatsAppConversationEvent(
                conversation_id=ticket.conversation_id,
                event_type='TICKET_PRIORITY_CHANGED',
                performed_by=session.get('user_id'),
                old_value=old_priority,
                new_value=new_priority,
                details=f'Ticket priority changed from {old_priority} to {new_priority}.'
            ))
        if new_status == 'RESOLVED':
            ticket.resolved_at = datetime.utcnow()
        elif ticket.status != 'RESOLVED':
            ticket.resolved_at = None

        if new_status == 'ASSIGNED' and not employee_id:
            flash('Please select an employee before assigning the ticket.')
            return redirect(url_for(
                'view_whatsapp_support_ticket',
                ticket_id=ticket_id
            ))

        try:
            db.session.commit()
            if old_status != new_status and new_status in {
                'ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED'
            }:

                status_messages = {
                    'ASSIGNED': (
                        f"Your MeVaChi support ticket {ticket.ticket_number} "
                        "has been assigned to our team."
                    ),
                    'IN_PROGRESS': (
                        f"Our team is working on your support ticket "
                        f"{ticket.ticket_number}."
                    ),
                    'RESOLVED': (
                        f"Your MeVaChi support ticket {ticket.ticket_number} "
                        "has been resolved. Thank you for your patience."
                    ),
                    'CLOSED': (
                        f"Your MeVaChi support ticket {ticket.ticket_number} "
                        "has been closed."
                    )
                }

                notification_message = status_messages[new_status]
                if whatsapp_outbound_enabled():

                    access_token = os.getenv('WHATSAPP_ACCESS_TOKEN')
                    phone_number_id = os.getenv('WHATSAPP_PHONE_NUMBER_ID')
                    api_version = os.getenv('WHATSAPP_GRAPH_API_VERSION')

                    if all([access_token, phone_number_id, api_version]):

                        recipient = ''.join(
                            ch for ch in ticket.phone_e164
                            if ch.isdigit()
                        )

                        try:
                            response = requests.post(
                                f'https://graph.facebook.com/'
                                f'{api_version}/{phone_number_id}/messages',
                                headers={
                                    'Authorization': f'Bearer {access_token}',
                                    'Content-Type': 'application/json'
                                },
                                json={
                                    'messaging_product': 'whatsapp',
                                    'recipient_type': 'individual',
                                    'to': recipient,
                                    'type': 'text',
                                    'text': {
                                        'preview_url': False,
                                        'body': notification_message
                                    }
                                },
                                timeout=20
                            )

                            response_data = response.json()

                            if response.ok:
                                outgoing_wa_id = (
                                    response_data.get('messages', [{}])[0].get('id')
                                )

                                if outgoing_wa_id:
                                    db.session.add(WhatsAppMessage(
                                        conversation_id=ticket.conversation_id,
                                        wa_message_id=outgoing_wa_id,
                                        direction='OUTGOING',
                                        sender_type='AI',
                                        message_type='TEXT',
                                        body=notification_message,
                                        source='WHATSAPP_AI',
                                        delivery_status='SENT',
                                        sent_at=datetime.utcnow()
                                    ))
                                    db.session.commit()
                            else:
                                app.logger.error(
                                    'Ticket status notification failed: %s',
                                    response_data
                                )

                        except requests.RequestException:
                            app.logger.exception(
                                'Ticket status notification API error.'
                            )
            flash('Support ticket updated successfully.')
        except Exception:
            db.session.rollback()
            app.logger.exception('Support ticket update failed.')
            flash('Could not update support ticket.')

        return redirect(url_for(
            'view_whatsapp_support_ticket',
            ticket_id=ticket_id
        ))

    return render_template(
        'whatsapp_support_ticket_details.html',
        ticket=ticket,
        employees=employees,
        ticket_events=ticket_events
    )
@app.route('/whatsapp')
def whatsapp_inbox():

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if not has_access('ADMIN', 'COMMERCIALS', 'SALES'):
        return redirect(url_for('dashboard'))

    conversations = WhatsAppConversation.query.order_by(
        WhatsAppConversation.last_message_at.desc(),
        WhatsAppConversation.created_at.desc()
    ).all()

    employees = User.query.filter_by(
        is_active='YES'
    ).order_by(User.full_name).all()

    selected_conversation = None
    messages = []
    appointments = []
    review_appointment_ids = set()

    conversation_id = request.args.get('conversation_id', type=int)

    if conversation_id:
        selected_conversation = WhatsAppConversation.query.get(
            conversation_id
        )

        if selected_conversation:
            messages = WhatsAppMessage.query.filter_by(
                conversation_id=conversation_id
            ).order_by(
                WhatsAppMessage.created_at.asc()
            ).all()

            appointments = WhatsAppAppointment.query.filter_by(
                conversation_id=conversation_id
            ).order_by(
                WhatsAppAppointment.created_at.desc()
            ).all()

            review_events = WhatsAppConversationEvent.query.filter_by(
                conversation_id=conversation_id,
                event_type='APPOINTMENT_REPLY_REVIEW_REQUIRED'
            ).order_by(
                WhatsAppConversationEvent.created_at.asc()
            ).all()

            resolved_events = WhatsAppConversationEvent.query.filter_by(
                conversation_id=conversation_id,
                event_type='APPOINTMENT_REPLY_REVIEW_RESOLVED'
            ).order_by(
                WhatsAppConversationEvent.created_at.asc()
            ).all()

            latest_review_by_appointment = {}
            latest_resolution_by_appointment = {}

            for event in review_events:
                if event.details and event.details.startswith('appointment_id='):
                    appointment_key = event.details.split(';', 1)[0]
                    latest_review_by_appointment[appointment_key] = event

            for event in resolved_events:
                if event.details and event.details.startswith('appointment_id='):
                    appointment_key = event.details.split(';', 1)[0]
                    latest_resolution_by_appointment[appointment_key] = event

            review_appointment_ids = set()

            for appointment_key, review_event in latest_review_by_appointment.items():
                resolution_event = latest_resolution_by_appointment.get(appointment_key)

                if (
                    resolution_event is None
                    or review_event.created_at > resolution_event.created_at
                ):
                    appointment_id_text = appointment_key.replace('appointment_id=', '')

                    if appointment_id_text.isdigit():
                        review_appointment_ids.add(int(appointment_id_text))


    return render_template(
        'whatsapp.html',
        conversations=conversations,
        employees=employees,
        selected_conversation=selected_conversation,
        messages=messages,
        appointments=appointments,
        review_appointment_ids=review_appointment_ids,
        today_date=datetime.utcnow().date().isoformat()
    )

@app.route('/whatsapp/<int:conversation_id>/mode', methods=['POST'])
def whatsapp_change_mode(conversation_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if not has_access('ADMIN', 'COMMERCIALS', 'SALES'):
        return redirect(url_for('dashboard'))

    if not validate_csrf_token():
        flash('Security validation failed. Please try again.')
        return redirect(url_for('whatsapp_inbox'))

    conversation = WhatsAppConversation.query.get_or_404(
        conversation_id
    )

    new_mode = request.form.get('handling_mode', '').upper()

    if new_mode not in ('AI', 'HUMAN'):
        flash('Invalid handling mode.')
        return redirect(
            url_for('whatsapp_inbox',
                    conversation_id=conversation_id)
        )

    old_mode = conversation.handling_mode
    conversation.handling_mode = new_mode

    db.session.add(WhatsAppConversationEvent(
        conversation_id=conversation_id,
        event_type='MODE_CHANGED',
        performed_by=session.get('user_id'),
        old_value=old_mode,
        new_value=new_mode,
        details='Conversation handling mode updated.'
    ))

    db.session.commit()

    flash(f'Conversation switched to {new_mode} mode.')

    return redirect(
        url_for('whatsapp_inbox',
                conversation_id=conversation_id)
    )

@app.route('/whatsapp/<int:conversation_id>/assign', methods=['POST'])
def whatsapp_assign_conversation(conversation_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if not has_access('ADMIN', 'COMMERCIALS', 'SALES'):
        return redirect(url_for('dashboard'))

    if not validate_csrf_token():
        flash('Security validation failed. Please try again.')
        return redirect(url_for('whatsapp_inbox'))

    conversation = WhatsAppConversation.query.get_or_404(
        conversation_id
    )

    employee_id = request.form.get('assigned_to', type=int)

    employee = None

    if employee_id:
        employee = User.query.filter(
            User.user_id == employee_id,
            User.is_active == 'YES',
            User.role.in_(['COMMERCIALS', 'SALES'])
        ).first()

        if not employee:
            flash('Please select a valid active employee.')
            return redirect(
                url_for('whatsapp_inbox',
                        conversation_id=conversation_id)
            )

    old_value = str(conversation.assigned_to or '')
    conversation.assigned_to = employee_id or None

    db.session.add(WhatsAppConversationEvent(
        conversation_id=conversation_id,
        event_type='ASSIGNED',
        performed_by=session.get('user_id'),
        old_value=old_value,
        new_value=str(employee_id or ''),
        details='Conversation employee assignment updated.'
    ))

    db.session.commit()

    flash('Conversation assignment updated.')

    return redirect(
        url_for('whatsapp_inbox',
                conversation_id=conversation_id)
    )

@app.route('/whatsapp/new-chat', methods=['POST'])
def whatsapp_new_chat():

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if not has_access('ADMIN', 'COMMERCIALS', 'SALES'):
        return redirect(url_for('dashboard'))

    if not validate_csrf_token():
        flash('Security validation failed. Please try again.')
        return redirect(url_for('whatsapp_inbox'))

    phone_input = request.form.get('phone', '').strip()
    display_name = request.form.get('display_name', '').strip()

    phone_digits = ''.join(ch for ch in phone_input if ch.isdigit())

    if len(phone_digits) == 10:
        phone = '+91' + phone_digits
    elif len(phone_digits) == 12 and phone_digits.startswith('91'):
        phone = '+' + phone_digits
    elif len(phone_digits) >= 8 and len(phone_digits) <= 15 and phone_input.startswith('+'):
        phone = '+' + phone_digits
    else:
        flash('Please enter a valid 10-digit Indian mobile number or an international number with country code.')
        return redirect(url_for('whatsapp_inbox'))

    conversation = WhatsAppConversation.query.filter_by(
        phone_e164=phone
    ).order_by(
        WhatsAppConversation.created_at.desc()
    ).first()

    if conversation:
        if display_name and not conversation.display_name:
            conversation.display_name = display_name

        conversation.handling_mode = 'HUMAN'
        db.session.commit()

        return redirect(url_for(
            'whatsapp_inbox',
            conversation_id=conversation.conversation_id
        ))

    conversation = WhatsAppConversation(
        phone_e164=phone,
        display_name=display_name or None,
        client_id=None,
        lead_id=None,
        status='OPEN',
        handling_mode='HUMAN'
    )

    db.session.add(conversation)
    db.session.commit()

    flash('New WhatsApp conversation created. You can now send a message.', 'success')

    return redirect(url_for(
        'whatsapp_inbox',
        conversation_id=conversation.conversation_id
    ))

@app.route('/whatsapp/<int:conversation_id>/send', methods=['POST'])
def whatsapp_send_message(conversation_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if not has_access('ADMIN', 'COMMERCIALS', 'SALES'):
        return redirect(url_for('dashboard'))

    if not validate_csrf_token():
        flash('Security validation failed. Please try again.')
        return redirect(url_for(
            'whatsapp_inbox',
            conversation_id=conversation_id
        ))
    if not whatsapp_outbound_enabled():
        flash('WhatsApp sending is temporarily disabled.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))
    conversation = WhatsAppConversation.query.get_or_404(
        conversation_id
    )

    if conversation.handling_mode != 'HUMAN':
        flash('Switch to Human mode before sending a manual reply.')
        return redirect(url_for(
            'whatsapp_inbox',
            conversation_id=conversation_id
        ))

    # Check WhatsApp 24-hour customer service window
    last_customer_message = WhatsAppMessage.query.filter_by(
        conversation_id=conversation_id,
        direction='INCOMING'
    ).order_by(
        WhatsAppMessage.created_at.desc()
    ).first()

    if (
        not last_customer_message
        or datetime.utcnow() - last_customer_message.created_at > timedelta(hours=24)
    ):
        flash(
            'The 24-hour customer service window has expired. '
            'Please send an approved WhatsApp template instead.',
            'warning'
        )
        return redirect(url_for(
            'whatsapp_inbox',
            conversation_id=conversation_id
        ))
    message_text = request.form.get('message', '').strip()

    if not message_text:
        flash('Message cannot be empty.')
        return redirect(url_for(
            'whatsapp_inbox',
            conversation_id=conversation_id
        ))

    if len(message_text) > 4096:
        flash('Message cannot exceed 4096 characters.')
        return redirect(url_for(
            'whatsapp_inbox',
            conversation_id=conversation_id
        ))

    access_token = os.getenv('WHATSAPP_ACCESS_TOKEN')
    phone_number_id = os.getenv('WHATSAPP_PHONE_NUMBER_ID')
    api_version = os.getenv('WHATSAPP_GRAPH_API_VERSION')

    if not all([access_token, phone_number_id, api_version]):
        flash('WhatsApp API credentials are not configured yet.')
        return redirect(url_for(
            'whatsapp_inbox',
            conversation_id=conversation_id
        ))

    recipient = ''.join(
        ch for ch in conversation.phone_e164 if ch.isdigit()
    )

    if not recipient:
        flash('Customer phone number is invalid.')
        return redirect(url_for(
            'whatsapp_inbox',
            conversation_id=conversation_id
        ))

    api_url = (
        f'https://graph.facebook.com/'
        f'{api_version}/{phone_number_id}/messages'
    )

    payload = {
        'messaging_product': 'whatsapp',
        'recipient_type': 'individual',
        'to': recipient,
        'type': 'text',
        'text': {
            'preview_url': False,
            'body': message_text
        }
    }

    try:
        response = requests.post(
            api_url,
            headers={
                'Authorization': f'Bearer {access_token}',
                'Content-Type': 'application/json'
            },
            json=payload,
            timeout=20
        )

        response_data = response.json()

        if not response.ok:
            app.logger.error(
                'WhatsApp send failed: %s',
                response_data
            )
            flash('WhatsApp could not send the message. Please check the API configuration.')
            return redirect(url_for(
                'whatsapp_inbox',
                conversation_id=conversation_id
            ))

        wa_message_id = (
            response_data.get('messages', [{}])[0].get('id')
        )

        if not wa_message_id:
            flash('Meta did not return a message ID.')
            return redirect(url_for(
                'whatsapp_inbox',
                conversation_id=conversation_id
            ))

        outgoing_message = WhatsAppMessage(
            conversation_id=conversation_id,
            wa_message_id=wa_message_id,
            direction='OUTGOING',
            sender_type='HUMAN',
            sender_user_id=session.get('user_id'),
            message_type='TEXT',
            body=message_text,
            source='CRM',
            delivery_status='SENT',
            sent_at=datetime.utcnow()
        )

        conversation.last_message_at = datetime.utcnow()

        db.session.add(outgoing_message)
        db.session.commit()

        flash('WhatsApp message sent successfully.')

    except requests.RequestException:
        db.session.rollback()
        app.logger.exception('WhatsApp API connection error.')
        flash('Could not connect to WhatsApp. Please try again.')

    except Exception:
        db.session.rollback()
        app.logger.exception('Unexpected WhatsApp message error.')
        flash('An unexpected error occurred while sending the message.')

    return redirect(url_for(
        'whatsapp_inbox',
        conversation_id=conversation_id
    ))

@app.route('/whatsapp/<int:conversation_id>/send-template', methods=['POST'])
def whatsapp_send_template(conversation_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if not has_access('ADMIN', 'COMMERCIALS', 'SALES'):
        return redirect(url_for('dashboard'))

    if not validate_csrf_token():
        flash('Security validation failed. Please try again.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

    if not whatsapp_outbound_enabled():
        flash('WhatsApp sending is temporarily disabled.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

    conversation = WhatsAppConversation.query.get_or_404(conversation_id)

    template_name = request.form.get('template_name', '').strip()
    language_code = request.form.get('language_code', 'en').strip()

    if not template_name:
        flash('Please enter an approved WhatsApp template name.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

    access_token = os.getenv('WHATSAPP_ACCESS_TOKEN')
    phone_number_id = os.getenv('WHATSAPP_PHONE_NUMBER_ID')
    api_version = os.getenv('WHATSAPP_GRAPH_API_VERSION')

    if not all([access_token, phone_number_id, api_version]):
        flash('WhatsApp API credentials are not configured.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

    recipient = ''.join(
        ch for ch in conversation.phone_e164 if ch.isdigit()
    )

    if not recipient:
        flash('Customer phone number is invalid.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

    api_url = (
        f'https://graph.facebook.com/'
        f'{api_version}/{phone_number_id}/messages'
    )

    payload = {
        'messaging_product': 'whatsapp',
        'to': recipient,
        'type': 'template',
        'template': {
            'name': template_name,
            'language': {
                'code': language_code
            }
        }
    }

    try:
        response = requests.post(
            api_url,
            headers={
                'Authorization': f'Bearer {access_token}',
                'Content-Type': 'application/json'
            },
            json=payload,
            timeout=20
        )

        response_data = response.json()

        if not response.ok:
            app.logger.error(
                'WhatsApp template send failed: %s',
                response_data
            )
            flash('WhatsApp template could not be sent. Check its approval and configuration.')
            return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

        wa_message_id = (
            response_data.get('messages', [{}])[0].get('id')
        )

        if not wa_message_id:
            flash('Meta did not return a message ID.')
            return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

        outgoing_message = WhatsAppMessage(
            conversation_id=conversation_id,
            wa_message_id=wa_message_id,
            direction='OUTGOING',
            sender_type='HUMAN',
            sender_user_id=session.get('user_id'),
            message_type='TEMPLATE',
            body=f'Template sent: {template_name}',
            source='CRM',
            delivery_status='SENT',
            sent_at=datetime.utcnow()
        )

        conversation.last_message_at = datetime.utcnow()

        db.session.add(outgoing_message)
        db.session.commit()

        flash('WhatsApp template sent successfully.')

    except requests.RequestException:
        db.session.rollback()
        app.logger.exception('WhatsApp template API connection error.')
        flash('Could not connect to WhatsApp. Please try again.')

    except Exception:
        db.session.rollback()
        app.logger.exception('Unexpected WhatsApp template error.')
        flash('An unexpected error occurred while sending the template.')

    return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

@app.route('/whatsapp/<int:conversation_id>/appointments/create', methods=['POST'])
def whatsapp_create_appointment(conversation_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if not has_access('ADMIN', 'COMMERCIALS', 'SALES'):
        return redirect(url_for('dashboard'))

    if not validate_csrf_token():
        flash('Security validation failed. Please try again.')
        return redirect(url_for('whatsapp_inbox'))

    conversation = WhatsAppConversation.query.get_or_404(conversation_id)

    date_text = request.form.get('requested_date', '').strip()
    slot = request.form.get('requested_slot', '').strip().upper()
    appointment_type = request.form.get('appointment_type', 'SERVICE').strip().upper()

    try:
        requested_date = datetime.strptime(date_text, '%Y-%m-%d').date()
    except (TypeError, ValueError):
        flash('Please enter a valid appointment date.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

    if requested_date < datetime.utcnow().date():
        flash('Appointment date cannot be in the past.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

    if slot not in ('FIRST_HALF', 'SECOND_HALF'):
        flash('Please select a valid time slot.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

    if appointment_type not in ('SERVICE', 'CMC'):
        flash('Please select a valid appointment type.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

    appointment = WhatsAppAppointment(
        conversation_id=conversation_id,
        client_id=conversation.client_id,
        appointment_type=appointment_type,
        requested_date=requested_date,
        requested_slot=slot,
        status='PENDING_EMPLOYEE',
        employee_id=session.get('user_id')
    )

    db.session.add(appointment)
    db.session.commit()

    flash('Appointment request recorded.')
    return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))


@app.route('/whatsapp/<int:conversation_id>/appointments/<int:appointment_id>/action', methods=['POST'])
def whatsapp_appointment_action(conversation_id, appointment_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if not has_access('ADMIN', 'COMMERCIALS', 'SALES'):
        return redirect(url_for('dashboard'))

    if not validate_csrf_token():
        flash('Security validation failed. Please try again.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))
    if not whatsapp_outbound_enabled():
        flash('WhatsApp sending is temporarily disabled.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))
    appointment = WhatsAppAppointment.query.filter_by(
        appointment_id=appointment_id,
        conversation_id=conversation_id
    ).first_or_404()

    conversation = WhatsAppConversation.query.get_or_404(conversation_id)
    action = request.form.get('action', '').strip().upper()

    if appointment.status not in (
        'PENDING_EMPLOYEE',
        'ALTERNATIVE_PROPOSED',
        'ALTERNATIVE_REQUIRED'
    ):
        flash('This appointment is no longer awaiting an employee action.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

    if action == 'CONFIRM_REQUESTED':
        target_date = appointment.requested_date
        target_slot = appointment.requested_slot
        message_text = (
            f"Your {appointment.appointment_type.lower()} appointment is confirmed "
            f"for {target_date.strftime('%d %b %Y')}, "
            f"{'first half' if target_slot == 'FIRST_HALF' else 'second half'}. "
            "Thank you."
        )

    elif action == 'PROPOSE_ALTERNATIVE':
        date_text = request.form.get('proposed_date', '').strip()
        target_slot = request.form.get('proposed_slot', '').strip().upper()

        try:
            target_date = datetime.strptime(date_text, '%Y-%m-%d').date()
        except (TypeError, ValueError):
            flash('Please enter a valid alternative date.')
            return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

        if target_date < datetime.utcnow().date():
            flash('Alternative date cannot be in the past.')
            return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

        if target_slot not in ('FIRST_HALF', 'SECOND_HALF'):
            flash('Please select a valid alternative slot.')
            return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

        if target_date == appointment.requested_date and target_slot == appointment.requested_slot:
            flash('Please suggest a different date or slot.')
            return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

        message_text = (
            f"Unfortunately, your requested {appointment.appointment_type.lower()} "
            f"appointment slot is unavailable. We can offer "
            f"{target_date.strftime('%d %b %Y')}, "
            f"{'first half' if target_slot == 'FIRST_HALF' else 'second half'}. "
            "Please reply YES to confirm or NO if you need another option."
        )

    else:
        flash('Invalid appointment action.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

    access_token = os.getenv('WHATSAPP_ACCESS_TOKEN')
    phone_number_id = os.getenv('WHATSAPP_PHONE_NUMBER_ID')
    api_version = os.getenv('WHATSAPP_GRAPH_API_VERSION')

    mock_send = (
        os.getenv('APP_ENV', '').lower() == 'development'
        and os.getenv('WHATSAPP_MOCK_SEND', '').upper() == 'YES'
    )

    recipient = ''.join(ch for ch in conversation.phone_e164 if ch.isdigit())
    if not recipient:
        flash('Customer phone number is invalid.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

    if not mock_send and not all([access_token, phone_number_id, api_version]):
        flash('WhatsApp API credentials are not configured. No appointment notification was sent.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

    try:
        wa_message_id = None

        if not mock_send:
            response = requests.post(
                f'https://graph.facebook.com/{api_version}/{phone_number_id}/messages',
                headers={
                    'Authorization': f'Bearer {access_token}',
                    'Content-Type': 'application/json'
                },
                json={
                    'messaging_product': 'whatsapp',
                    'recipient_type': 'individual',
                    'to': recipient,
                    'type': 'text',
                    'text': {'preview_url': False, 'body': message_text}
                },
                timeout=20
            )

            response_data = response.json()
            if not response.ok:
                app.logger.error('Appointment WhatsApp send failed: %s', response_data)
                flash('WhatsApp could not send the appointment update.')
                return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

            wa_message_id = response_data.get('messages', [{}])[0].get('id')
            if not wa_message_id:
                flash('Meta did not return a message ID. Appointment was not updated.')
                return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

        now = datetime.utcnow()

        db.session.add(WhatsAppMessage(
            conversation_id=conversation_id,
            wa_message_id=wa_message_id,
            direction='OUTGOING',
            sender_type='HUMAN',
            sender_user_id=session.get('user_id'),
            message_type='TEXT',
            body=message_text,
            source='CRM_TEST' if mock_send else 'CRM',
            delivery_status='SIMULATED' if mock_send else 'SENT',
            sent_at=now
        ))

        if action == 'CONFIRM_REQUESTED':
            appointment.status = 'CONFIRMED'
            appointment.proposed_date = None
            appointment.proposed_slot = None
            appointment.customer_confirmed_at = now
        else:
            appointment.status = 'ALTERNATIVE_PROPOSED'
            appointment.proposed_date = target_date
            appointment.proposed_slot = target_slot

        appointment.employee_id = session.get('user_id')

        pending_review = WhatsAppConversationEvent.query.filter(
            WhatsAppConversationEvent.conversation_id == conversation_id,
            WhatsAppConversationEvent.event_type == 'APPOINTMENT_REPLY_REVIEW_REQUIRED',
            WhatsAppConversationEvent.details.like(
                f'appointment_id={appointment.appointment_id};%'
            )
        ).first()

        if pending_review:
            db.session.add(WhatsAppConversationEvent(
                conversation_id=conversation_id,
                event_type='APPOINTMENT_REPLY_REVIEW_RESOLVED',
                performed_by=session.get('user_id'),
                old_value='REVIEW_REQUIRED',
                new_value='RESOLVED',
                details=(
                    f'appointment_id={appointment.appointment_id}; '
                    f'Employee handled appointment using action {action}.'
                )
            ))

        conversation.last_message_at = now
        db.session.commit()

        if mock_send:
            flash('Appointment saved locally in test mode. No WhatsApp message was sent.')
        else:
            flash('Appointment update sent and recorded.')

    except requests.RequestException:
        db.session.rollback()
        app.logger.exception('Appointment WhatsApp connection error.')
        flash('Could not connect to WhatsApp. Appointment was not updated.')

    except Exception:
        db.session.rollback()
        app.logger.exception('Unexpected appointment action error.')
        flash('Unexpected error. Appointment was not updated.')

    return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

@app.route('/whatsapp/<int:conversation_id>/feedback/request', methods=['POST'])
def whatsapp_request_feedback(conversation_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if not has_access('ADMIN', 'COMMERCIALS', 'SALES'):
        return redirect(url_for('dashboard'))

    if not validate_csrf_token():
        flash('Security validation failed. Please try again.')
        return redirect(url_for('whatsapp_inbox'))
    if not whatsapp_outbound_enabled():
        flash('WhatsApp sending is temporarily disabled.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))
    conversation = WhatsAppConversation.query.get_or_404(conversation_id)

    pending_feedback = WhatsAppFeedback.query.filter(
        WhatsAppFeedback.conversation_id == conversation_id,
        WhatsAppFeedback.status.in_(['PENDING', 'AWAITING_COMMENT'])
    ).first()

    if pending_feedback:
        flash('A feedback request is already awaiting customer response.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

    message_text = (
        "MeVaChi – Service Feedback\n\n"
        "Dear Customer,\n\n"
        "We hope you are satisfied with the service provided by our team.\n"
        "Please rate your service experience:\n\n"
        "1 – Satisfied 😊\n"
        "2 – Not Satisfied ☹️\n\n"
        "Please reply with 1 or 2.\n"
        "Thank you for choosing MeVaChi!"
    )

    mock_send = (
        os.getenv('APP_ENV', '').lower() == 'development'
        and os.getenv('WHATSAPP_MOCK_SEND', '').upper() == 'YES'
    )

    access_token = os.getenv('WHATSAPP_ACCESS_TOKEN')
    phone_number_id = os.getenv('WHATSAPP_PHONE_NUMBER_ID')
    api_version = os.getenv('WHATSAPP_GRAPH_API_VERSION')

    recipient = ''.join(
        ch for ch in (conversation.phone_e164 or '') if ch.isdigit()
    )

    if not recipient:
        flash('Customer phone number is invalid.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

    if not mock_send and not all([access_token, phone_number_id, api_version]):
        flash('WhatsApp API credentials are missing. No feedback request was sent.')
        return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

    try:
        wa_message_id = None

        if not mock_send:
            response = requests.post(
                f'https://graph.facebook.com/{api_version}/{phone_number_id}/messages',
                headers={
                    'Authorization': f'Bearer {access_token}',
                    'Content-Type': 'application/json'
                },
                json={
                    'messaging_product': 'whatsapp',
                    'recipient_type': 'individual',
                    'to': recipient,
                    'type': 'text',
                    'text': {
                        'preview_url': False,
                        'body': message_text
                    }
                },
                timeout=20
            )

            response_data = response.json()

            if not response.ok:
                app.logger.error('Feedback request send failed: %s', response_data)
                flash('WhatsApp could not send the feedback request.')
                return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

            wa_message_id = response_data.get('messages', [{}])[0].get('id')

            if not wa_message_id:
                flash('Meta did not return a message ID.')
                return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

        now = datetime.utcnow()

        feedback = WhatsAppFeedback(
            conversation_id=conversation_id,
            client_id=conversation.client_id,
            employee_id=session.get('user_id'),
            status='PENDING',
            requested_at=now
        )

        db.session.add(feedback)

        db.session.add(WhatsAppMessage(
            conversation_id=conversation_id,
            wa_message_id=wa_message_id,
            direction='OUTGOING',
            sender_type='HUMAN',
            sender_user_id=session.get('user_id'),
            message_type='TEXT',
            body=message_text,
            source='CRM_TEST' if mock_send else 'CRM',
            delivery_status='SIMULATED' if mock_send else 'SENT',
            sent_at=now
        ))

        conversation.last_message_at = now
        db.session.commit()

        if mock_send:
            flash('Feedback request saved in local test mode. No WhatsApp message was sent.')
        else:
            flash('Feedback request sent successfully.')

    except requests.RequestException:
        db.session.rollback()
        app.logger.exception('Feedback request connection error.')
        flash('Could not connect to WhatsApp. Feedback request was not saved.')

    except Exception:
        db.session.rollback()
        app.logger.exception('Unexpected feedback request error.')
        flash('Unexpected error. Feedback request was not saved.')

    return redirect(url_for('whatsapp_inbox', conversation_id=conversation_id))

@app.route('/webhook/whatsapp', methods=['GET'])
def whatsapp_webhook_verify():

    verify_token = os.getenv('WHATSAPP_VERIFY_TOKEN')

    mode = request.args.get('hub.mode')
    token = request.args.get('hub.verify_token')
    challenge = request.args.get('hub.challenge')

    if (
        verify_token
        and mode == 'subscribe'
        and token
        and hmac.compare_digest(token, verify_token)
        and challenge
    ):
        return challenge, 200, {
            'Content-Type': 'text/plain'
        }

    return 'Webhook verification failed', 403

@app.route('/webhook/whatsapp', methods=['POST'])
def whatsapp_webhook_receive():

    app_secret = os.getenv('WHATSAPP_APP_SECRET')

    if not app_secret:
        return jsonify({'error': 'Webhook secret not configured'}), 503

    raw_body = request.get_data(cache=True)

    signature = request.headers.get(
        'X-Hub-Signature-256', ''
    )

    expected_signature = 'sha256=' + hmac.new(
        app_secret.encode('utf-8'),
        raw_body,
        digestmod='sha256'
    ).hexdigest()

    if not hmac.compare_digest(signature, expected_signature):
        return jsonify({'error': 'Invalid signature'}), 403

    try:
        payload = request.get_json(silent=True)

        if not isinstance(payload, dict):
            return jsonify({'error': 'Invalid JSON'}), 400

        ai_reply_jobs = []
        feedback_reply_jobs = []
        menu_jobs = []
        menu_selection_jobs = []
        ticket_ack_jobs = []

        for entry in payload.get('entry', []):
            for change in entry.get('changes', []):

                value = change.get('value', {})

                # Update delivery, read and failed statuses.
                for status_data in value.get('statuses', []):

                    wa_id = status_data.get('id')
                    status = status_data.get('status', '').upper()

                    status_map = {
                        'SENT': 'SENT',
                        'DELIVERED': 'DELIVERED',
                        'READ': 'READ',
                        'FAILED': 'FAILED'
                    }

                    if wa_id and status in status_map:

                        message = WhatsAppMessage.query.filter_by(
                            wa_message_id=wa_id
                        ).first()

                        if message:
                            message.delivery_status = status_map[status]

                            if status == 'DELIVERED':
                                message.delivered_at = datetime.utcnow()

                            elif status == 'READ':
                                message.read_at = datetime.utcnow()

                contacts = value.get('contacts', [])

                for incoming in value.get('messages', []):

                    wa_message_id = incoming.get('id')
                    sender = incoming.get('from')

                    if not wa_message_id or not sender:
                        continue

                    # Ignore duplicate webhook deliveries.
                    existing = WhatsAppMessage.query.filter_by(
                        wa_message_id=wa_message_id
                    ).first()

                    if existing:
                        continue

                    phone = '+' + ''.join(
                        ch for ch in str(sender) if ch.isdigit()
                    )

                    if phone == '+':
                        continue

                    contact_name = None

                    for contact in contacts:
                        if contact.get('wa_id') == sender:
                            contact_name = (
                                contact.get('profile', {}).get('name')
                            )
                            break

                    conversation = WhatsAppConversation.query.filter_by(
                        phone_e164=phone
                    ).order_by(
                        WhatsAppConversation.created_at.desc()
                    ).first()

                    is_new_conversation = False

                    if conversation:
                        last_activity = (
                            conversation.last_message_at
                            or conversation.created_at
                        )

                        if (
                            conversation.status == 'CLOSED'
                            or (
                                last_activity
                                and datetime.utcnow() - last_activity
                                >= timedelta(hours=24)
                            )
                        ):
                            conversation = None
                            is_new_conversation = True

                    if not conversation:
                        is_new_conversation = True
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

                        match_result = match_customer_records(
                            incoming_phone=phone,
                            clients=clients,
                            leads=leads,
                            proposals=proposals,
                            sales_pipeline=sales_pipeline,
                            meetings=meetings,
                            visits=visits
                        )

                        matched_client_id = None
                        matched_lead_id = None
                        display_name = contact_name or phone

                        if (
                            match_result.get("status") == "client"
                            and not match_result.get("requires_manual_verification")
                            and len(match_result.get("entities", [])) == 1
                        ):
                            entity = match_result["entities"][0]
                            matched_client_id = entity["entity_id"]
                            display_name = entity.get("display_name") or display_name

                        elif (
                            match_result.get("status") == "lead"
                            and not match_result.get("requires_manual_verification")
                            and len(match_result.get("entities", [])) == 1
                        ):
                            entity = match_result["entities"][0]
                            matched_lead_id = entity["entity_id"]
                            display_name = entity.get("display_name") or display_name

                        conversation = WhatsAppConversation(
                            phone_e164=phone,
                            display_name=display_name,
                            client_id=matched_client_id,
                            lead_id=matched_lead_id,
                            status='OPEN',
                            handling_mode='AI'
                        )

                        db.session.add(conversation)
                        db.session.flush()

                    elif contact_name and not conversation.display_name:
                        conversation.display_name = contact_name

                    message_type = incoming.get('type', 'UNKNOWN').upper()
                    body = None
                    media_id = None
                    interactive_reply_id = None
                    media_mime_type = None
                    media_filename = None

                    if message_type == 'TEXT':
                        body = incoming.get('text', {}).get('body')

                    elif message_type in (
                        'IMAGE', 'VIDEO', 'DOCUMENT', 'AUDIO', 'STICKER'
                    ):
                        media = incoming.get(message_type.lower(), {})
                        media_id = media.get('id')
                        media_mime_type = media.get('mime_type')
                        media_filename = media.get('filename')
                        body = media.get('caption')

                    elif message_type == 'BUTTON':
                        body = incoming.get('button', {}).get('text')

                    elif message_type == 'INTERACTIVE':
                        interactive = incoming.get('interactive', {})
                        reply = (
                            interactive.get('button_reply')
                            or interactive.get('list_reply')
                            or {}
                        )
                        body = reply.get('title')
                        interactive_reply_id = reply.get('id')
                        interactive_reply_id = reply.get('id')

                    elif message_type == 'LOCATION':
                        location = incoming.get('location', {})
                        body = (
                            f"Location: {location.get('latitude')}, "
                            f"{location.get('longitude')}"
                        )

                    else:
                        body = f'Incoming {message_type.lower()} message'

                    message = WhatsAppMessage(
                        conversation_id=conversation.conversation_id,
                        wa_message_id=wa_message_id,
                        direction='INCOMING',
                        sender_type='CUSTOMER',
                        message_type=message_type,
                        body=body,
                        media_id=media_id,
                        media_mime_type=media_mime_type,
                        media_filename=media_filename,
                        source='WHATSAPP',
                        delivery_status='RECEIVED'
                    )

                    db.session.add(message)
                    db.session.flush()
                    conversation.last_message_at = datetime.utcnow()

                    if is_new_conversation:
                        menu_jobs.append(conversation.conversation_id)

                    if interactive_reply_id:
                        menu_selection_jobs.append((
                            conversation.conversation_id,
                            interactive_reply_id
                        ))

                    feedback_reply_handled = False
                    ticket_intake_handled = False

                    if message_type == 'TEXT' and body:

                        pending_ticket_intake = WhatsAppConversationEvent.query.filter_by(
                            conversation_id=conversation.conversation_id,
                            event_type='TICKET_INTAKE_STARTED',
                            new_value='WAITING_FOR_DESCRIPTION'
                        ).order_by(
                            WhatsAppConversationEvent.created_at.desc()
                        ).first()

                        if pending_ticket_intake:

                            ticket_description = body.strip()

                            if ticket_description:

                                ticket = WhatsAppSupportTicket(
                                    ticket_number='PENDING',
                                    conversation_id=conversation.conversation_id,
                                    client_id=conversation.client_id,
                                    lead_id=conversation.lead_id,
                                    customer_name=conversation.display_name,
                                    phone_e164=conversation.phone_e164,
                                    category='OTHER',
                                    subject=ticket_description[:255],
                                    description=ticket_description,
                                    priority='MEDIUM',
                                    status='OPEN'
                                )

                                db.session.add(ticket)
                                db.session.flush()

                                ticket.ticket_number = (
                                    f"WST-{datetime.utcnow():%Y%m%d}-"
                                    f"{ticket.ticket_id:06d}"
                                )

                                pending_ticket_intake.new_value = 'COMPLETED'
                                conversation.handling_mode = 'HUMAN'
                                ticket_intake_handled = True
                                ticket_ack_jobs.append((
                                    conversation.conversation_id,
                                    ticket.ticket_number
                                ))
                                db.session.add(WhatsAppConversationEvent(
                                    conversation_id=conversation.conversation_id,
                                    event_type='TICKET_CREATED',
                                    old_value='WAITING_FOR_DESCRIPTION',
                                    new_value='COMPLETED',
                                    details=f'Support ticket created: {ticket.ticket_number}'
                                ))
                    if message_type == 'TEXT' and body:
                        active_feedback = WhatsAppFeedback.query.filter(
                            WhatsAppFeedback.conversation_id == conversation.conversation_id,
                            WhatsAppFeedback.status.in_([
                                'PENDING',
                                'AWAITING_COMMENT'
                            ])
                        ).order_by(
                            WhatsAppFeedback.requested_at.desc()
                        ).first()

                        if active_feedback:
                            feedback_reply_handled = True
                            customer_reply = body.strip()

                            feedback_response = None
                            now = datetime.utcnow()

                            if active_feedback.status == 'PENDING':

                                if customer_reply == '1':
                                    active_feedback.rating = 1
                                    active_feedback.status = 'COMPLETED'
                                    active_feedback.responded_at = now

                                    feedback_response = (
                                        "Thank you for choosing MeVaChi! "
                                        "We're glad you had a positive experience. "
                                        "Your feedback means a lot to us, "
                                        "and we look forward to serving you again."
                                    )

                                elif customer_reply == '2':
                                    active_feedback.rating = 2
                                    active_feedback.status = 'AWAITING_COMMENT'
                                    active_feedback.responded_at = now

                                    feedback_response = (
                                        "We're sorry to hear that your experience "
                                        "wasn't satisfactory. We'd appreciate it if "
                                        "you could share what went wrong. Your feedback "
                                        "will help us improve.\n\n"
                                        "You can also reply SKIP if you don't wish "
                                        "to share a comment."
                                    )

                                else:
                                    feedback_response = (
                                        "Please reply with:\n"
                                        "1 - Satisfied 😊\n"
                                        "2 - Not Satisfied ☹️"
                                    )

                            elif active_feedback.status == 'AWAITING_COMMENT':

                                if customer_reply.upper() == 'SKIP':
                                    active_feedback.status = 'COMPLETED'

                                    feedback_response = (
                                        "Thank you for your feedback. "
                                        "We appreciate you taking the time "
                                        "to share your experience with MeVaChi."
                                    )

                                else:
                                    active_feedback.comment = customer_reply
                                    active_feedback.comment_received_at = now
                                    active_feedback.status = 'COMPLETED'

                                    feedback_response = (
                                        "Thank you for sharing your feedback. "
                                        "We have received your comments, and "
                                        "our team will review them. "
                                        "We appreciate your help in improving "
                                        "our services."
                                    )

                            if feedback_response:
                                feedback_reply_jobs.append((
                                    conversation.conversation_id,
                                    feedback_response
                                ))
                    appointment_reply_handled = False

                    if (
                        not feedback_reply_handled
                        and message_type == 'TEXT'
                        and body
                    ):
                        latest_appointment = WhatsAppAppointment.query.filter_by(
                            conversation_id=conversation.conversation_id,
                            status='ALTERNATIVE_PROPOSED'
                        ).order_by(
                            WhatsAppAppointment.created_at.desc()
                        ).first()

                        if latest_appointment:
                            appointment_reply_handled = True

                            try:
                                classification = classify_appointment_reply(
                                    body,
                                    latest_appointment.proposed_date.isoformat(),
                                    latest_appointment.proposed_slot
                                )
                            except Exception:
                                app.logger.exception(
                                    'Appointment reply classification failed.'
                                )
                                classification = 'UNCLEAR'

                            if classification == 'CONFIRM':
                                latest_appointment.status = 'CONFIRMED'
                                latest_appointment.customer_confirmed_at = datetime.utcnow()

                                db.session.add(WhatsAppConversationEvent(
                                    conversation_id=conversation.conversation_id,
                                    event_type='APPOINTMENT_CONFIRMED',
                                    performed_by=None,
                                    old_value='ALTERNATIVE_PROPOSED',
                                    new_value='CONFIRMED',
                                    details='Customer clearly accepted the proposed alternative slot.'
                                ))

                            elif classification == 'DECLINE':
                                latest_appointment.status = 'ALTERNATIVE_REQUIRED'

                                db.session.add(WhatsAppConversationEvent(
                                    conversation_id=conversation.conversation_id,
                                    event_type='APPOINTMENT_ALTERNATIVE_DECLINED',
                                    performed_by=None,
                                    old_value='ALTERNATIVE_PROPOSED',
                                    new_value='ALTERNATIVE_REQUIRED',
                                    details='Customer declined the proposed slot or requested another alternative.'
                                ))

                            else:
                                conversation.handling_mode = 'HUMAN'

                                db.session.add(WhatsAppConversationEvent(
                                    conversation_id=conversation.conversation_id,
                                    event_type='APPOINTMENT_REPLY_REVIEW_REQUIRED',
                                    performed_by=None,
                                    old_value='ALTERNATIVE_PROPOSED',
                                    new_value='ALTERNATIVE_PROPOSED',
                                    details=f'appointment_id={latest_appointment.appointment_id}; Customer reply was unclear or could not be classified. Employee review required.'
                                ))

                    if (
                        not feedback_reply_handled
                        and not appointment_reply_handled
                        and not ticket_intake_handled
                        and conversation.handling_mode == 'AI'
                        and message_type == 'TEXT'
                        and body
                    ):
                        ai_reply_jobs.append((
                            conversation.conversation_id,
                            message.message_id,
                            body
                        ))

        db.session.commit()
        # Send main menu for fresh WhatsApp conversations.
        for conversation_id in menu_jobs:

            if not whatsapp_outbound_enabled():
                break

            try:
                access_token = os.getenv('WHATSAPP_ACCESS_TOKEN')
                phone_number_id = os.getenv('WHATSAPP_PHONE_NUMBER_ID')
                api_version = os.getenv('WHATSAPP_GRAPH_API_VERSION')

                if not all([access_token, phone_number_id, api_version]):
                    app.logger.warning(
                        'Main menu skipped: WhatsApp credentials are missing.'
                    )
                    continue

                menu_conversation = db.session.get(
                    WhatsAppConversation,
                    conversation_id
                )

                if not menu_conversation:
                    continue

                recipient = ''.join(
                    ch for ch in (menu_conversation.phone_e164 or '')
                    if ch.isdigit()
                )

                if not recipient:
                    continue

                menu_payload = {
                    'messaging_product': 'whatsapp',
                    'recipient_type': 'individual',
                    'to': recipient,
                    'type': 'interactive',
                    'interactive': {
                        'type': 'list',
                        'header': {
                            'type': 'text',
                            'text': 'Welcome to MeVaChi'
                        },
                        'body': {
                            'text': 'How can we help you today? Please select an option.'
                        },
                        'action': {
                            'button': 'View Options',
                            'sections': [
                                {
                                    'title': 'Main Menu',
                                    'rows': [
                                        {
                                            'id': 'SERVICE_CMC',
                                            'title': 'Service / CMC'
                                        },
                                        {
                                            'id': 'PRODUCT_ENQUIRY',
                                            'title': 'Product Enquiry'
                                        },
                                        {
                                            'id': 'RAISE_TICKET',
                                            'title': 'Raise a Support Ticket'
                                        },
                                        {
                                            'id': 'HUMAN_REQUEST',
                                            'title': 'Talk to an Employee'
                                        }
                                    ]
                                }
                            ]
                        }
                    }
                }

                response = requests.post(
                    f'https://graph.facebook.com/{api_version}/{phone_number_id}/messages',
                    headers={
                        'Authorization': f'Bearer {access_token}',
                        'Content-Type': 'application/json'
                    },
                    json=menu_payload,
                    timeout=20
                )

                response.raise_for_status()
                response_data = response.json()

                outgoing_wa_id = (
                    response_data.get('messages', [{}])[0].get('id')
                )

                if outgoing_wa_id:
                    db.session.add(WhatsAppMessage(
                        conversation_id=conversation_id,
                        wa_message_id=outgoing_wa_id,
                        direction='OUTGOING',
                        sender_type='AI',
                        message_type='INTERACTIVE',
                        body='Welcome to MeVaChi - Main Menu',
                        source='WHATSAPP_MENU',
                        delivery_status='SENT',
                        sent_at=datetime.utcnow()
                    ))

                    menu_conversation.last_message_at = datetime.utcnow()
                    db.session.commit()

            except Exception:
                db.session.rollback()
                app.logger.exception(
                    'WhatsApp main menu sending failed for conversation %s',
                    conversation_id
                )
        # Process main menu selections.
        for conversation_id, selected_option in menu_selection_jobs:

            if selected_option == 'RAISE_TICKET':

                db.session.add(WhatsAppConversationEvent(
                    conversation_id=conversation_id,
                    event_type='TICKET_INTAKE_STARTED',
                    old_value=None,
                    new_value='WAITING_FOR_DESCRIPTION',
                    details='Customer selected Raise a Support Ticket.'
                ))

                db.session.commit()

                if not whatsapp_outbound_enabled():
                    continue

                try:
                    access_token = os.getenv('WHATSAPP_ACCESS_TOKEN')
                    phone_number_id = os.getenv('WHATSAPP_PHONE_NUMBER_ID')
                    api_version = os.getenv('WHATSAPP_GRAPH_API_VERSION')

                    if not all([access_token, phone_number_id, api_version]):
                        continue

                    ticket_conversation = db.session.get(
                        WhatsAppConversation,
                        conversation_id
                    )

                    if not ticket_conversation:
                        continue

                    recipient = ''.join(
                        ch for ch in (ticket_conversation.phone_e164 or '')
                        if ch.isdigit()
                    )

                    response = requests.post(
                        f'https://graph.facebook.com/{api_version}/{phone_number_id}/messages',
                        headers={
                            'Authorization': f'Bearer {access_token}',
                            'Content-Type': 'application/json'
                        },
                        json={
                            'messaging_product': 'whatsapp',
                            'to': recipient,
                            'type': 'text',
                            'text': {
                                'preview_url': False,
                                'body': (
                                    'Please describe the issue you are facing. '
                                    'Our team will register a support ticket '
                                    'and get back to you.'
                                )
                            }
                        },
                        timeout=20
                    )

                    response.raise_for_status()

                except Exception:
                    db.session.rollback()
                    app.logger.exception(
                        'Support ticket intake prompt failed.'
                    )

            elif selected_option == 'SERVICE_CMC':

                service_conversation = db.session.get(
                    WhatsAppConversation,
                    conversation_id
                )

                if not service_conversation:
                    continue

                target_employee = User.query.filter(
                    User.full_name.ilike('%Gungun%'),
                    User.role == 'COMMERCIALS',
                    User.is_active == 'YES'
                ).first()

                if not target_employee:
                    db.session.add(WhatsAppConversationEvent(
                        conversation_id=conversation_id,
                        event_type='ROUTING_FAILED',
                        old_value=None,
                        new_value='SERVICE_CMC',
                        details='No active employee found for Service / CMC routing.'
                    ))
                    db.session.commit()
                    continue

                old_assigned_to = service_conversation.assigned_to
                old_handling_mode = service_conversation.handling_mode

                service_conversation.assigned_to = target_employee.user_id
                service_conversation.handling_mode = 'HUMAN'

                db.session.add(WhatsAppConversationEvent(
                    conversation_id=conversation_id,
                    event_type='ASSIGNED',
                    old_value=str(old_assigned_to) if old_assigned_to else None,
                    new_value=str(target_employee.user_id),
                    details='Automatically routed: SERVICE_CMC.'
                ))

                if old_handling_mode != 'HUMAN':
                    db.session.add(WhatsAppConversationEvent(
                        conversation_id=conversation_id,
                        event_type='MODE_CHANGED',
                        old_value=old_handling_mode or 'AI',
                        new_value='HUMAN',
                        details='Human handoff: SERVICE_CMC.'
                    ))

                db.session.commit()

                if not whatsapp_outbound_enabled():
                    continue

                try:
                    access_token = os.getenv('WHATSAPP_ACCESS_TOKEN')
                    phone_number_id = os.getenv('WHATSAPP_PHONE_NUMBER_ID')
                    api_version = os.getenv('WHATSAPP_GRAPH_API_VERSION')

                    if not all([access_token, phone_number_id, api_version]):
                        continue

                    recipient = ''.join(
                        ch for ch in (service_conversation.phone_e164 or '')
                        if ch.isdigit()
                    )

                    message = (
                        'Your Service / CMC query has been forwarded to our '
                        'concerned team member.\n\n'
                        'Contact Person: Gungun\n'
                        'Contact Number: 7678374322\n\n'
                        'Our team will assist you shortly.'
                    )

                    response = requests.post(
                        f'https://graph.facebook.com/{api_version}/{phone_number_id}/messages',
                        headers={
                            'Authorization': f'Bearer {access_token}',
                            'Content-Type': 'application/json'
                        },
                        json={
                            'messaging_product': 'whatsapp',
                            'to': recipient,
                            'type': 'text',
                            'text': {
                                'preview_url': False,
                                'body': message
                            }
                        },
                        timeout=20
                    )

                    response.raise_for_status()

                except Exception:
                    db.session.rollback()
                    app.logger.exception(
                        'Service / CMC handoff message failed for conversation %s',
                        conversation_id
                    )

            elif selected_option == 'PRODUCT_ENQUIRY':

                product_conversation = db.session.get(
                    WhatsAppConversation,
                    conversation_id
                )

                if not product_conversation:
                    continue

                candidates = User.query.filter(
                    or_(
                        User.full_name.ilike('%Sushmita%'),
                        User.full_name.ilike('%Minakshi%')
                    ),
                    User.role.in_(['COMMERCIALS', 'SALES']),
                    User.is_active == 'YES'
                ).all()

                if not candidates:
                    db.session.add(WhatsAppConversationEvent(
                        conversation_id=conversation_id,
                        event_type='ROUTING_FAILED',
                        old_value=None,
                        new_value='PRODUCT_ENQUIRY',
                        details='No active employee found for Product Enquiry routing.'
                    ))
                    db.session.commit()
                    continue

                workload = []

                for employee in candidates:
                    count = WhatsAppConversation.query.filter_by(
                        assigned_to=employee.user_id,
                        status='OPEN'
                    ).count()

                    workload.append((
                        count,
                        employee.user_id,
                        employee
                    ))

                target_employee = min(
                    workload,
                    key=lambda item: (item[0], item[1])
                )[2]

                old_assigned_to = product_conversation.assigned_to
                old_handling_mode = product_conversation.handling_mode

                product_conversation.assigned_to = target_employee.user_id
                product_conversation.handling_mode = 'HUMAN'

                db.session.add(WhatsAppConversationEvent(
                    conversation_id=conversation_id,
                    event_type='ASSIGNED',
                    old_value=str(old_assigned_to) if old_assigned_to else None,
                    new_value=str(target_employee.user_id),
                    details='Automatically routed: PRODUCT_ENQUIRY.'
                ))

                if old_handling_mode != 'HUMAN':
                    db.session.add(WhatsAppConversationEvent(
                        conversation_id=conversation_id,
                        event_type='MODE_CHANGED',
                        old_value=old_handling_mode or 'AI',
                        new_value='HUMAN',
                        details='Human handoff: PRODUCT_ENQUIRY.'
                    ))

                db.session.commit()

                if not whatsapp_outbound_enabled():
                    continue

                try:
                    access_token = os.getenv('WHATSAPP_ACCESS_TOKEN')
                    phone_number_id = os.getenv('WHATSAPP_PHONE_NUMBER_ID')
                    api_version = os.getenv('WHATSAPP_GRAPH_API_VERSION')

                    if not all([access_token, phone_number_id, api_version]):
                        continue

                    recipient = ''.join(
                        ch for ch in (product_conversation.phone_e164 or '')
                        if ch.isdigit()
                    )

                    employee_name = target_employee.full_name

                    employee_numbers = {
                        'sushmita': '8287868175',
                        'minakshi': '9217604558'
                    }

                    employee_number = next(
                        (
                            number
                            for name, number in employee_numbers.items()
                            if name in employee_name.lower()
                        ),
                        None
                    )

                    message = (
                        'Your Product Enquiry has been forwarded to our '
                        'team.\n\n'
                        f'Contact Person: {employee_name}\n'
                    )

                    if employee_number:
                        message += f'Contact Number: {employee_number}\n'

                    message += '\nOur team will assist you shortly.'

                    response = requests.post(
                        f'https://graph.facebook.com/{api_version}/{phone_number_id}/messages',
                        headers={
                            'Authorization': f'Bearer {access_token}',
                            'Content-Type': 'application/json'
                        },
                        json={
                            'messaging_product': 'whatsapp',
                            'to': recipient,
                            'type': 'text',
                            'text': {
                                'preview_url': False,
                                'body': message
                            }
                        },
                        timeout=20
                    )

                    response.raise_for_status()

                except Exception:
                    db.session.rollback()
                    app.logger.exception(
                        'Product Enquiry handoff message failed for conversation %s',
                        conversation_id
                    )

            elif selected_option == 'HUMAN_REQUEST':

                human_conversation = db.session.get(
                    WhatsAppConversation,
                    conversation_id
                )

                if not human_conversation:
                    continue

                old_handling_mode = human_conversation.handling_mode

                human_conversation.handling_mode = 'HUMAN'

                if old_handling_mode != 'HUMAN':
                    db.session.add(WhatsAppConversationEvent(
                        conversation_id=conversation_id,
                        event_type='MODE_CHANGED',
                        old_value=old_handling_mode or 'AI',
                        new_value='HUMAN',
                        details='Customer requested to talk to an employee through the main menu.'
                    ))

                db.session.commit()

                if not whatsapp_outbound_enabled():
                    continue

                try:
                    access_token = os.getenv('WHATSAPP_ACCESS_TOKEN')
                    phone_number_id = os.getenv('WHATSAPP_PHONE_NUMBER_ID')
                    api_version = os.getenv('WHATSAPP_GRAPH_API_VERSION')

                    if not all([access_token, phone_number_id, api_version]):
                        continue

                    recipient = ''.join(
                        ch for ch in (human_conversation.phone_e164 or '')
                        if ch.isdigit()
                    )

                    message = (
                        'Your request to speak with our team has been received. '
                        'A team member will assist you shortly.'
                    )

                    response = requests.post(
                        f'https://graph.facebook.com/{api_version}/{phone_number_id}/messages',
                        headers={
                            'Authorization': f'Bearer {access_token}',
                            'Content-Type': 'application/json'
                        },
                        json={
                            'messaging_product': 'whatsapp',
                            'to': recipient,
                            'type': 'text',
                            'text': {
                                'preview_url': False,
                                'body': message
                            }
                        },
                        timeout=20
                    )

                    response.raise_for_status()

                except Exception:
                    db.session.rollback()
                    app.logger.exception(
                        'Human handoff confirmation failed for conversation %s',
                        conversation_id
                    )

        # Send support ticket registration acknowledgements.
        for conversation_id, ticket_number in ticket_ack_jobs:

            if not whatsapp_outbound_enabled():
                break

            try:
                access_token = os.getenv('WHATSAPP_ACCESS_TOKEN')
                phone_number_id = os.getenv('WHATSAPP_PHONE_NUMBER_ID')
                api_version = os.getenv('WHATSAPP_GRAPH_API_VERSION')

                if not all([access_token, phone_number_id, api_version]):
                    continue

                ticket_conversation = db.session.get(
                    WhatsAppConversation,
                    conversation_id
                )

                if not ticket_conversation:
                    continue

                recipient = ''.join(
                    ch for ch in (ticket_conversation.phone_e164 or '')
                    if ch.isdigit()
                )

                acknowledgement = (
                    f"Thank you for contacting MeVaChi. "
                    f"Your support ticket {ticket_number} "
                    f"has been registered successfully. "
                    f"Our team will review your concern and get back to you."
                )

                response = requests.post(
                    f'https://graph.facebook.com/{api_version}/{phone_number_id}/messages',
                    headers={
                        'Authorization': f'Bearer {access_token}',
                        'Content-Type': 'application/json'
                    },
                    json={
                        'messaging_product': 'whatsapp',
                        'recipient_type': 'individual',
                        'to': recipient,
                        'type': 'text',
                        'text': {
                            'preview_url': False,
                            'body': acknowledgement
                        }
                    },
                    timeout=20
                )

                response.raise_for_status()
                response_data = response.json()

                outgoing_wa_id = (
                    response_data.get('messages', [{}])[0].get('id')
                )

                if outgoing_wa_id:
                    db.session.add(WhatsAppMessage(
                        conversation_id=conversation_id,
                        wa_message_id=outgoing_wa_id,
                        direction='OUTGOING',
                        sender_type='AI',
                        message_type='TEXT',
                        body=acknowledgement,
                        source='WHATSAPP_AI',
                        delivery_status='SENT',
                        sent_at=datetime.utcnow()
                    ))
                    ticket_conversation.last_message_at = datetime.utcnow()
                    db.session.commit()

            except Exception:
                db.session.rollback()
                app.logger.exception(
                    'Support ticket acknowledgement failed for conversation %s',
                    conversation_id
                )
        # Send feedback responses after incoming messages
        # and feedback updates have been committed.
        for conversation_id, feedback_response in feedback_reply_jobs:
            if not whatsapp_outbound_enabled():
                break
            try:
                access_token = os.getenv('WHATSAPP_ACCESS_TOKEN')
                phone_number_id = os.getenv('WHATSAPP_PHONE_NUMBER_ID')
                api_version = os.getenv('WHATSAPP_GRAPH_API_VERSION')

                if not all([
                    access_token,
                    phone_number_id,
                    api_version
                ]):
                    app.logger.error(
                        'Feedback reply skipped: WhatsApp credentials missing.'
                    )
                    continue

                feedback_conversation = db.session.get(
                    WhatsAppConversation,
                    conversation_id
                )

                if not feedback_conversation:
                    continue

                recipient = ''.join(
                    ch for ch in (feedback_conversation.phone_e164 or '')
                    if ch.isdigit()
                )

                if not recipient:
                    continue

                response = requests.post(
                    f'https://graph.facebook.com/{api_version}/{phone_number_id}/messages',
                    headers={
                        'Authorization': f'Bearer {access_token}',
                        'Content-Type': 'application/json'
                    },
                    json={
                        'messaging_product': 'whatsapp',
                        'recipient_type': 'individual',
                        'to': recipient,
                        'type': 'text',
                        'text': {
                            'preview_url': False,
                            'body': feedback_response
                        }
                    },
                    timeout=20
                )

                response.raise_for_status()
                response_data = response.json()

                outgoing_wa_id = (
                    response_data.get('messages', [{}])[0].get('id')
                )

                if not outgoing_wa_id:
                    raise RuntimeError(
                        'Meta did not return a feedback reply message ID.'
                    )

                db.session.add(WhatsAppMessage(
                    conversation_id=conversation_id,
                    wa_message_id=outgoing_wa_id,
                    direction='OUTGOING',
                    sender_type='AI',
                    message_type='TEXT',
                    body=feedback_response,
                    source='WHATSAPP_FEEDBACK',
                    delivery_status='SENT',
                    sent_at=datetime.utcnow()
                ))

                feedback_conversation.last_message_at = datetime.utcnow()
                db.session.commit()

            except Exception:
                db.session.rollback()
                app.logger.exception(
                    'WhatsApp feedback reply failed for conversation %s',
                    conversation_id
                )
        # Generate and send AI replies only after the incoming message
        # has been safely committed.
        for conversation_id, incoming_message_id, customer_text in ai_reply_jobs:
            try:
                conversation = db.session.get(
                    WhatsAppConversation, conversation_id
                )

                if not conversation or conversation.handling_mode != 'AI':
                    continue

                if not os.getenv('OPENAI_API_KEY'):
                    app.logger.warning(
                        'AI routing skipped: OpenAI API key is not configured.'
                    )
                    continue

                intent = classify_customer_intent(customer_text)
                target_employee = None
                if intent == 'SUPPORT_TICKET':
                    ticket_description = (customer_text or '').strip()

                    if not ticket_description:
                        continue

                    ticket = WhatsAppSupportTicket(
                        ticket_number='PENDING',
                        conversation_id=conversation_id,
                        client_id=conversation.client_id,
                        lead_id=conversation.lead_id,
                        customer_name=conversation.display_name,
                        phone_e164=conversation.phone_e164,
                        category='OTHER',
                        subject=ticket_description[:255],
                        description=ticket_description,
                        priority='MEDIUM',
                        status='OPEN'
                    )

                    db.session.add(ticket)
                    db.session.flush()

                    ticket.ticket_number = (
                        f"WST-{datetime.utcnow():%Y%m%d}-"
                        f"{ticket.ticket_id:06d}"
                    )

                    conversation.handling_mode = 'HUMAN'

                    db.session.add(WhatsAppConversationEvent(
                        conversation_id=conversation_id,
                        event_type='TICKET_CREATED',
                        old_value='AI',
                        new_value='HUMAN',
                        details=f'Support ticket created: {ticket.ticket_number}'
                    ))

                    db.session.commit()
                    if whatsapp_outbound_enabled():
                        access_token = os.getenv('WHATSAPP_ACCESS_TOKEN')
                        phone_number_id = os.getenv('WHATSAPP_PHONE_NUMBER_ID')
                        api_version = os.getenv('WHATSAPP_GRAPH_API_VERSION')

                        if all([access_token, phone_number_id, api_version]):
                            recipient = ''.join(
                                ch for ch in conversation.phone_e164
                                if ch.isdigit()
                            )

                            acknowledgement = (
                                f"Thank you for contacting MeVaChi. "
                                f"Your support ticket {ticket.ticket_number} "
                                f"has been registered successfully. "
                                f"Our team will review your concern and "
                                f"get back to you."
                            )

                            try:
                                response = requests.post(
                                    f'https://graph.facebook.com/'
                                    f'{api_version}/{phone_number_id}/messages',
                                    headers={
                                        'Authorization': f'Bearer {access_token}',
                                        'Content-Type': 'application/json'
                                    },
                                    json={
                                        'messaging_product': 'whatsapp',
                                        'recipient_type': 'individual',
                                        'to': recipient,
                                        'type': 'text',
                                        'text': {
                                            'preview_url': False,
                                            'body': acknowledgement
                                        }
                                    },
                                    timeout=20
                                )

                                response_data = response.json()

                                if response.ok:
                                    outgoing_wa_id = (
                                        response_data.get('messages', [{}])[0].get('id')
                                    )

                                    if outgoing_wa_id:
                                        db.session.add(WhatsAppMessage(
                                            conversation_id=conversation_id,
                                            wa_message_id=outgoing_wa_id,
                                            direction='OUTGOING',
                                            sender_type='AI',
                                            message_type='TEXT',
                                            body=acknowledgement,
                                            source='WHATSAPP_AI',
                                            delivery_status='SENT',
                                            sent_at=datetime.utcnow()
                                        ))
                                        conversation.last_message_at = datetime.utcnow()
                                        db.session.commit()
                                else:
                                    app.logger.error(
                                        'Ticket acknowledgement failed: %s',
                                        response_data
                                    )

                            except requests.RequestException:
                                app.logger.exception(
                                    'Ticket acknowledgement API connection error.'
                                )

                    continue
                if intent == 'SERVICE_CMC':
                    target_employee = User.query.filter(
                        User.full_name.ilike('%Gungun%'),
                        User.role == 'COMMERCIALS',
                        User.is_active == 'YES'
                    ).first()

                elif intent == 'PRODUCT_GENERAL':
                    candidates = User.query.filter(
                        or_(
                            User.full_name.ilike('%Sushmita%'),
                            User.full_name.ilike('%Minakshi%')
                        ),
                        User.role.in_(['COMMERCIALS', 'SALES']),
                        User.is_active == 'YES'
                    ).all()

                    if candidates:
                        workload = []
                        for employee in candidates:
                            count = WhatsAppConversation.query.filter_by(
                                assigned_to=employee.user_id,
                                status='OPEN'
                            ).count()
                            workload.append((count, employee.user_id, employee))

                        target_employee = min(
                            workload, key=lambda item: (item[0], item[1])
                        )[2]

                if intent == 'HUMAN_REQUEST':
                    conversation.handling_mode = 'HUMAN'
                    db.session.add(WhatsAppConversationEvent(
                        conversation_id=conversation_id,
                        event_type='MODE_CHANGED',
                        old_value='AI',
                        new_value='HUMAN',
                        details='Customer requested a human agent.'
                    ))
                    db.session.commit()
                    continue

                if intent in ('SERVICE_CMC', 'PRODUCT_GENERAL'):
                    if target_employee:
                        old_assignee = conversation.assigned_to
                        conversation.assigned_to = target_employee.user_id
                        conversation.handling_mode = 'HUMAN'

                        db.session.add(WhatsAppConversationEvent(
                            conversation_id=conversation_id,
                            event_type='ASSIGNED',
                            old_value=str(old_assignee or ''),
                            new_value=str(target_employee.user_id),
                            details=f'Automatically routed: {intent}.'
                        ))
                        db.session.add(WhatsAppConversationEvent(
                            conversation_id=conversation_id,
                            event_type='MODE_CHANGED',
                            old_value='AI',
                            new_value='HUMAN',
                            details=f'Human handoff: {intent}.'
                        ))
                        db.session.commit()
                        continue

                    app.logger.warning(
                        'No active routing employee found for %s',
                        intent
                    )

                    conversation.handling_mode = 'HUMAN'

                    db.session.add(WhatsAppConversationEvent(
                        conversation_id=conversation_id,
                        event_type='ROUTING_FAILED',
                        old_value='AI',
                        new_value='HUMAN',
                        details=f'No active employee available for {intent}.'
                    ))

                    db.session.commit()
                    continue

                if not whatsapp_outbound_enabled():
                    continue

                access_token = os.getenv('WHATSAPP_ACCESS_TOKEN')
                phone_number_id = os.getenv('WHATSAPP_PHONE_NUMBER_ID')
                api_version = os.getenv('WHATSAPP_GRAPH_API_VERSION')

                if not all([access_token, phone_number_id, api_version]):
                    app.logger.warning(
                        'AI reply skipped: WhatsApp credentials are missing.'
                    )
                    continue

                previous_messages = (
                    WhatsAppMessage.query
                    .filter(
                        WhatsAppMessage.conversation_id == conversation_id,
                        WhatsAppMessage.message_id != incoming_message_id,
                        WhatsAppMessage.body.isnot(None)
                    )
                    .order_by(WhatsAppMessage.created_at.desc())
                    .limit(10)
                    .all()
                )

                history = []
                for item in reversed(previous_messages):
                    history.append({
                        'role': (
                            'user' if item.direction == 'INCOMING'
                            else 'assistant'
                        ),
                        'content': item.body
                    })

                ai_text = generate_ai_reply(
                    customer_text,
                    conversation_history=history
                )

                # Check mode again immediately before sending.
                db.session.refresh(conversation)
                if conversation.handling_mode != 'AI':
                    continue

                recipient = ''.join(
                    ch for ch in conversation.phone_e164
                    if ch.isdigit()
                )

                api_url = (
                    f'https://graph.facebook.com/'
                    f'{api_version}/{phone_number_id}/messages'
                )

                response = requests.post(
                    api_url,
                    headers={
                        'Authorization': f'Bearer {access_token}',
                        'Content-Type': 'application/json'
                    },
                    json={
                        'messaging_product': 'whatsapp',
                        'recipient_type': 'individual',
                        'to': recipient,
                        'type': 'text',
                        'text': {
                            'preview_url': False,
                            'body': ai_text
                        }
                    },
                    timeout=30
                )

                response.raise_for_status()
                response_data = response.json()
                outgoing_wa_id = (
                    response_data.get('messages', [{}])[0].get('id')
                )

                if not outgoing_wa_id:
                    raise RuntimeError(
                        'Meta did not return an AI message ID.'
                    )

                db.session.add(WhatsAppMessage(
                    conversation_id=conversation_id,
                    wa_message_id=outgoing_wa_id,
                    direction='OUTGOING',
                    sender_type='AI',
                    message_type='TEXT',
                    body=ai_text,
                    source='WHATSAPP_AI',
                    delivery_status='SENT',
                    sent_at=datetime.utcnow()
                ))

                conversation.last_message_at = datetime.utcnow()
                db.session.commit()

            except Exception:
                db.session.rollback()
                app.logger.exception(
                    'WhatsApp AI reply failed for conversation %s',
                    conversation_id
                )

        return jsonify({'status': 'received'}), 200

    except Exception:
        db.session.rollback()
        app.logger.exception('WhatsApp webhook processing failed.')
        return jsonify({'error': 'Webhook processing failed'}), 500

@app.route('/product-media')
def product_media_library():

    user_id = session.get('user_id')

    if not user_id:
        return redirect(url_for('login'))

    active_user = User.query.filter_by(
        user_id=user_id,
        is_active='YES'
    ).first()

    if not active_user:
        session.clear()
        return redirect(url_for('login'))

    search = request.args.get('search', '').strip()
    category = request.args.get('category', '').strip()

    # IDs that already have a newer version.
    previous_versions = db.session.query(
        ProductMedia.previous_version_id
    ).filter(
        ProductMedia.previous_version_id.isnot(None)
    ).subquery()

    query = ProductMedia.query.filter(
        ProductMedia.is_active.is_(True),
        ~ProductMedia.media_id.in_(
            db.session.query(
                previous_versions.c.previous_version_id
            )
        )
    )

    if search:
        query = query.filter(
            or_(
                ProductMedia.product_name.ilike(f'%{search}%'),
                ProductMedia.original_filename.ilike(f'%{search}%'),
                ProductMedia.description.ilike(f'%{search}%')
            )
        )

    if category:
        query = query.filter(
            ProductMedia.category == category
        )

    media_items = query.order_by(
        ProductMedia.uploaded_at.desc()
    ).all()

    categories = [
        row[0]
        for row in db.session.query(
            ProductMedia.category
        ).filter(
            ProductMedia.category.isnot(None),
            ProductMedia.category != '',
            ProductMedia.is_active.is_(True)
        ).distinct().order_by(
            ProductMedia.category
        ).all()
    ]

    can_upload = has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    )

    can_archive = has_access('ADMIN')

    return render_template(
        'product_media.html',
        media_items=media_items,
        categories=categories,
        search=search,
        selected_category=category,
        can_upload=can_upload,
        can_archive=can_archive
    )

@app.route(
    '/product-media/upload',
    methods=['POST']
)
def upload_product_media():

    user_id = session.get('user_id')

    if not user_id:
        return redirect(url_for('login'))

    active_user = User.query.filter_by(
        user_id=user_id,
        is_active='YES'
    ).first()

    if not active_user:
        session.clear()
        return redirect(url_for('login'))
    if not validate_csrf_token():
        flash('Security validation failed. Please try again.')
        return redirect(url_for('product_media_library'))

    if not has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    ):
        flash('You do not have permission to upload media.')
        return redirect(url_for('product_media_library'))

    product_name = request.form.get(
        'product_name', ''
    ).strip()

    category = request.form.get(
        'category', ''
    ).strip()

    description = request.form.get(
        'description', ''
    ).strip()

    caption = request.form.get(
        'caption', ''
    ).strip()

    is_technical = (
        request.form.get('is_technical') == 'YES'
    )

    file_storage = request.files.get('media_file')

    if not product_name:
        flash('Product name is required.')
        return redirect(url_for('product_media_library'))

    if len(product_name) > 150:
        flash('Product name cannot exceed 150 characters.')
        return redirect(url_for('product_media_library'))

    if len(category) > 100:
        flash('Category cannot exceed 100 characters.')
        return redirect(url_for('product_media_library'))

    try:
        media_type, extension, file_size = validate_product_media(
            file_storage
        )

        stored_filename = generate_product_media_filename(
            extension
        )

        storage_path = os.path.join(
            app.config['PRODUCT_MEDIA_FOLDER'],
            stored_filename
        )

        file_storage.save(storage_path)

        media = ProductMedia(
            product_name=product_name,
            category=category or None,
            media_type=media_type,
            original_filename=secure_filename(
                file_storage.filename
            ),
            stored_filename=stored_filename,
            description=description or None,
            caption=caption or None,
            version_number=1,
            is_technical=is_technical,
            is_active=True,
            uploaded_by=active_user.user_id
        )

        db.session.add(media)
        db.session.commit()

        flash('Product media uploaded successfully.')

    except ValueError as error:
        flash(str(error))

    except Exception:
        db.session.rollback()

        if 'storage_path' in locals() and os.path.exists(storage_path):
            os.remove(storage_path)

        app.logger.exception('Product media upload failed.')
        flash('Upload failed. Please try again.')

    return redirect(url_for('product_media_library'))

@app.route('/product-media/<int:media_id>/preview')
def preview_product_media(media_id):

    user_id = session.get('user_id')

    if not user_id:
        return redirect(url_for('login'))

    active_user = User.query.filter_by(
        user_id=user_id,
        is_active='YES'
    ).first()

    if not active_user:
        session.clear()
        return redirect(url_for('login'))

    media = ProductMedia.query.filter_by(
        media_id=media_id,
        is_active=True
    ).first_or_404()

    stored_filename = os.path.basename(
        media.stored_filename
    )

    file_path = os.path.join(
        app.config['PRODUCT_MEDIA_FOLDER'],
        stored_filename
    )

    if not os.path.isfile(file_path):
        flash('Media file not found.')
        return redirect(url_for('product_media_library'))

    response = send_file(
        file_path,
        as_attachment=False,
        download_name=media.original_filename
    )

    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Content-Security-Policy'] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"

    return response


@app.route('/product-media/<int:media_id>/download')
def download_product_media(media_id):

    user_id = session.get('user_id')

    if not user_id:
        return redirect(url_for('login'))

    active_user = User.query.filter_by(
        user_id=user_id,
        is_active='YES'
    ).first()

    if not active_user:
        session.clear()
        return redirect(url_for('login'))

    media = ProductMedia.query.filter_by(
        media_id=media_id
    ).first_or_404()

    stored_filename = os.path.basename(
        media.stored_filename
    )

    file_path = os.path.join(
        app.config['PRODUCT_MEDIA_FOLDER'],
        stored_filename
    )

    if not os.path.isfile(file_path):
        flash('Media file not found.')
        return redirect(url_for('product_media_library'))

    return send_file(
        file_path,
        as_attachment=True,
        download_name=media.original_filename
    )


@app.route('/product-media/<int:media_id>/history')
def product_media_history(media_id):

    user_id = session.get('user_id')

    if not user_id:
        return redirect(url_for('login'))

    active_user = User.query.filter_by(
        user_id=user_id,
        is_active='YES'
    ).first()

    if not active_user:
        session.clear()
        return redirect(url_for('login'))

    media = ProductMedia.query.filter_by(
        media_id=media_id
    ).first_or_404()

    # Walk backwards to the first version.
    root_media = media

    while root_media.previous_version_id:
        previous = db.session.get(
            ProductMedia,
            root_media.previous_version_id
        )

        if not previous:
            break

        root_media = previous

    # Retrieve all versions belonging to this chain.
    versions = []
    current = root_media
    visited = set()

    while current and current.media_id not in visited:

        visited.add(current.media_id)
        versions.append(current)

        current = ProductMedia.query.filter_by(
            previous_version_id=current.media_id
        ).order_by(
            ProductMedia.version_number.desc()
        ).first()

    versions.sort(
        key=lambda item: item.version_number,
        reverse=True
    )

    uploader_ids = {
        item.uploaded_by for item in versions
    }

    uploaders = {
        user.user_id: (
            user.full_name or user.username
        )
        for user in User.query.filter(
            User.user_id.in_(uploader_ids)
        ).all()
    }

    return render_template(
        'product_media_history.html',
        media=media,
        versions=versions,
        uploaders=uploaders
    )

@app.route(
    '/product-media/<int:media_id>/new-version',
    methods=['POST']
)
def upload_product_media_version(media_id):

    user_id = session.get('user_id')

    if not user_id:
        return redirect(url_for('login'))

    active_user = User.query.filter_by(
        user_id=user_id,
        is_active='YES'
    ).first()

    if not active_user:
        session.clear()
        return redirect(url_for('login'))
    if not validate_csrf_token():
        flash('Security validation failed. Please try again.')
        return redirect(url_for('product_media_library'))
    if not has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    ):
        flash('You do not have permission to upload versions.')
        return redirect(url_for('product_media_library'))

    previous = ProductMedia.query.filter_by(
        media_id=media_id,
        is_active=True
    ).first_or_404()

    file_storage = request.files.get('media_file')

    try:
        media_type, extension, file_size = validate_product_media(
            file_storage
        )

        stored_filename = generate_product_media_filename(
            extension
        )

        storage_path = os.path.join(
            app.config['PRODUCT_MEDIA_FOLDER'],
            stored_filename
        )

        file_storage.save(storage_path)

        new_version = ProductMedia(
            product_name=previous.product_name,
            category=previous.category,
            media_type=media_type,
            original_filename=secure_filename(
                file_storage.filename
            ),
            stored_filename=stored_filename,
            description=previous.description,
            caption=previous.caption,
            version_number=previous.version_number + 1,
            previous_version_id=previous.media_id,
            is_technical=previous.is_technical,
            is_active=True,
            uploaded_by=active_user.user_id
        )

        db.session.add(new_version)
        db.session.commit()

        flash(
            f'New version V{new_version.version_number} uploaded successfully.'
        )

    except ValueError as error:
        flash(str(error))

    except Exception:
        db.session.rollback()

        if 'storage_path' in locals() and os.path.exists(storage_path):
            os.remove(storage_path)

        app.logger.exception(
            'Product media version upload failed.'
        )

        flash('Version upload failed. Please try again.')

    return redirect(
        url_for(
            'product_media_history',
            media_id=media_id
        )
    )

@app.route(
    '/product-media/<int:media_id>/archive',
    methods=['POST']
)
def archive_product_media(media_id):

    user_id = session.get('user_id')

    if not user_id:
        return redirect(url_for('login'))

    active_user = User.query.filter_by(
        user_id=user_id,
        is_active='YES'
    ).first()

    if not active_user:
        session.clear()
        return redirect(url_for('login'))
    if not validate_csrf_token():
        flash('Security validation failed. Please try again.')
        return redirect(url_for('product_media_library'))
    if not has_access('ADMIN'):
        flash('Only Admin can archive product media.')
        return redirect(url_for('product_media_library'))

    media = ProductMedia.query.filter_by(
        media_id=media_id,
        is_active=True
    ).first_or_404()

    # Find the first version in this version chain.
    root_media = media

    while root_media.previous_version_id:

        previous = db.session.get(
            ProductMedia,
            root_media.previous_version_id
        )

        if not previous:
            break

        root_media = previous

    # Collect every version belonging to this chain.
    versions_to_archive = [root_media]
    visited = {root_media.media_id}
    index = 0

    while index < len(versions_to_archive):

        current = versions_to_archive[index]
        index += 1

        children = ProductMedia.query.filter_by(
            previous_version_id=current.media_id
        ).all()

        for child in children:

            if child.media_id not in visited:

                visited.add(child.media_id)
                versions_to_archive.append(child)

    # Archive every version without deleting its file.
    archive_time = datetime.utcnow()

    for version in versions_to_archive:

        version.is_active = False
        version.archived_at = archive_time
        version.archived_by = active_user.user_id

    try:

        db.session.commit()

        flash('Product media and its version history archived successfully.')

    except Exception:

        db.session.rollback()

        app.logger.exception(
            'Product media archive failed.'
        )

        flash('Unable to archive product media.')

    return redirect(url_for('product_media_library'))

@app.route('/manage-users')
def manage_users():
    if session.get('role') != 'ADMIN':

        return redirect(
            url_for('dashboard')
        )
    if session.get('role') != 'ADMIN':

        return redirect(
            url_for('dashboard')
        )

    users = User.query.order_by(
        User.user_id.asc()
    ).all()

    return render_template(

        'manage_users.html',

        users=users

    )

@app.route(
    '/add-user',
    methods=['GET', 'POST']
)
def add_user():
    if session.get('role') != 'ADMIN':

        return redirect(
            url_for('dashboard')
        )
    if request.method == 'POST':

        username = request.form.get(
            'username'
        ).strip()

        existing_user = User.query.filter_by(

            username=username

        ).first()

        if existing_user:

            flash(
                'Username already exists.'
            )

            return redirect(
                url_for(
                    'add_user'
                )
            )
        user = User(

            username=username,

            password=generate_password_hash(

                request.form.get(
                'password'
                )

            ),

            role=request.form.get(
                'role'
            ),

            full_name=request.form.get(
                'full_name'
            ),

            email=request.form.get(
                'email'
            ),

            is_active='YES',

            must_change_password='YES'

        )

        db.session.add(
            user
        )
        db.session.flush()
        log_activity(

            'USER',

            user.user_id,

            'CREATED'
        )

        db.session.commit()

        return redirect(
            url_for(
                'manage_users'
            )
        )

    return render_template(
        'add_user.html'
    )

@app.route(
    '/edit-user/<int:user_id>',
    methods=['GET', 'POST']
)
def edit_user(user_id):
    if session.get('role') != 'ADMIN':

        return redirect(
            url_for('dashboard')
        )
    if session.get('role') != 'ADMIN':

        return redirect(
            url_for('dashboard')
        )

    user = User.query.get_or_404(
        user_id
    )

    if request.method == 'POST':

        user.full_name = request.form.get(
            'full_name'
        )

        user.email = request.form.get(
            'email'
        )

        user.role = request.form.get(
            'role'
        )

        user.is_active = request.form.get(
            'is_active'
        )
        db.session.flush()
        log_activity(

            'USER',

            user.user_id,

            'UPDATED'
        )

        db.session.commit()

        return redirect(
            url_for(
                'manage_users'
            )
        )

    return render_template(

        'edit_user.html',

        user=user

    )

@app.route(
    '/change-password',
    methods=['GET', 'POST']
)
def change_password():

    if 'user_id' not in session:

        return redirect(
            url_for('login')
        )

    user = User.query.get(
        session['user_id']
    )

    if request.method == 'POST':

        new_password = request.form.get(
            'new_password'
        )

        confirm_password = request.form.get(
            'confirm_password'
        )

        if new_password != confirm_password:

            flash(
                'Passwords do not match.'
            )

            return redirect(
                url_for(
                    'change_password'
                )
            )

        user.password = generate_password_hash(
            new_password
        )

        user.must_change_password = 'NO'

        db.session.commit()

        flash(
            'Password changed successfully.'
        )

        return redirect(
            url_for(
                'dashboard'
            )
        )

    return render_template(
        'change_password.html'
    )

@app.route(
    '/reset-password/<int:user_id>'
)
def reset_password(user_id):

    if session.get('role') != 'ADMIN':

        return redirect(
            url_for('dashboard')
        )

    user = User.query.get_or_404(
        user_id
    )

    temp_password = 'Temp@123'

    user.password = generate_password_hash(
        temp_password
    )

    user.must_change_password = 'YES'

    db.session.flush()

    log_activity(

        'USER',

        user.user_id,

        'PASSWORD RESET',

        f'Password reset for {user.username}'

    )

    db.session.commit()

    flash(

        f'Temporary Password: {temp_password}'

    )

    return redirect(
        url_for(
            'manage_users'
        )
    )

def can_access_archived_record(source_module, record):

    if can_access_record(record.record_owner):
        return True

    if source_module in ('LEAD', 'MEETING'):

        shared = RecordSharing.query.filter_by(
            module_name=source_module,
            record_id=(
                record.lead_id
                if source_module == 'LEAD'
                else record.meeting_id
            ),
            cohost_username=session.get('username')
        ).first()

        return shared is not None

    return False


def get_archive_records(archive_type):

    archive_rows = RecordArchive.query.filter_by(
        archive_type=archive_type
    ).order_by(
        RecordArchive.archived_at.desc()
    ).all()

    if archive_type == 'INSTALLED':

        records = {
            'LEAD': []
        }

    else:

        records = {
            'LEAD': [],
            'MEETING': [],
            'PROPOSAL': []
        }

    for archive in archive_rows:

        if (
            archive_type == 'INSTALLED'
            and archive.source_module != 'LEAD'
        ):
            continue

        if archive.source_module == 'LEAD':

            record = Lead.query.get(
                archive.source_record_id
            )

        elif archive.source_module == 'MEETING':

            record = Meeting.query.get(
                archive.source_record_id
            )

        elif archive.source_module == 'PROPOSAL':

            record = Proposal.query.get(
                archive.source_record_id
            )

        else:
            continue

        if record and can_access_archived_record(
            archive.source_module,
            record
        ):

            records[archive.source_module].append(
                {
                    'archive': archive,
                    'record': record
                }
            )

    return records


@app.route('/never-picks')
def never_picks():

    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):
        return redirect(url_for('dashboard'))

    records = get_archive_records(
        'NEVER_PICKS'
    )

    return render_template(
        'record_archives.html',
        archive_type='NEVER_PICKS',
        records=records
    )

@app.route('/discarded')
def discarded():

    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):
        return redirect(url_for('dashboard'))

    records = get_archive_records(
        'DISCARDED'
    )

    return render_template(
        'record_archives.html',
        archive_type='DISCARDED',
        records=records
    )

@app.route('/installed')
def installed():

    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):
        return redirect(url_for('dashboard'))

    records = get_archive_records(
        'INSTALLED'
    )

    return render_template(
        'record_archives.html',
        archive_type='INSTALLED',
        records=records
    )

@app.route('/archived')
def archived():

    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):
        return redirect(url_for('dashboard'))

    return render_template(
        'archived.html'
    )

@app.route('/whatsapp-automation')
def whatsapp_automation():

    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):
        return redirect(url_for('dashboard'))

    return render_template(
        'whatsapp_automation.html'
    )
@app.route(
    '/archive-record/<source_module>/<int:record_id>',
    methods=['POST']
)
def archive_record_action(source_module, record_id):

    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):
        return redirect(url_for('dashboard'))

    source_module = source_module.upper()

    archive_type = request.form.get(
        'archive_type',
        ''
    ).upper()

    if archive_type not in (
        'NEVER_PICKS',
        'DISCARDED'
    ):
        flash('Invalid archive destination.', 'danger')
        return redirect(url_for('dashboard'))

    discard_reason = request.form.get(
        'discard_reason',
        ''
    ).strip()


    models = {
        'LEAD': Lead,
        'MEETING': Meeting,
        'PROPOSAL': Proposal
    }

    model = models.get(source_module)

    if not model:
        flash('Invalid record module.', 'danger')
        return redirect(url_for('dashboard'))

    record = model.query.get_or_404(record_id)

    assigned_access = (

        source_module == 'LEAD'
        and (
            record.lead_incharge == session.get('username')
            or record.sales_executive == session.get('username')
        )

    ) or (

        source_module == 'PROPOSAL'
        and (
            record.proposal_incharge == session.get('username')
            or record.sales_executive == session.get('username')
        )

    )

    if not (

        can_access_archived_record(
            source_module,
            record
        )

        or assigned_access

    ):
        flash('You do not have permission to move this record.', 'danger')
        return redirect(url_for('dashboard'))

    try:

        archive_record(
            source_module,
            record_id,
            archive_type,
            discard_reason=discard_reason
        )

        db.session.commit()

        flash(
            'Record moved successfully.',
            'success'
        )

    except Exception as error:

        db.session.rollback()

        flash(
            f'Unable to archive record: {error}',
            'danger'
        )

    return redirect(
        request.referrer or url_for('dashboard')
    )

@app.route(
    '/restore-never-pick/<source_module>/<int:record_id>',
    methods=['POST']
)
def restore_never_pick(source_module, record_id):

    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):
        return redirect(url_for('dashboard'))

    source_module = source_module.upper()

    archive = RecordArchive.query.filter_by(
        source_module=source_module,
        source_record_id=record_id,
        archive_type='NEVER_PICKS'
    ).first_or_404()

    models = {
        'LEAD': Lead,
        'MEETING': Meeting,
        'PROPOSAL': Proposal
    }

    model = models.get(source_module)

    if not model:
        flash('Invalid record module.', 'danger')
        return redirect(url_for('never_picks'))

    record = model.query.get_or_404(record_id)

    if not can_access_archived_record(
        source_module,
        record
    ):
        flash('You do not have permission to restore this record.', 'danger')
        return redirect(url_for('never_picks'))

    try:

        db.session.delete(archive)

        db.session.commit()

        flash(
            'Record restored to its original module.',
            'success'
        )

    except Exception as error:

        db.session.rollback()

        flash(
            f'Unable to restore record: {error}',
            'danger'
        )

    return redirect(
        url_for('never_picks')
    )

def create_proposal_from_lead(lead, form_data):

    proposal_shared_by = form_data.get(
        'proposal_shared_by',
        ''
    ).strip()

    date_of_last_followup = form_data.get(
        'date_of_last_followup',
        ''
    ).strip()

    next_to_call = form_data.get(
        'proposal_next_to_call',
        ''
    ).strip()

    if not proposal_shared_by:

        raise ValueError(
            'Proposal Shared By is required.'
        )
    valid_shared_by = User.query.filter(
        User.username == proposal_shared_by,
        User.role.in_(['ADMIN', 'SALES', 'COMMERCIALS']),
        User.is_active == 'YES'
    ).first()

    if not valid_shared_by:

        raise ValueError(
            'Please select a valid Proposal Shared By.'
        )
    if not date_of_last_followup:

        raise ValueError(
            'Date Of Last Followup is required.'
        )

    if not next_to_call:

        raise ValueError(
            'Next To Call is required.'
        )

    date_of_last_followup = datetime.strptime(
        date_of_last_followup,
        '%Y-%m-%d'
    ).date()

    next_to_call = datetime.strptime(
        next_to_call,
        '%Y-%m-%d'
    ).date()

    proposal = Proposal(

        meeting_id=None,

        drawing_id=None,

        reference_no=None,

        name=lead.name,
        company_name=lead.company_name,
        phone_no_client=lead.phone,

        source=lead.reference,

        reference_source_details=lead.reference,

        site_address=lead.location,

        remarks=lead.recent,

        next_action=lead.next_action,

        proposal_shared_by=proposal_shared_by,
        proposal_incharge=lead.lead_incharge,

        sales_executive=lead.sales_executive,
        date_of_last_followup=date_of_last_followup,

        next_to_call=next_to_call,

        record_owner=session['username']

    )

    db.session.add(
        proposal
    )

    db.session.flush()

    log_activity(

        'PROPOSAL',

        proposal.proposal_id,

        'CREATED'

    )

    return proposal

@app.route('/add-lead',
           methods=['GET','POST'])
def add_lead():

    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):

        return redirect(
            url_for('dashboard')
        )

    if request.method == 'POST':

        incharge_users, sales_users = get_lead_assignment_users()
        shared_by_users = get_proposal_shared_by_users()
        valid_shared_by_users = {
            user.username for user in shared_by_users
        }
        valid_incharges = {
            user.username for user in incharge_users
        }

        valid_sales_users = {
            user.username for user in sales_users
        }

        lead_incharge = request.form.get(
            'lead_incharge', ''
        ).strip()

        sales_executive = request.form.get(
            'sales_executive', ''
        ).strip()

        if not lead_incharge or lead_incharge not in valid_incharges:
            flash('Please select a valid Lead Incharge.')
            return redirect(url_for('add_lead'))

        if (
            not sales_executive
            or (
                sales_executive not in valid_sales_users
                and sales_executive not in (
                    'Chirag',
                    'Not Decided Yet'
                )
            )
        ):
            flash('Please select a valid Sales Executive.')
            return redirect(url_for('add_lead'))
        name = request.form['name']
        company_name = request.form.get('company_name') or None
        reference = request.form['reference']
        location = request.form['location']
        phone = request.form['phone']
        responses = request.form['responses']
        date_of_1st_followup = (
            datetime.strptime(
                request.form.get(
                    'date_of_1st_followup'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'date_of_1st_followup'
            )
            else None
        )

        next_to_call = (
            datetime.strptime(
                request.form.get(
                    'next_to_call'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'next_to_call'
            )
            else None
        )

        next_action = request.form.get(
            'next_action'
        )
        recent_text = request.form.get(
            'recent',
            ''
        ).strip()

        recent = (
            f"[{datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%d-%b-%y %I:%M %p')}] {recent_text}"
            if recent_text
            else None
        )

        lead = Lead(
            name=name,
            company_name=company_name,
            reference=reference,
            location=location,
            phone=phone,
            lead_incharge=lead_incharge,
            sales_executive=sales_executive,
            responses=responses,
            date_of_1st_followup=date_of_1st_followup,
            next_to_call=next_to_call,
            next_action=next_action,
            recent=recent,
            status=request.form.get('status') or None,
            record_owner=session[
                'username'
            ]
        )
        db.session.add(lead)
        db.session.flush()
        cohost = request.form.get("cohost")

        if cohost:

            sharing = RecordSharing(

                module_name="LEAD",

                record_id=lead.lead_id,

                host_username=session["username"],

                cohost_username=cohost

            )

            db.session.add(sharing)

        selected_status = request.form.get(
            'status',
            ''
        ).strip()

        try:

            allowed_statuses = {
                '',
                'Proposal Sent',
                'Advance Received',
                'Not Interested',
                'Never Picks',
                'Discarded',
                'Installed'
            }

            if selected_status not in allowed_statuses:

                raise ValueError(
                    'Invalid Lead status selected.'
                )
            discard_reason = request.form.get(
                'discard_reason',
                ''
            ).strip()

            if selected_status in (
                'Proposal Sent',
                'Advance Received'
            ):

                create_proposal_from_lead(
                    lead,
                    request.form
                )

            elif selected_status == 'Never Picks':

                archive_record(
                    'LEAD',
                    lead.lead_id,
                    'NEVER_PICKS'
                )
            elif selected_status == 'Installed':

                archive_record(
                    'LEAD',
                    lead.lead_id,
                    'INSTALLED'
                )
            elif selected_status in (
                'Not Interested',
                'Discarded'
            ):

                archive_record(
                    'LEAD',
                    lead.lead_id,
                    'DISCARDED',
                    discard_reason=discard_reason
                )

        except Exception as error:

            db.session.rollback()

            flash(
                str(error)
            )

            return redirect(
                url_for('add_lead')
            )

        log_activity(

            'LEAD',

            lead.lead_id,

            'CREATED'

        )
        db.session.commit()
        return redirect(url_for('add_lead'))
    search = request.args.get(
        'search'
    )

    if session.get('role') == 'SALES':

        shared_ids = [

            s.record_id

            for s in RecordSharing.query.filter_by(

                module_name="LEAD",

                cohost_username=session["username"]

            ).all()

        ]

        base_query = Lead.query.filter(

            or_(

                Lead.record_owner == session["username"],

                Lead.sales_executive == session["username"],

                Lead.lead_id.in_(shared_ids)

            )

        )

    elif session.get('role') == 'COMMERCIALS':

        commercial_users = User.query.filter_by(

            role='COMMERCIALS'

        ).all()

        usernames = [

            u.username

            for u in commercial_users

        ]

        shared_ids = [

            s.record_id

            for s in RecordSharing.query.filter_by(

                module_name="LEAD",

                cohost_username=session["username"]

            ).all()

        ]

        base_query = Lead.query.filter(

            or_(

                Lead.record_owner.in_(usernames),

                Lead.lead_incharge == session["username"],

                Lead.lead_id.in_(shared_ids)

            )

        )

    else:

        base_query = Lead.query
    base_query = base_query.filter(
        ~Lead.lead_id.in_(
            db.session.query(
                RecordArchive.source_record_id
            ).filter_by(
                source_module='LEAD'
            )
        )
    )
    base_query = base_query.filter(
        or_(
            Lead.status.is_(None),
            ~Lead.status.in_([
                'Proposal Sent',
                'Advance Received'
            ])
        )
    )
    base_query = apply_export_filters(

        query=base_query,

        model=Lead,

        request=request,

        date_field="next_to_call",

        search_fields=[

            "name",

            "reference",

            "location",

            "phone",

            "responses",

            "recent"

        ]

    )
    lead_incharge = request.args.get(
        'lead_incharge',
        ''
    ).strip()

    if lead_incharge:

        base_query = base_query.filter(
            Lead.lead_incharge.ilike(
                f'%{lead_incharge}%'
            )
        )
    all_leads = base_query.all()

    owners = User.query.order_by(
        User.full_name
    ).all()
    incharge_users, sales_users = get_lead_assignment_users()
    shared_by_users = get_proposal_shared_by_users()

    return render_template(

        'add_lead.html',

        leads=all_leads,

        owners=owners,
        incharge_users=incharge_users,
        sales_users=sales_users,
        shared_by_users=shared_by_users,
        admin_view=(
            session.get('role')
            == 'ADMIN'
        ),

        page_view='commercial',

        clear_route='add_lead'

    )

@app.route('/lead/<int:lead_id>')
def lead_details(lead_id):

    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )

    lead = Lead.query.get_or_404(
        lead_id
    )

    shared = RecordSharing.query.filter_by(

        module_name="LEAD",

        record_id=lead.lead_id,

        cohost_username=session["username"]

    ).first()

    if not (

        can_view_record(lead.record_owner)

        or

        shared

        or

        lead.lead_incharge == session.get('username')

        or

        lead.sales_executive == session.get('username')

    ):

        return redirect(

            url_for("dashboard")

        )


    return render_template(
        'lead_details.html',
        lead=lead
    )

@app.route(
    '/edit-lead/<int:lead_id>',
    methods=['GET','POST']
)
def edit_lead(lead_id):
    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):

        return redirect(
            url_for('dashboard')
        )
    lead = Lead.query.get_or_404(
        lead_id
    )
    shared = RecordSharing.query.filter_by(

        module_name="LEAD",

        record_id=lead.lead_id,

        cohost_username=session["username"]

    ).first()


    role = session.get('role')
    username = session.get('username')

    if role == 'ADMIN':
        pass

    elif role == 'COMMERCIALS':
        if not can_access_record(lead.record_owner):
            return redirect(url_for('dashboard'))

    elif role == 'SALES':
        if not (
            lead.record_owner == username
            or lead.sales_executive == username
        ):
            return redirect(url_for('dashboard'))

    else:
        return redirect(url_for('dashboard'))


    if request.method == 'POST':
        incharge_users, sales_users = get_lead_assignment_users()
        shared_by_users = get_proposal_shared_by_users()
        valid_shared_by_users = {
            user.username for user in shared_by_users
        }
        valid_incharges = {
            user.username for user in incharge_users
        }

        valid_sales_users = {
            user.username for user in sales_users
        }

        lead_incharge = request.form.get(
            'lead_incharge', ''
        ).strip()

        sales_executive = request.form.get(
            'sales_executive', ''
        ).strip()

        if not lead_incharge or lead_incharge not in valid_incharges:
            flash('Please select a valid Lead Incharge.')
            return redirect(
                url_for('edit_lead', lead_id=lead_id)
            )

        if (
            not sales_executive
            or (
                sales_executive not in valid_sales_users
                and sales_executive not in (
                    'Chirag',
                    'Not Decided Yet'
                )
            )
        ):
            flash('Please select a valid Sales Executive.')
            return redirect(
                url_for('edit_lead', lead_id=lead_id)
            )
        lead.name = request.form.get(
            'name'
        )
        lead.company_name = request.form.get(
            'company_name'
        ) or None
        lead.reference = request.form.get(
            'reference'
        )

        lead.location = request.form.get(
            'location'
        )

        lead.phone = request.form.get(
            'phone'
        )

        lead.lead_incharge = lead_incharge

        lead.sales_executive = sales_executive

        lead.responses = request.form.get(
            'responses'
        )


        new_recent = request.form.get(
            'new_recent',
            ''
        ).strip()

        if new_recent:
            timestamp = datetime.now(
                ZoneInfo('Asia/Kolkata')
            ).strftime('%d-%b-%y %I:%M %p')

            timestamped_remark = (
                f"[{timestamp}] {new_recent}"
            )

            lead.recent = (
                f"{lead.recent.rstrip()}\n{timestamped_remark}"
                if lead.recent and lead.recent.strip()
                else timestamped_remark
            )
        selected_status = request.form.get(
            'status',
            ''
        ).strip()
        lead.date_of_1st_followup = (
            datetime.strptime(
                request.form.get(
                    'date_of_1st_followup'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'date_of_1st_followup'
            )
            else None
        )

        lead.next_to_call = (
            datetime.strptime(
                request.form.get(
                    'next_to_call'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'next_to_call'
            )
            else None
        )

        lead.next_action = request.form.get(
            'next_action'
        )

        previous_status = lead.status

        lead.status = selected_status or None

        try:

            allowed_statuses = {
                '',
                'Proposal Sent',
                'Advance Received',
                'Not Interested',
                'Never Picks',
                'Discarded',
                'Installed'
            }

            if selected_status not in allowed_statuses:

                raise ValueError(
                    'Invalid Lead status selected.'
                )
            discard_reason = request.form.get(
                'discard_reason',
                ''
            ).strip()

            if (
                selected_status in (
                    'Proposal Sent',
                    'Advance Received'
                )
                and previous_status not in (
                    'Proposal Sent',
                    'Advance Received'
                )
            ):

                create_proposal_from_lead(
                    lead,
                    request.form
                )

            elif selected_status == 'Never Picks':

                archive_record(
                    'LEAD',
                    lead.lead_id,
                    'NEVER_PICKS'
                )

            elif selected_status == 'Installed':

                archive_record(
                    'LEAD',
                    lead.lead_id,
                    'INSTALLED'
                )

            elif selected_status in (
                'Not Interested',
                'Discarded'
            ):

                archive_record(
                    'LEAD',
                    lead.lead_id,
                    'DISCARDED',
                    discard_reason=discard_reason
                )

            db.session.flush()

            log_activity(

                'LEAD',

                lead.lead_id,

                'UPDATED'

            )

            cohost = request.form.get("cohost")

            RecordSharing.query.filter_by(
                module_name="LEAD",
                record_id=lead.lead_id
            ).delete()

            if cohost:

                db.session.add(
                    RecordSharing(
                        module_name="LEAD",
                        record_id=lead.lead_id,
                        host_username=lead.record_owner,
                        cohost_username=cohost
                    )
                )

            db.session.commit()

        except Exception as error:

            db.session.rollback()

            flash(
                f'Unable to update Lead: {error}'
            )

            return redirect(
                url_for(
                    'edit_lead',
                    lead_id=lead.lead_id
                )
            )

        return redirect(
            url_for(
                'add_lead'
            )
        )

    shared_user = RecordSharing.query.filter_by(
        module_name="LEAD",
        record_id=lead.lead_id
    ).first()
    incharge_users, sales_users = get_lead_assignment_users()
    shared_by_users = get_proposal_shared_by_users()
    return render_template(
        'edit_lead.html',
        lead=lead,
        owners=User.query.order_by(User.full_name).all(),
        incharge_users=incharge_users,
        sales_users=sales_users,
        shared_by_users=shared_by_users,
        shared_user=shared_user
        )

@app.route(
    '/request-delete-lead/<int:lead_id>',
    methods=['GET', 'POST']
)
def request_delete_lead(lead_id):

    lead = Lead.query.get_or_404(
        lead_id
    )
    role = session.get('role')
    username = session.get('username')

    if role == 'ADMIN':
        pass

    elif role == 'COMMERCIALS':
        if not can_access_record(lead.record_owner):
            return redirect(url_for('dashboard'))

    elif role == 'SALES':
        if not (
            lead.record_owner == username
            or lead.sales_executive == username
        ):
            return redirect(url_for('dashboard'))

    else:
        return redirect(url_for('dashboard'))
    # ADMIN -> DELETE DIRECTLY
    if session.get(
        'role'
    ) == 'ADMIN':

        try:

            db.session.delete(
                lead
            )

            db.session.flush()

            log_activity(

                'LEAD',

                lead_id,

                'DELETED'

            )

            db.session.commit()

            flash(

                'Lead deleted successfully.'

            )

        except Exception:

            db.session.rollback()

            flash(

                'Cannot delete this Lead because it is linked with other records.'

            )

        return redirect(

            url_for(
                'add_lead'
            )

        )

    # EMPLOYEE -> DELETE REQUEST
    if request.method == 'POST':

        delete_request = DeleteRequest(

            module_name='LEAD',

            record_id=lead_id,

            requested_by=session[
                'username'
            ],

            reason=request.form.get(
                'reason'
            )

        )

        db.session.add(
            delete_request
        )

        db.session.flush()

        log_activity(

            'LEAD',

            lead_id,

            'DELETE REQUESTED',

            request.form.get(
                'reason'
            )

        )

        db.session.commit()

        flash(
            'Delete request sent.'
        )

        return redirect(

            url_for(
                'add_lead'
            )

        )

    return render_template(

        'delete_request.html',

        module='LEAD',

        record_id=lead_id

    )

@app.route('/delete-lead/<int:lead_id>')
def delete_lead(lead_id):

    if not has_access(
        'ADMIN'
    ):

        return redirect(
            url_for('dashboard')
        )

    lead = Lead.query.get_or_404(
        lead_id
    )

    try:

        db.session.delete(
            lead
        )

        db.session.flush()

        log_activity(

            'LEAD',

            lead_id,

            'DELETED'

        )

        db.session.commit()

        flash(

            'Lead deleted successfully.'

        )

    except Exception:

        db.session.rollback()

        flash(

            'Cannot delete this Lead because it is linked with other records.'

        )

    return redirect(

        url_for(
            'add_lead'
        )

    )

@app.route(
    '/add-meeting',
    methods=['GET', 'POST']
)
def add_meeting():

    if not has_access(

        'ADMIN',

        'COMMERCIALS',

        'SALES'

    ):

        return redirect(

            url_for(
                'dashboard'
            )

        )

    if request.method == 'POST':

        # ===========================
        # COMPANY DETAILS
        # ===========================

        lead_id = (

            int(request.form ["lead_id"])
            if request.form.get("lead_id")
            else None

        )

        source = request.form.get(

            'source'

        )

        reference = request.form.get(

            'reference'

        )

        firm_name = request.form.get(

            'firm_name'

        )

        address = request.form.get(

            'address'

        )

        state = request.form.get(

            'state'

        )

        # ===========================
        # ALL MEETING RECORDS
        # ===========================

        names = request.form.getlist(
            'name[]'
        )

        designations = request.form.getlist(
            'designation[]'
        )

        contact_numbers = request.form.getlist(
            'contact_no[]'
        )

        emails = request.form.getlist(
            'email[]'
        )

# For manually entered meetings (no Lead selected),
# use the company-detail fields as the first meeting record.
        if not names:
            manual_name = request.form.get('name')

            if manual_name:
                names = [manual_name]
                designations = [request.form.get('designation', '')]
                contact_numbers = [request.form.get('contact_no', '')]
                emails = [request.form.get('email', '')]
            else:
                flash('Please enter a meeting participant name.')
                return redirect(url_for('add_meeting'))

        meeting_fixed_bys = request.form.getlist(

            'meeting_fixed_by[]'

        )

        company_info_shareds = request.form.getlist(

            'company_info_shared[]'

        )

        meeting_fixeds = request.form.getlist(

            'meeting_fixed[]'

        )

        meeting_dates = request.form.getlist(

            'date_of_meeting[]'

        )

        meeting_modes = request.form.getlist(

            'mode_of_meeting[]'

        )

        meeting_statuses = request.form.getlist(

            'meeting_status[]'

        )

        meeting_conducted_bys = request.form.getlist(

            'meeting_conducted_by[]'

        )

        floor_plan_shareds = request.form.getlist(

            'floor_plan_shared[]'

        )

        site_visits = request.form.getlist(

            'site_visit[]'

        )

        post_meeting_mails = request.form.getlist(

            'post_meeting_mail[]'

        )

        last_followups = request.form.getlist(

            'date_of_last_followup[]'

        )

        next_calls = request.form.getlist(

            'date_to_call_next[]'

        )

        reschedule_dates = request.form.getlist(

            'reschedule_date[]'

        )

        next_actions = request.form.getlist(
            'next_action[]'
        )

        reasons = request.form.getlist(

            'reason_for_reschedule[]'

        )

        remarks_list = [
            (
                f"[{datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%d-%b-%y %I:%M %p')}] {remark.strip()}"
                if remark and remark.strip()
                else None
            )
            for remark in request.form.getlist('remarks[]')
        ]

        final_remarks_list = [
            (
                f"[{datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%d-%b-%y %I:%M %p')}] {remark.strip()}"
                if remark and remark.strip()
                else None
            )
            for remark in request.form.getlist('final_remarks[]')
        ]

        # ===========================
        # CREATE MASTER MEETING
        # ===========================

        first_meeting_date = None

        if meeting_dates[0]:

            first_meeting_date = datetime.strptime(

                meeting_dates[0],

                '%Y-%m-%d'

            ).date()

        first_last_followup = None

        if last_followups[0]:

            first_last_followup = datetime.strptime(

                last_followups[0],

                '%Y-%m-%d'

            ).date()

        first_next_call = None

        if next_calls[0]:

            first_next_call = datetime.strptime(

                next_calls[0],

                '%Y-%m-%d'

            ).date()

        first_reschedule = None

        if reschedule_dates[0]:

            first_reschedule = datetime.strptime(

                reschedule_dates[0],

                '%Y-%m-%d'

            ).date()

        meeting = Meeting(

            lead_id=lead_id,

            source=source,

            reference=reference,

            firm_name=firm_name,

            address=address,

            state=state,

            name=names[0],

            designation=designations[0],

            contact_no=contact_numbers[0],

            email=emails[0],

            meeting_fixed_by=meeting_fixed_bys[0],

            company_info_shared=company_info_shareds[0],

            meeting_fixed=meeting_fixeds[0],

            date_of_meeting=first_meeting_date,

            mode_of_meeting=meeting_modes[0],

            meeting_status=meeting_statuses[0],

            meeting_conducted_by=meeting_conducted_bys[0],

            floor_plan_shared=floor_plan_shareds[0],

            site_visit=site_visits[0],

            post_meeting_mail=post_meeting_mails[0],

            date_of_last_followup=first_last_followup,

            date_to_call_next=first_next_call,

            next_action=next_actions[0],

            reschedule_date=first_reschedule,

            reason_for_reschedule=reasons[0],

            remarks=remarks_list[0],

            final_remarks=final_remarks_list[0],

            record_owner=session[
                'username'
            ]

        )

        db.session.add(

            meeting

        )

        db.session.flush()

        cohost = request.form.get("cohost")

        if cohost:

            db.session.add(

                RecordSharing(

                    module_name="MEETING",

                    record_id=meeting.meeting_id,

                    host_username=session["username"],

                    cohost_username=cohost

                )

            )
        # ===========================
        # SAVE ADDITIONAL MEETINGS
        # ===========================

        for i in range(

            1,

            len(names)

        ):

            history_meeting_date = None

            if meeting_dates[i]:

                history_meeting_date = datetime.strptime(

                    meeting_dates[i],

                    '%Y-%m-%d'

                ).date()

            history_last_followup = None

            if last_followups[i]:

                history_last_followup = datetime.strptime(

                    last_followups[i],

                    '%Y-%m-%d'

                ).date()

            history_next_call = None

            if next_calls[i]:

                history_next_call = datetime.strptime(

                    next_calls[i],

                    '%Y-%m-%d'

                ).date()

            history_reschedule = None

            if reschedule_dates[i]:

                history_reschedule = datetime.strptime(

                    reschedule_dates[i],

                    '%Y-%m-%d'

                ).date()

            history = MeetingHistory(

                meeting_id=meeting.meeting_id,

                name=names[i],

                designation=designations[i],

                contact_no=contact_numbers[i],

                email=emails[i],

                meeting_fixed_by=meeting_fixed_bys[i],

                company_info_shared=company_info_shareds[i],

                meeting_fixed=meeting_fixeds[i],

                date_of_meeting=history_meeting_date,

                mode_of_meeting=meeting_modes[i],

                meeting_status=meeting_statuses[i],

                meeting_conducted_by=meeting_conducted_bys[i],

                floor_plan_shared=floor_plan_shareds[i],

                site_visit=site_visits[i],

                post_meeting_mail=post_meeting_mails[i],

                date_of_last_followup=history_last_followup,

                date_to_call_next=history_next_call,

                reschedule_date=history_reschedule,

                reason_for_reschedule=reasons[i],

                next_action=next_actions[i],

                remarks=remarks_list[i],

                final_remarks=final_remarks_list[i],

                record_owner=session[
                    'username'
                ]

            )

            db.session.add(

                history

            )

        log_activity(

            'MEETING',

            meeting.meeting_id,

            'CREATED'

        )

        db.session.commit()

        return redirect(

            url_for(

                'add_meeting'

            )

        )
    if session.get(

        'role'

    ) == 'SALES':

        shared_ids = [

            s.record_id

            for s in RecordSharing.query.filter_by(

                module_name="MEETING",

                cohost_username=session["username"]

            ).all()

        ]

        base_query = Meeting.query.filter(

            or_(

                Meeting.record_owner == session["username"],

                Meeting.meeting_id.in_(shared_ids)

            )

        )

    elif session.get(

        'role'

    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(

            role='COMMERCIALS'

        ).all()

        usernames = [

            user.username

            for user in commercial_users

        ]

        shared_ids = [

            s.record_id

            for s in RecordSharing.query.filter_by(

                module_name="MEETING",

                cohost_username=session["username"]

            ).all()

        ]

        base_query = Meeting.query.filter(

            or_(

                Meeting.record_owner.in_(usernames),

                Meeting.meeting_id.in_(shared_ids)

            )

        )

    else:

        base_query = Meeting.query

    base_query = apply_export_filters(

        query=base_query,

        model=Meeting,

        request=request,

        date_field="date_of_meeting",

        status_field="meeting_status",

        search_fields=[

            "firm_name",

            "name",

            "contact_no",

            "reference",

            "source",

            "email"

        ]

    )

    all_meetings = base_query.order_by(

        Meeting.date_of_meeting.desc()

    ).all()
    if session.get(

        'role'

    ) == 'SALES':

        all_leads = Lead.query.filter_by(

            record_owner=session[
                'username'
            ]

        ).all()

    elif session.get(

        'role'

    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(

            role='COMMERCIALS'

        ).all()

        usernames = [

            user.username

            for user in commercial_users

        ]

        all_leads = Lead.query.filter(

            Lead.record_owner.in_(

                usernames

            )

        ).all()

    else:

        all_leads = Lead.query.all()

    archived_lead_ids = {
        row[0]
        for row in db.session.query(
            RecordArchive.source_record_id
        ).filter_by(
            source_module='LEAD'
        ).all()
    }

    all_leads = [
        lead
        for lead in all_leads
        if lead.lead_id not in archived_lead_ids
    ]

    return render_template(

        'add_meeting.html',

        meetings=all_meetings,

        leads=all_leads,

        owners=User.query.order_by(
            User.full_name
        ).all(),

        admin_view=session.get(
            'role'
        ) == 'ADMIN',

        page_view='commercial',

        clear_route='add_meeting'

    )

@app.route('/delete-meeting/<int:meeting_id>')
def delete_meeting(meeting_id):

    if not has_access('ADMIN'):
        return redirect(url_for('dashboard'))

    meeting = Meeting.query.get_or_404(meeting_id)

    try:
        db.session.delete(meeting)

        log_activity(
            'MEETING',
            meeting_id,
            'DELETED'
        )

        db.session.commit()

        flash(
            'Meeting deleted successfully.',
            'success'
        )

    except Exception:

        db.session.rollback()

        flash(
            'Cannot delete this Meeting because it is linked with other records.',
            'danger'
        )

    return redirect(
        url_for('add_meeting')
    )

@app.route(
    '/meeting-history/<int:history_id>'
)
def meeting_history_details(
    history_id
):

    if not has_access(

        'ADMIN',
        'COMMERCIALS',
        'SALES'

    ):

        return redirect(

            url_for(
                'dashboard'
            )

        )

    history = MeetingHistory.query.get_or_404(

        history_id

    )

    meeting = Meeting.query.get_or_404(

        history.meeting_id

    )

    shared = RecordSharing.query.filter_by(

        module_name="MEETING",

        record_id=meeting.meeting_id,

        cohost_username=session["username"]

    ).first()

    if not (

        can_view_record(meeting.record_owner)

        or

        shared

    ):

        return redirect(
            url_for("dashboard")
        )

    return render_template(

        'meeting_history_details.html',

        history=history,

        meeting=meeting

    )

@app.route('/meeting/<int:meeting_id>')
def meeting_details(meeting_id):

    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )

    meeting = Meeting.query.get_or_404(
        meeting_id
    )

    history = MeetingHistory.query.filter_by(

        meeting_id=meeting_id

    ).order_by(

        MeetingHistory.date_of_meeting.desc()

    ).all()

    shared = RecordSharing.query.filter_by(

        module_name="MEETING",

        record_id=meeting.meeting_id,

        cohost_username=session["username"]

    ).first()

    if not (

        can_view_record(meeting.record_owner)

        or

        shared

    ):

        return redirect(
            url_for("dashboard")
        )



    return render_template(

        'meeting_details.html',

        meeting=meeting,

        history=history

    )

@app.route(
    '/edit-meeting/<int:meeting_id>',
    methods=['GET', 'POST']
)
def edit_meeting(

    meeting_id

):

    if not has_access(

        'ADMIN',
        'COMMERCIALS',
        'SALES'

    ):

        return redirect(

            url_for(

                'dashboard'

            )

        )

    meeting = Meeting.query.get_or_404(

        meeting_id

    )

    shared = RecordSharing.query.filter_by(

        module_name="MEETING",

        record_id=meeting.meeting_id,

        cohost_username=session["username"]

    ).first()

    role = session.get('role')
    username = session.get('username')

    if role == 'ADMIN':
        pass

    elif role == 'COMMERCIALS':
        if not can_access_record(meeting.record_owner):
            return redirect(url_for('dashboard'))

    elif role == 'SALES':
        if meeting.record_owner != username:
            return redirect(url_for('dashboard'))

    else:
        return redirect(url_for('dashboard'))

    history = MeetingHistory.query.filter_by(

        meeting_id=meeting_id

    ).order_by(

        MeetingHistory.date_of_meeting.desc()

    ).all()

    history_id = request.args.get(

        'history_id',

        type=int

    )

    editing_record = meeting

    if history_id:

        editing_record = MeetingHistory.query.get_or_404(

            history_id

        )

    if session.get(

        'role'

    ) == 'SALES':

        all_leads = Lead.query.filter_by(

            record_owner=session[
                'username'
            ]

        ).all()

    elif session.get(

        'role'

    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(

            role='COMMERCIALS'

        ).all()

        usernames = [

            user.username

            for user in commercial_users

        ]

        all_leads = Lead.query.filter(

            Lead.record_owner.in_(

                usernames

            )

        ).all()

    else:

        all_leads = Lead.query.all()

    archived_lead_ids = {
        row[0]
        for row in db.session.query(
            RecordArchive.source_record_id
        ).filter_by(
            source_module='LEAD'
        ).all()
    }

    all_leads = [
        lead
        for lead in all_leads
        if (
            lead.lead_id not in archived_lead_ids
            or lead.lead_id == meeting.lead_id
        )
    ]

    if request.method == 'POST':
        action = request.form.get(

            'action'

        )

        delete_history_id = request.form.get(

            'delete_history'

        )

        if action == 'delete_current':

            if session.get(

                'role'

            ) == 'ADMIN':

                db.session.delete(

                    meeting

                )

                log_activity(

                    'MEETING',

                    meeting.meeting_id,

                    'DELETED'

                )

                cohost = request.form.get("cohost")

                RecordSharing.query.filter_by(

                    module_name="MEETING",

                    record_id=meeting.meeting_id

                ).delete()

                if cohost:

                    db.session.add(

                        RecordSharing(

                            module_name="MEETING",

                            record_id=meeting.meeting_id,

                            host_username=meeting.record_owner,

                            cohost_username=cohost

                        )

                    )

                db.session.commit()



                flash(

                    'Meeting deleted successfully.',

                    'success'

                )

                return redirect(

                    url_for(

                        'add_meeting'

                    )

                )

            delete_request = DeleteRequest(

                module_name='MEETING',

                record_id=meeting.meeting_id,

                requested_by=session[
                    'username'
                ],

                reason='Requested from Edit Meeting'

            )

            db.session.add(

                delete_request

            )

            log_activity(

                'MEETING',

                meeting.meeting_id,

                'DELETE REQUESTED',

                'Requested from Edit Meeting'

            )

            db.session.commit()

            flash(

                'Delete request sent to Admin.',

                'info'

            )

            return redirect(

                url_for(

                    'edit_meeting',

                    meeting_id=meeting.meeting_id

                )

            )


        company_details = {

            'name': request.form.get(
                'name'
            ),

            'designation': request.form.get(
                'designation'
            ),

            'contact_no': request.form.get(
                'contact_no'
            ),

            'email': request.form.get(
                'email'
            ),

            'source': request.form.get(

                'source'

            ),

            'reference': request.form.get(

                'reference'

            ),

            'firm_name': request.form.get(

                'firm_name'

            ),

            'address': request.form.get(

                'address'

            ),

            'state': request.form.get(

                'state'

            )

        }
        new_final_remark = request.form.get(
            'new_final_remarks',
            ''
        ).strip()

        new_remark = request.form.get(
            'new_remarks',
            ''
        ).strip()

        timestamp = datetime.now(
            ZoneInfo('Asia/Kolkata')
        ).strftime('%d-%b-%y %I:%M %p')

        edited_final_remarks = editing_record.final_remarks or ''
        edited_remarks = editing_record.remarks or ''

        if new_final_remark:
            timestamped_final_remark = (
                f"[{timestamp}] {new_final_remark}"
            )

            edited_final_remarks = (
                f"{edited_final_remarks.rstrip()}\n{timestamped_final_remark}"
                if edited_final_remarks.strip()
                else timestamped_final_remark
            )

        if new_remark:
            timestamped_remark = (
                f"[{timestamp}] {new_remark}"
            )

            edited_remarks = (
                f"{edited_remarks.rstrip()}\n{timestamped_remark}"
                if edited_remarks.strip()
                else timestamped_remark
            )
        edited_meeting = {

            'name': request.form.get(

                'name'

            ),

            'designation': request.form.get(

                'designation'

            ),

            'contact_no': request.form.get(

                'contact_no'

            ),

            'email': request.form.get(

                'email'

            ),

            'meeting_fixed_by': request.form.get(

                'meeting_fixed_by'

            ),

            'company_info_shared': request.form.get(

                'company_info_shared'

            ),

            'meeting_fixed': request.form.get(

                'meeting_fixed'

            ),

            'date_of_meeting': (

                datetime.strptime(

                    request.form.get(

                        'date_of_meeting'

                    ),

                    '%Y-%m-%d'

                ).date()

                if request.form.get(

                    'date_of_meeting'

                )

                else None

            ),

            'mode_of_meeting': request.form.get(

                'mode_of_meeting'

            ),

            'meeting_status': request.form.get(

                'meeting_status'

            ),

            'meeting_conducted_by': request.form.get(

                'meeting_conducted_by'

            ),

            'floor_plan_shared': request.form.get(

                'floor_plan_shared'

            ),

            'site_visit': request.form.get(

                'site_visit'

            ),

            'post_meeting_mail': request.form.get(

                'post_meeting_mail'

            ),

            'date_of_last_followup': (

                datetime.strptime(

                    request.form.get(

                        'date_of_last_followup'

                    ),

                    '%Y-%m-%d'

                ).date()

                if request.form.get(

                    'date_of_last_followup'

                )

                else None

            ),

            'date_to_call_next': (

                datetime.strptime(

                    request.form.get(

                        'date_to_call_next'

                    ),

                    '%Y-%m-%d'

                ).date()

                if request.form.get(

                    'date_to_call_next'

                )

                else None

            ),

            'reschedule_date': (

                datetime.strptime(

                    request.form.get(

                        'reschedule_date'

                    ),

                    '%Y-%m-%d'

                ).date()

                if request.form.get(

                    'reschedule_date'

                )

                else None

            ),

            'reason_for_reschedule': request.form.get(

                'reason_for_reschedule'

            ),

            'next_action': request.form.get(
                'next_action'
            ),

            'final_remarks': edited_final_remarks,

            'remarks': edited_remarks

        }
        meeting_list = []

        if history_id:

            meeting_list.append(

                edited_meeting

            )

            current_record = {

                'name': meeting.name,

                'designation': meeting.designation,

                'contact_no': meeting.contact_no,

                'email': meeting.email,

                'meeting_fixed_by': meeting.meeting_fixed_by,

                'company_info_shared': meeting.company_info_shared,

                'meeting_fixed': meeting.meeting_fixed,

                'date_of_meeting': meeting.date_of_meeting,

                'mode_of_meeting': meeting.mode_of_meeting,

                'meeting_status': meeting.meeting_status,

                'meeting_conducted_by': meeting.meeting_conducted_by,

                'floor_plan_shared': meeting.floor_plan_shared,

                'site_visit': meeting.site_visit,

                'post_meeting_mail': meeting.post_meeting_mail,

                'date_of_last_followup': meeting.date_of_last_followup,

                'date_to_call_next': meeting.date_to_call_next,

                'reschedule_date': meeting.reschedule_date,

                'reason_for_reschedule': meeting.reason_for_reschedule,

                'next_action': meeting.next_action,

                'final_remarks': meeting.final_remarks,

                'remarks': meeting.remarks

            }

            meeting_list.append(

                current_record

            )

        else:

            meeting_list.append(

                edited_meeting

            )

        existing_history = MeetingHistory.query.filter_by(

            meeting_id=meeting.meeting_id

        ).all()

        for item in existing_history:

            if history_id and item.history_id == history_id:

                continue

            meeting_list.append(

                {

                    'name': item.name,

                    'designation': item.designation,

                    'contact_no': item.contact_no,

                    'email': item.email,

                    'meeting_fixed_by': item.meeting_fixed_by,

                    'company_info_shared': item.company_info_shared,

                    'meeting_fixed': item.meeting_fixed,

                    'date_of_meeting': item.date_of_meeting,

                    'mode_of_meeting': item.mode_of_meeting,

                    'meeting_status': item.meeting_status,

                    'meeting_conducted_by': item.meeting_conducted_by,

                    'floor_plan_shared': item.floor_plan_shared,

                    'site_visit': item.site_visit,

                    'post_meeting_mail': item.post_meeting_mail,

                    'date_of_last_followup': item.date_of_last_followup,

                    'date_to_call_next': item.date_to_call_next,

                    'reschedule_date': item.reschedule_date,

                    'reason_for_reschedule': item.reason_for_reschedule,

                    'next_action': item.next_action,

                    'final_remarks': item.final_remarks,

                    'remarks': item.remarks

                }

            )



        new_meeting_fixed_bys = request.form.getlist(

            'new_meeting_fixed_by[]'

        )

        new_company_info_shareds = request.form.getlist(

            'new_company_info_shared[]'

        )

        new_meeting_fixeds = request.form.getlist(

            'new_meeting_fixed[]'

        )

        new_dates = request.form.getlist(

            'new_date_of_meeting[]'

        )

        new_modes = request.form.getlist(

            'new_mode_of_meeting[]'

        )

        new_statuses = request.form.getlist(

            'new_meeting_status[]'

        )

        new_conducted_bys = request.form.getlist(

            'new_meeting_conducted_by[]'

        )

        new_floor_plan_shareds = request.form.getlist(

            'new_floor_plan_shared[]'

        )

        new_site_visits = request.form.getlist(

            'new_site_visit[]'

        )

        new_post_meeting_mails = request.form.getlist(

            'new_post_meeting_mail[]'

        )

        new_last_followups = request.form.getlist(

            'new_date_of_last_followup[]'

        )

        new_next_calls = request.form.getlist(

            'new_date_to_call_next[]'

        )

        new_reschedule_dates = request.form.getlist(

            'new_reschedule_date[]'

        )

        new_reason_for_reschedules = request.form.getlist(

            'new_reason_for_reschedule[]'

        )

        new_next_actions=request.form.getlist(
            'new_next_action[]'
        )

        new_final_remarks = [
            (
                f"[{datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%d-%b-%y %I:%M %p')}] {remark.strip()}"
                if remark and remark.strip()
                else None
            )
            for remark in request.form.getlist('new_final_remarks[]')
        ]

        new_remarks = [
            (
                f"[{datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%d-%b-%y %I:%M %p')}] {remark.strip()}"
                if remark and remark.strip()
                else None
            )
            for remark in request.form.getlist('new_remarks[]')
        ]

        for i in range(

            len(

                new_meeting_fixed_bys

            )

        ):

            if not new_meeting_fixed_bys[i].strip():

                continue

            meeting_list.append(

                {



                    'meeting_fixed_by': new_meeting_fixed_bys[i],

                    'company_info_shared': new_company_info_shareds[i],

                    'meeting_fixed': new_meeting_fixeds[i],

                    'date_of_meeting': (

                        datetime.strptime(

                            new_dates[i],

                            '%Y-%m-%d'

                        ).date()

                        if new_dates[i]

                        else None

                    ),

                    'mode_of_meeting': new_modes[i],

                    'meeting_status': new_statuses[i],

                    'meeting_conducted_by': new_conducted_bys[i],

                    'floor_plan_shared': new_floor_plan_shareds[i],

                    'site_visit': new_site_visits[i],

                    'post_meeting_mail': new_post_meeting_mails[i],

                    'date_of_last_followup': (

                        datetime.strptime(

                            new_last_followups[i],

                            '%Y-%m-%d'

                        ).date()

                        if new_last_followups[i]

                        else None

                    ),

                    'date_to_call_next': (

                        datetime.strptime(

                            new_next_calls[i],

                            '%Y-%m-%d'

                        ).date()

                        if new_next_calls[i]

                        else None

                    ),

                    'reschedule_date': (

                        datetime.strptime(

                            new_reschedule_dates[i],

                            '%Y-%m-%d'

                        ).date()

                        if new_reschedule_dates[i]

                        else None

                    ),

                    'reason_for_reschedule': new_reason_for_reschedules[i],

                    'next_action': new_next_actions[i],

                    'final_remarks': new_final_remarks[i],

                    'remarks': new_remarks[i]

                }

            )
        meeting_list.sort(

            key=lambda x: (

                x['date_of_meeting']

                if x['date_of_meeting']

                else date.min

            ),

            reverse=True

        )

        latest = meeting_list.pop(

            0

        )

        for field, value in company_details.items():

            setattr(

                meeting,

                field,

                value

            )

        for field, value in latest.items():

            setattr(

                meeting,

                field,

                value

            )

        MeetingHistory.query.filter_by(

            meeting_id=meeting.meeting_id

        ).delete(

            synchronize_session=False

        )

        for item in meeting_list:

            db.session.add(

                MeetingHistory(

                    meeting_id=meeting.meeting_id,

                    name=meeting.name,

                    designation=meeting.designation,

                    contact_no=meeting.contact_no,

                    email=meeting.email,

                    meeting_fixed_by=item['meeting_fixed_by'],

                    company_info_shared=item['company_info_shared'],

                    meeting_fixed=item['meeting_fixed'],

                    date_of_meeting=item['date_of_meeting'],

                    mode_of_meeting=item['mode_of_meeting'],

                    meeting_status=item['meeting_status'],

                    meeting_conducted_by=item['meeting_conducted_by'],

                    floor_plan_shared=item['floor_plan_shared'],

                    site_visit=item['site_visit'],

                    post_meeting_mail=item['post_meeting_mail'],

                    date_of_last_followup=item['date_of_last_followup'],

                    date_to_call_next=item['date_to_call_next'],

                    reschedule_date=item['reschedule_date'],

                    reason_for_reschedule=item['reason_for_reschedule'],

                    next_action=item['next_action'],

                    final_remarks=item['final_remarks'],

                    remarks=item['remarks'],

                    record_owner=meeting.record_owner

                )

            )

        log_activity(

            'MEETING',

            meeting.meeting_id,

            'UPDATED'

        )

        db.session.commit()



        return redirect(

            url_for(

                'edit_meeting',

                meeting_id=meeting.meeting_id

            )

        )

    shared_user = RecordSharing.query.filter_by(

        module_name="MEETING",

        record_id=meeting.meeting_id

    ).first()

    return render_template(

        'edit_meeting.html',

        meeting=meeting,

        editing_record=editing_record,

        history=history,

        leads=all_leads,

        owners=User.query.order_by(
            User.full_name
        ).all(),

        shared_user=shared_user

    )

@app.route(
    '/request-delete-meeting/<int:meeting_id>',
    methods=['GET', 'POST']
)
def request_delete_meeting(meeting_id):

    meeting = Meeting.query.get_or_404(
        meeting_id
    )
    role = session.get('role')
    username = session.get('username')

    if role == 'ADMIN':
        pass

    elif role == 'COMMERCIALS':
        if not can_access_record(meeting.record_owner):
            return redirect(url_for('dashboard'))

    elif role == 'SALES':
        if meeting.record_owner != username:
            return redirect(url_for('dashboard'))

    else:
        return redirect(url_for('dashboard'))
    # ADMIN -> DELETE DIRECTLY
    if session.get(
        'role'
    ) == 'ADMIN':

        try:

            db.session.delete(
                meeting
            )

            db.session.flush()

            log_activity(

                'MEETING',

                meeting_id,

                'DELETED'

            )

            db.session.commit()

            flash(

                'Meeting deleted successfully.'

            )

        except Exception:

            db.session.rollback()

            flash(

                'Cannot delete this Meeting because it is linked with other records.'

            )

        return redirect(

            url_for(
                'add_meeting'
            )

        )

    # EMPLOYEE -> DELETE REQUEST
    if request.method == 'POST':

        delete_request = DeleteRequest(

            module_name='MEETING',

            record_id=meeting_id,

            requested_by=session[
                'username'
            ],

            reason=request.form.get(
                'reason'
            )

        )

        db.session.add(
            delete_request
        )

        db.session.flush()

        log_activity(

            'MEETING',

            meeting_id,

            'DELETE REQUESTED',

            request.form.get(
                'reason'
            )

        )

        db.session.commit()

        flash(
            'Delete request sent.'
        )

        return redirect(

            url_for(
                'add_meeting'
            )

        )

    return render_template(

        'delete_request.html',

        module='MEETING',

        record_id=meeting_id

    )

@app.route(

    '/add-visit',

    methods=['GET', 'POST']

)
def add_visit():

    if not has_access(

        'ADMIN',

        'COMMERCIALS',

        'SALES'

    ):

        return redirect(

            url_for(

                'dashboard'

            )

        )

    if session.get(

        'role'

    ) == 'SALES':

        meetings = Meeting.query.filter_by(

            record_owner=session[
                'username'
            ]

        ).all()

        visits = Visit.query.filter_by(

            record_owner=session[
                'username'
            ]

        ).order_by(

            Visit.visit_date.desc()

        ).all()

    elif session.get(

        'role'

    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(

            role='COMMERCIALS'

        ).all()

        usernames = [

            user.username

            for user in commercial_users

        ]

        meetings = Meeting.query.filter(

            Meeting.record_owner.in_(

                usernames

            )

        ).all()

        visits = Visit.query.filter(

            Visit.record_owner.in_(

                usernames

            )

        ).order_by(

            Visit.visit_date.desc()

        ).all()

    else:

        meetings = Meeting.query.order_by(

            Meeting.date_of_meeting.desc()

        ).all()

        visits = Visit.query.order_by(

            Visit.visit_date.desc()

        ).all()

    if request.method == 'POST':

        # ===========================
        # COMPANY DETAILS
        # ===========================

        meeting_id = (

            int(request.form ['meeting_id'])

            if request.form.get('meeting_id')
            else None
        )

        company_name = request.form.get(

            'company_name'

        )

        address = request.form.get(

            'address'

        )

        state = request.form.get(

            'state'

        )

        region = request.form.get(

            'region'

        )

        abc = request.form.get(

            'abc'

        )

        # ===========================
        # ALL VISIT RECORDS
        # ===========================

        person_names = request.form.getlist(

            'person_name[]'

        )

        designations = request.form.getlist(

            'designation[]'

        )

        contact_numbers = request.form.getlist(

            'contact_no[]'

        )

        briefs = request.form.getlist(

            'brief[]'

        )

        visit_dates = request.form.getlist(

            'visit_date[]'

        )

        leads_generated_list = request.form.getlist(

            'leads_generated[]'

        )

        # ===========================
        # CREATE MASTER VISIT
        # ===========================

        first_visit_date = None

        if visit_dates[0]:

            first_visit_date = datetime.strptime(

                visit_dates[0],

                '%Y-%m-%d'

            ).date()
        meeting = Meeting.query.get_or_404(

            meeting_id

        )

        visit = Visit(

            meeting_id=meeting.meeting_id,

            state=state,

            region=region,

            abc=abc,

            company_name=company_name,

            person_name=person_names[0],

            designation=designations[0],

            contact_no=contact_numbers[0],

            address=address,

            brief=briefs[0],

            visit_date=first_visit_date,

            leads_generated=(

                int(

                    leads_generated_list[0]

                )

                if leads_generated_list[0]

                else 0

            ),

            m2=None,

            m3=None,

            record_owner=session[

                'username'

            ]

        )

        db.session.add(

            visit

        )

        db.session.flush()

        # ===========================
        # SAVE ADDITIONAL VISITS
        # ===========================

        for i in range(

            1,

            len(

                person_names

            )

        ):

            history_visit_date = None

            if visit_dates[i]:

                history_visit_date = datetime.strptime(

                    visit_dates[i],

                    '%Y-%m-%d'

                ).date()

            history = VisitHistory(

                visit_id=visit.visit_id,

                meeting_id=meeting.meeting_id,

                state=state,

                region=region,

                abc=abc,

                company_name=company_name,

                person_name=person_names[i],

                designation=designations[i],

                contact_no=contact_numbers[i],

                address=address,

                brief=briefs[i],

                visit_date=history_visit_date,

                leads_generated=(

                    int(

                        leads_generated_list[i]

                    )

                    if leads_generated_list[i]

                    else 0

                ),

                record_owner=session[

                    'username'

                ]

            )

            db.session.add(

                history

            )
        log_activity(

            'VISIT',

            visit.visit_id,

            'CREATED'

        )

        db.session.commit()

        flash(

            'Visit added successfully.',

            'success'

        )

        return redirect(

            url_for(

                'add_visit'

            )

        )

    search = request.args.get(

        'search'

    )

    if search:

        visits = [

            visit

            for visit in visits

            if (

                search.lower() in (visit.company_name or '').lower()

                or search.lower() in (visit.person_name or '').lower()

                or search.lower() in (visit.contact_no or '').lower()

                or search.lower() in (visit.region or '').lower()

                or search.lower() in (visit.state or '').lower()

            )

        ]

    return render_template(

        'add_visit.html',

        visits=visits,

        meetings=meetings,

        admin_view=session.get(

            'role'

        ) == 'ADMIN'

    )

@app.route(
    '/visit/<int:visit_id>'
)
def visit_details(visit_id):

    if not has_access(

        'ADMIN',

        'SALES',

        'COMMERCIALS'

    ):

        return redirect(

            url_for(

                'dashboard'

            )

        )

    visit = Visit.query.get_or_404(

        visit_id

    )

    if not can_view_record(

        visit.record_owner

    ):

        return redirect(

            url_for(

                'dashboard'

            )

        )

    history = VisitHistory.query.filter_by(

        visit_id=visit.visit_id

    ).order_by(

        VisitHistory.visit_date.desc()

    ).all()

    return render_template(

        'visit_details.html',

        visit=visit,

        history=history

    )

@app.route(

    '/edit-visit/<int:visit_id>',

    methods=['GET', 'POST']

)
def edit_visit(

    visit_id

):

    if not has_access(

        'ADMIN',

        'COMMERCIALS',

        'SALES'

    ):

        return redirect(

            url_for(

                'dashboard'

            )

        )

    visit = Visit.query.get_or_404(

        visit_id

    )

    if not can_access_record(

        visit.record_owner

    ):

        return redirect(

            url_for(

                'dashboard'

            )

        )

    history_id = request.args.get(

        'history_id',

        type=int

    )

    history = VisitHistory.query.filter_by(

        visit_id=visit.visit_id

    ).order_by(

        VisitHistory.visit_date.desc()

    ).all()

    editing_record = visit

    if history_id:

        editing_record = VisitHistory.query.get_or_404(

            history_id

        )

    if session.get(

        'role'

    ) == 'SALES':

        all_meetings = Meeting.query.filter_by(

            record_owner=session[
                'username'
            ]

        ).all()

    elif session.get(

        'role'

    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(

            role='COMMERCIALS'

        ).all()

        usernames = [

            user.username

            for user in commercial_users

        ]

        all_meetings = Meeting.query.filter(

            Meeting.record_owner.in_(

                usernames

            )

        ).all()

    else:

        all_meetings = Meeting.query.all()

    if request.method == 'POST':

        action = request.form.get(

            'action'

        )

        delete_history_id = request.form.get(

            'delete_history'

        )

        static_data = {

            'meeting_id' : (

                int(request.form ['meeting_id'])

                if request.form.get('meeting_id')
                else None
            ),

            'company_name': request.form.get(

                'company_name'

            ),

            'address': request.form.get(

                'address'

            ),

            'state': request.form.get(

                'state'

            ),

            'region': request.form.get(

                'region'

            ),

            'abc': request.form.get(

                'abc'

            )

        }

        current_visit = {

            'person_name': request.form.get(

                'person_name'

            ),

            'designation': request.form.get(

                'designation'

            ),

            'contact_no': request.form.get(

                'contact_no'

            ),

            'brief': request.form.get(

                'brief'

            ),

            'visit_date': (

                datetime.strptime(

                    request.form.get(

                        'visit_date'

                    ),

                    '%Y-%m-%d'

                ).date()

                if request.form.get(

                    'visit_date'

                )

                else None

            ),

            'leads_generated': (

                int(

                    request.form.get(

                        'leads_generated'

                    ) or 0

                )

            )

        }

        if action == 'delete_current':

            if session.get(

                'role'

            ) == 'ADMIN':

                db.session.delete(

                    visit

                )

                log_activity(

                    'VISIT',

                    visit.visit_id,

                    'DELETED'

                )

                db.session.commit()

                flash(

                    'Visit deleted successfully.',

                    'success'

                )

                return redirect(

                    url_for(

                        'add_visit'

                    )

                )

            delete_request = DeleteRequest(

                module_name='VISIT',

                record_id=visit.visit_id,

                requested_by=session[
                    'username'
                ],

                reason='Requested from Edit Visit'

            )

            db.session.add(

                delete_request

            )

            log_activity(

                'VISIT',

                visit.visit_id,

                'DELETE REQUESTED',

                'Requested from Edit Visit'

            )

            db.session.commit()

            flash(

                'Delete request sent to Admin.',

                'info'

            )

            return redirect(

                url_for(

                    'edit_visit',

                    visit_id=visit.visit_id

                )

            )

        if delete_history_id:

            history_record = VisitHistory.query.get_or_404(

                delete_history_id

            )

            if session.get(

                'role'

            ) == 'ADMIN':

                db.session.delete(

                    history_record

                )

                log_activity(

                    'VISIT_HISTORY',

                    history_record.history_id,

                    'DELETED'

                )

                db.session.commit()

                flash(

                    'Visit history deleted successfully.',

                    'success'

                )

            else:

                delete_request = DeleteRequest(

                    module_name='VISIT_HISTORY',

                    record_id=history_record.history_id,

                    requested_by=session[
                        'username'
                    ],

                    reason='Requested from Edit Visit'

                )

                db.session.add(

                    delete_request

                )

                log_activity(

                    'VISIT_HISTORY',

                    history_record.history_id,

                    'DELETE REQUESTED'

                )

                db.session.commit()

                flash(

                    'Delete request sent to Admin.',

                    'info'

                )

            return redirect(

                url_for(

                    'edit_visit',

                    visit_id=visit.visit_id

                )

            )

        existing_history = VisitHistory.query.filter_by(

            visit_id=visit.visit_id

        ).all()

        visit_list = [

            current_visit

        ]

        for item in existing_history:

            visit_list.append({

                'person_name': item.person_name,

                'designation': item.designation,

                'contact_no': item.contact_no,

                'brief': item.brief,

                'visit_date': item.visit_date,

                'leads_generated': item.leads_generated

            })

        new_person_name = request.form.getlist(

            'new_person_name[]'

        )

        new_designation = request.form.getlist(

            'new_designation[]'

        )

        new_contact_no = request.form.getlist(

            'new_contact_no[]'

        )

        new_brief = request.form.getlist(

            'new_brief[]'

        )

        new_visit_date = request.form.getlist(

            'new_visit_date[]'

        )

        new_leads_generated = request.form.getlist(

            'new_leads_generated[]'

        )

        for i in range(

            len(

                new_person_name

            )

        ):

            if not (

                new_person_name[i]

                or new_visit_date[i]

            ):

                continue

            visit_list.append({

                'person_name': new_person_name[i],

                'designation': new_designation[i],

                'contact_no': new_contact_no[i],

                'brief': new_brief[i],

                'visit_date': (

                    datetime.strptime(

                        new_visit_date[i],

                        '%Y-%m-%d'

                    ).date()

                    if new_visit_date[i]

                    else None

                ),

                'leads_generated': (

                    int(

                        new_leads_generated[i]

                        or 0

                    )

                )

            })

        visit_list = [

            item

            for item in visit_list

            if item.get(

                'visit_date'

            )

        ]

        visit_list.sort(

            key=lambda x: x.get(

                'visit_date'

            ),

            reverse=True

        )

        if not visit_list:

            flash(

                'At least one visit is required.',

                'danger'

            )

            return redirect(

                url_for(

                    'edit_visit',

                    visit_id=visit.visit_id

                )

            )

        latest_visit = visit_list[0]

        visit.meeting_id = static_data['meeting_id']

        visit.company_name = static_data['company_name']

        visit.address = static_data['address']

        visit.state = static_data['state']

        visit.region = static_data['region']

        visit.abc = static_data['abc']

        visit.person_name = latest_visit['person_name']

        visit.designation = latest_visit['designation']

        visit.contact_no = latest_visit['contact_no']

        visit.brief = latest_visit['brief']

        visit.visit_date = latest_visit['visit_date']

        visit.leads_generated = latest_visit['leads_generated']

        db.session.query(

            VisitHistory

        ).filter_by(

            visit_id=visit.visit_id

        ).delete()

        for item in visit_list[1:]:

            history = VisitHistory(

                visit_id=visit.visit_id,

                meeting_id=visit.meeting_id,

                company_name=visit.company_name,

                address=visit.address,

                state=visit.state,

                region=visit.region,

                abc=visit.abc,

                person_name=item['person_name'],

                designation=item['designation'],

                contact_no=item['contact_no'],

                brief=item['brief'],

                visit_date=item['visit_date'],

                leads_generated=item['leads_generated'],

                record_owner=visit.record_owner

            )

            db.session.add(

                history

            )

        log_activity(

            'VISIT',

            visit.visit_id,

            'UPDATED'

        )

        db.session.commit()

        flash(

            'Visit updated successfully.',

            'success'

        )

        return redirect(

            url_for(

                'edit_visit',

                visit_id=visit.visit_id

            )

        )

    return render_template(

        'edit_visit.html',

        visit=visit,

        editing_record=editing_record,

        history=history,

        meetings=all_meetings

    )

@app.route(
    '/request-delete-visit/<int:visit_id>',
    methods=['GET', 'POST']
)
def request_delete_visit(visit_id):

    visit = Visit.query.get_or_404(
        visit_id
    )

    # ADMIN -> DELETE DIRECTLY
    if session.get(
        'role'
    ) == 'ADMIN':

        try:

            db.session.delete(
                visit
            )

            db.session.flush()

            log_activity(

                'VISIT',

                visit_id,

                'DELETED'

            )

            db.session.commit()

            flash(

                'Visit deleted successfully.'

            )

        except Exception:

            db.session.rollback()

            flash(

                'Cannot delete this Visit because it is linked with other records.'

            )

        return redirect(

            url_for(
                'add_visit'
            )

        )

    # EMPLOYEE -> DELETE REQUEST
    if request.method == 'POST':

        delete_request = DeleteRequest(

            module_name='VISIT',

            record_id=visit_id,

            requested_by=session[
                'username'
            ],

            reason=request.form.get(
                'reason'
            )

        )

        db.session.add(
            delete_request
        )

        db.session.flush()

        log_activity(

            'VISIT',

            visit_id,

            'DELETE REQUESTED',

            request.form.get(
                'reason'
            )

        )

        db.session.commit()

        flash(
            'Delete request sent.'
        )

        return redirect(

            url_for(
                'add_visit'
            )

        )

    return render_template(

        'delete_request.html',

        module='VISIT',

        record_id=visit_id

    )

@app.route('/add-drawing',
           methods=['GET','POST'])
def add_drawing():
    if not has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )
    if request.method == 'POST':

        visit_id = (
            int(request.form['visit_id'])
            if request.form.get('visit_id')
            else None
        )

        name = request.form.get(
            'name'
        )

        address = request.form.get(
            'address'
        )

        iterations = (
            int(request.form['iterations'])
            if request.form.get('iterations')
            else None
        )

        moca = request.form.get(
            'moca'
        )



        drawing = Drawing(

            visit_id=visit_id,

            name=name,

            address=address,

            iterations=iterations,

            moca=moca,


            record_owner=session[
                'username'
            ]
        )

        db.session.add(
            drawing
        )
        db.session.flush()
        drawing_files = request.files.getlist(
            'drawing_files'
        )

        for file in drawing_files:

            if file and file.filename:

                filename = secure_filename(
                    file.filename
                )

            drawing_folder = os.path.join(

                app.config[
                    'UPLOAD_FOLDER'
                ],

                'drawings'

            )

            os.makedirs(

                drawing_folder,

                exist_ok=True

            )

            relative_path = f"drawings/{filename}"

            file.save(

                os.path.join(

                    drawing_folder,

                    filename

                )

            )

            drawing_file = DrawingFile(

                drawing_id=
                drawing.drawing_id,

                file_name=filename,

                file_path=relative_path,

                file_type=file.content_type

            )

            db.session.add(
                drawing_file
            )
        log_activity(

            'DRAWING',

            drawing.drawing_id,

            'CREATED'

        )
        db.session.commit()

        return redirect(
            url_for(
                'add_drawing'
            )
        )

    search=request.args.get(
        'search'
    )
    if session.get(
        'role'
    ) == 'SALES':

        base_query = Drawing.query.filter_by(

            record_owner=session[
                'username'
            ]

        )

    elif session.get(
        'role'
    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(

            role='COMMERCIALS'

        ).all()

        usernames = [

            user.username

            for user in commercial_users

        ]

        base_query = Drawing.query.filter(

            Drawing.record_owner.in_(
                usernames
            )

        )

    else:

        base_query = Drawing.query

    if search:

        all_drawings = base_query.filter(

            or_(

                Drawing.name.ilike(
                    f'%{search}%'
                ),

                Drawing.address.ilike(
                    f'%{search}%'
                ),

                Drawing.moca.ilike(
                    f'%{search}%'
                )

            )

        ).all()

    else:

        all_drawings = base_query.all()

    if session.get(
        'role'
    ) == 'SALES':

        all_visits = Visit.query.filter_by(

            record_owner=session[
                'username'
            ]

        ).all()

    elif session.get(
        'role'
    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(

            role='COMMERCIALS'

        ).all()

        usernames = [

            user.username

            for user in commercial_users

        ]

        all_visits = Visit.query.filter(

            Visit.record_owner.in_(
                usernames
            )

        ).all()

    else:

        all_visits = Visit.query.all()

    return render_template(
        'add_drawing.html',
        drawings=all_drawings,
        visits=all_visits,
        admin_view=session.get(
            'role'
        ) == 'ADMIN'
    )

@app.route('/drawing/<int:drawing_id>')
def drawing_details(drawing_id):
    if not has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )
    drawing = Drawing.query.get_or_404(
        drawing_id
    )
    if not can_view_record(
        drawing.record_owner
    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )
    return render_template(
        'drawing_details.html',
        drawing=drawing
    )

@app.route(
    '/edit-drawing/<int:drawing_id>',
    methods=['GET', 'POST']
)
def edit_drawing(drawing_id):
    if not has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )
    drawing = Drawing.query.get_or_404(
        drawing_id
    )
    if not can_access_record(

        drawing.record_owner

    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )


    if session.get(
        'role'
    ) == 'SALES':

        all_visits = Visit.query.filter_by(

            record_owner=session[
                'username'
            ]

        ).all()

    elif session.get(
        'role'
    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(

            role='COMMERCIALS'

        ).all()

        usernames = [

            user.username

            for user in commercial_users

        ]

        all_visits = Visit.query.filter(

            Visit.record_owner.in_(
                usernames
            )

        ).all()

    else:

        all_visits = Visit.query.all()

    if request.method == 'POST':

        drawing.visit_id = (
            int(
                request.form.get(
                    'visit_id'
                )
            )
            if request.form.get(
                'visit_id'
            )
            else None
        )

        drawing.name = request.form.get(
            'name'
        )

        drawing.address = request.form.get(
            'address'
        )

        drawing.iterations = (
            int(
                request.form.get(
                    'iterations'
                )
            )
            if request.form.get(
                'iterations'
            )
            else None
        )

        drawing.moca = request.form.get(
            'moca'
        )

        drawing_files = request.files.getlist(
            'drawing_files'
        )

        for file in drawing_files:

            if file and file.filename:

                filename = secure_filename(
                    file.filename
                )

                relative_path = f"drawings/{filename}"

                file.save(

                    os.path.join(

                        app.config[
                            'UPLOAD_FOLDER'
                        ],

                        relative_path

                    )

                )

                new_file = DrawingFile(

                    drawing_id=
                    drawing.drawing_id,

                    file_name=filename,

                    file_path=relative_path,

                    file_type=file.content_type

                )

                db.session.add(
                    new_file
                )
        db.session.flush()
        log_activity(

            'DRAWING',

            drawing.drawing_id,

            'UPDATED'

        )
        db.session.commit()

        return redirect(
            url_for(
                'add_drawing'
            )
        )

    return render_template(
        'edit_drawing.html',
        drawing=drawing,
        visits=all_visits
    )

@app.route(
    '/request-delete-drawing/<int:drawing_id>',
    methods=['GET', 'POST']
)
def request_delete_drawing(drawing_id):

    drawing = Drawing.query.get_or_404(
        drawing_id
    )

    # ADMIN -> DELETE DIRECTLY
    if session.get(
        'role'
    ) == 'ADMIN':

        try:

            db.session.delete(
                drawing
            )

            db.session.flush()

            log_activity(

                'DRAWING',

                drawing_id,

                'DELETED'

            )

            db.session.commit()

            flash(

                'Drawing deleted successfully.'

            )

        except Exception:

            db.session.rollback()

            flash(

                'Cannot delete this Drawing because it is linked with other records.'

            )

        return redirect(

            url_for(
                'add_drawing'
            )

        )

    # EMPLOYEE -> DELETE REQUEST
    if request.method == 'POST':

        delete_request = DeleteRequest(

            module_name='DRAWING',

            record_id=drawing_id,

            requested_by=session[
                'username'
            ],

            reason=request.form.get(
                'reason'
            )

        )

        db.session.add(
            delete_request
        )

        db.session.flush()

        log_activity(

            'DRAWING',

            drawing_id,

            'DELETE REQUESTED',

            request.form.get(
                'reason'
            )

        )

        db.session.commit()

        flash(
            'Delete request sent.'
        )

        return redirect(

            url_for(
                'add_drawing'
            )

        )

    return render_template(

        'delete_request.html',

        module='DRAWING',

        record_id=drawing_id

    )

@app.route(
    '/delete-drawing-file/<int:file_id>'
)
def delete_drawing_file(file_id):

    file_record = DrawingFile.query.get_or_404(
        file_id
    )

    drawing_id = file_record.drawing_id

    full_path = os.path.join(
        app.config['UPLOAD_FOLDER'],
        file_record.file_path
    )

    if os.path.exists(full_path):
        os.remove(full_path)

    db.session.delete(file_record)
    db.session.commit()

    flash(
        'File deleted successfully.'
    )

    return redirect(
        url_for(
            'drawing_details',
            drawing_id=drawing_id
        )
    )

@app.route('/add-proposal',
            methods=['GET', 'POST'])
def add_proposal():

    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):

        return redirect(
            url_for('dashboard')
        )

    if request.method == 'POST':

        required_fields = {
            'proposal_shared_by': 'Proposal Shared By',
            'date_of_last_followup': 'Date Of Last Followup',
            'next_to_call': 'Next To Call',
            'proposal_incharge': 'Proposal Incharge',
            'sales_executive': 'Sales Executive'
        }

        for field, label in required_fields.items():
            if not request.form.get(field, '').strip():
                flash(f'{label} is required.')
                return redirect(url_for('add_proposal'))
        incharge_users, sales_users = get_lead_assignment_users()
        shared_by_users = get_proposal_shared_by_users()
        valid_shared_by_users = {
            user.username for user in shared_by_users
        }
        valid_incharges = {
            user.username for user in incharge_users
        }

        valid_sales_users = {
            user.username for user in sales_users
        }

        proposal_incharge = request.form.get(
            'proposal_incharge', ''
        ).strip()

        sales_executive = request.form.get(
            'sales_executive', ''
        ).strip()

        if proposal_incharge not in valid_incharges:
            flash('Please select a valid Proposal Incharge.')
            return redirect(url_for('add_proposal'))

        if (
            sales_executive not in valid_sales_users
            and sales_executive not in (
                'Chirag',
                'Not Decided Yet'
            )
        ):
            flash('Please select a valid Sales Executive.')
            return redirect(url_for('add_proposal'))
        meeting_id = (
            int(request.form['meeting_id'])
            if request.form.get('meeting_id')
            else None
        )

        drawing_id = (
            int(request.form['drawing_id'])
            if request.form.get('drawing_id')
            else None
        )

        reference_no = request.form.get('reference_no')

        name = request.form.get('name')
        company_name = request.form.get('company_name') or None
        phone_no_client = request.form.get('phone_no_client')

        source = request.form.get('source')

        type = request.form.get('type')

        reference_source_details = request.form.get('reference_source_details')

        phone_no_source = request.form.get('phone_no_source')

        contact_person = request.form.get('contact_person')

        phone_no_contact_person = request.form.get('phone_no_contact_person')

        email = request.form.get('email')

        site_address = request.form.get('site_address')

        state = request.form.get('state')

        total_area_sqft = (
            Decimal(request.form['total_area_sqft'].strip())
            if request.form.get('total_area_sqft', '').strip()
            else None
        )


        type_of_units = request.form.get('type_of_units')

        product = request.form.get('product')

        cost_total_per_unit = request.form.get('cost_total_per_unit')

        no_of_monitors = (
            int(request.form['no_of_monitors'])
            if request.form.get('no_of_monitors')
            else None
        )

        cmc = request.form.get('cmc')

        area_covered = request.form.get('area_covered')

        area_not_covered = request.form.get('area_not_covered')

        no_of_mvd_units = (
            int(request.form['no_of_mvd_units'])
            if request.form.get('no_of_mvd_units')
            else None
        )

        no_of_mvd_max_units = (
            int(request.form['no_of_mvd_max_units'])
            if request.form.get('no_of_mvd_max_units')
            else None
        )

        per_unit_cost = (
            Decimal(request.form['per_unit_cost'])
            if request.form.get('per_unit_cost')
            else None
        )

        per_unit_cost_max_unit = (
            Decimal(request.form['per_unit_cost_max_unit'])
            if request.form.get('per_unit_cost_max_unit')
            else None
        )

        discount_per_unit = (
            Decimal(request.form['discount_per_unit'])
            if request.form.get('discount_per_unit')
            else None
        )

        discount_per_max_unit = (
            Decimal(request.form['discount_per_max_unit'])
            if request.form.get('discount_per_max_unit')
            else None
        )

        cmc_cost = (
            Decimal(request.form['cmc_cost'])
            if request.form.get('cmc_cost')
            else None
        )

        monitor_cost = (
            Decimal(request.form['monitor_cost'])
            if request.form.get('monitor_cost')
            else None
        )

        installation_cost = (
            Decimal(request.form['installation_cost'])
            if request.form.get('installation_cost')
            else None
        )

        cmc_starting_period = request.form.get(
            'cmc_starting_period'
        )

        gst_percentage = Decimal(
            request.form.get('gst_percentage') or '18'
        )


        if type_of_units == 'MVC Unit Only':

            no_of_mvd_max_units = None
            per_unit_cost_max_unit = None
            discount_per_max_unit = None

        elif type_of_units == 'MVC Max Unit':

            no_of_mvd_units = None
            per_unit_cost = None
            discount_per_unit = None

        elif type_of_units in ('', 'N/A', None):

            no_of_mvd_units = None
            no_of_mvd_max_units = None

            per_unit_cost = None
            per_unit_cost_max_unit = None

            discount_per_unit = None
            discount_per_max_unit = None


        total_no_of_units = (
            (no_of_mvd_units or 0)
            + (no_of_mvd_max_units or 0)
        )

        mvc_discount_total = (
            Decimal(str(no_of_mvd_units or 0))
            * Decimal(str(discount_per_unit or 0))
        )

        max_discount_total = (
            Decimal(str(no_of_mvd_max_units or 0))
            * Decimal(str(discount_per_max_unit or 0))
        )

        discount = (
            mvc_discount_total + max_discount_total
        )


        mvc_amount = (
            Decimal(str(no_of_mvd_units or 0))
            * Decimal(str(per_unit_cost or 0))
        ) - mvc_discount_total

        max_amount = (
            Decimal(str(no_of_mvd_max_units or 0))
            * Decimal(str(per_unit_cost_max_unit or 0))
        ) - max_discount_total

        installation_amount = (
            Decimal(str(total_no_of_units))
            * Decimal(str(installation_cost or 0))
        )

        monitor_amount = (
            Decimal(str(no_of_monitors or 0))
            * Decimal(str(monitor_cost or 0))
        )

        cmc_amount = Decimal('0')

        if (
            cmc == 'YES'
            and (cmc_starting_period or '').strip().lower() == '1st year'
        ):

            cmc_amount = Decimal(str(cmc_cost or 0))


        total_amount = (
            mvc_amount
            + max_amount
            + installation_amount
            + monitor_amount
            + cmc_amount
        )

        final_amount = (
            total_amount
            * (
                Decimal('1')
                + gst_percentage / Decimal('100')
            )
        )

        proposal_prepared_by = request.form.get('proposal_prepared_by')

        proposal_shared_by = request.form.get(
            'proposal_shared_by', ''
        ).strip()

        if proposal_shared_by not in valid_shared_by_users:
            flash('Please select a valid Proposal Shared By.')
            return redirect(url_for('add_proposal'))

        status = request.form.get('status')

        remarks_text = request.form.get(
            'remarks',
            ''
        ).strip()

        remarks = (
            f"[{datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%d-%b-%y %I:%M %p')}] {remarks_text}"
            if remarks_text
            else None
        )

        date_of_proposal_sent = request.form.get('date_of_proposal_sent')
        if date_of_proposal_sent:

            date_of_proposal_sent = datetime.strptime(
                date_of_proposal_sent,
                '%Y-%m-%d'
            ).date()

        else:

            date_of_proposal_sent = None

        date_of_last_followup = request.form.get('date_of_last_followup')

        if date_of_last_followup:

            date_of_last_followup = datetime.strptime(
                date_of_last_followup,
                '%Y-%m-%d'
            ).date()

        else:

            date_of_last_followup = None

        next_to_call = request.form.get('next_to_call')

        if next_to_call:

            next_to_call = datetime.strptime(
                next_to_call,
                '%Y-%m-%d'
            ).date()

        else:

            next_to_call = None

        next_action = request.form.get(
            'next_action'
        )

        proposal = Proposal(

            meeting_id=meeting_id,

            drawing_id=drawing_id,

            reference_no=reference_no,

            name=name,

            company_name=company_name,

            phone_no_client=phone_no_client,

            source=source,

            type=type,

            reference_source_details=
                reference_source_details,

            phone_no_source=
                phone_no_source,

            contact_person=
                contact_person,

            phone_no_contact_person=
                phone_no_contact_person,

            email=email,

            site_address=site_address,

            state=state,

            total_area_sqft=
                total_area_sqft,

            type_of_units=
                type_of_units,

            no_of_mvd_units=
                no_of_mvd_units,

            no_of_mvd_max_units=
                no_of_mvd_max_units,

            total_no_of_units=
                total_no_of_units,

            product=product,

            cost_total_per_unit=
                cost_total_per_unit,

            no_of_monitors=
                no_of_monitors,

            cmc=cmc,

            area_covered=area_covered,

            area_not_covered=area_not_covered,

            per_unit_cost=
                per_unit_cost,

            per_unit_cost_max_unit=
                per_unit_cost_max_unit,
            discount_per_unit=discount_per_unit,

            discount_per_max_unit=discount_per_max_unit,
            cmc_cost=cmc_cost,

            monitor_cost=
                monitor_cost,

            installation_cost=
                installation_cost,

            total_amount=
                total_amount,

            cmc_starting_period=
                cmc_starting_period,

            discount=discount,
            gst_percentage=gst_percentage,
            final_amount=
                final_amount,

            date_of_proposal_sent=
                date_of_proposal_sent,

            proposal_prepared_by=
                proposal_prepared_by,

            proposal_shared_by=
                proposal_shared_by,
            proposal_incharge=proposal_incharge,

            sales_executive=sales_executive,
            status=status,

            date_of_last_followup=
                date_of_last_followup,

            next_to_call=
                next_to_call,

            next_action=next_action,

            remarks=remarks,


            record_owner=session[
                'username'
            ]
        )

        db.session.add(
            proposal
        )
        db.session.flush()
        proposal_files = request.files.getlist(
            'proposal_files'
        )

        for file in proposal_files:

            if file and file.filename:

                filename = secure_filename(
                    file.filename
                )

                relative_path = (
                    'proposals/' +
                    filename
                )

                file.save(

                    os.path.join(

                        app.config[
                            'UPLOAD_FOLDER'
                        ],

                        relative_path

                    )

                )

                new_file = ProposalFile(

                    proposal_id=proposal.proposal_id,

                    file_name=filename,

                    file_path=relative_path,

                    file_type=file.content_type

                )

                db.session.add(
                    new_file
                )
        log_activity(

            'PROPOSAL',

            proposal.proposal_id,

            'CREATED'

        )
        db.session.commit()

        return redirect(
            url_for(
                'add_proposal'
            )
        )

    search = request.args.get('search')

    if session.get('role') == 'SALES':

        base_query = Proposal.query.filter(

            db.or_(

                Proposal.record_owner == session['username'],

                Proposal.sales_executive == session['username']

            )

        )

    elif session.get('role') == 'COMMERCIALS':

        commercial_users = User.query.filter_by(

            role='COMMERCIALS'

        ).all()

        usernames = [

            user.username

            for user in commercial_users

        ]

        base_query = Proposal.query.filter(

            db.or_(

                Proposal.record_owner.in_(usernames),

                Proposal.proposal_incharge == session['username']

            )

        )

    else:

        base_query = Proposal.query
    base_query = apply_export_filters(

        query=base_query,

        model=Proposal,

        request=request,

        date_field="next_to_call",

        status_field="status",

        search_fields=[

            "reference_no",

            "name",

            "phone_no_client",

            "source",

            "type",

            "reference_source_details",

            "phone_no_source",

            "contact_person",

            "phone_no_contact_person",

            "email",

            "site_address",

            "state",

            "type_of_units",

            "product",

            "proposal_prepared_by",

            "proposal_shared_by",

            "remarks"

        ]

    )

    all_proposals = base_query.order_by(

        Proposal.proposal_id.desc()

    ).all()
    if session.get(
        'role'
    ) == 'SALES':

        all_meetings = Meeting.query.filter_by(

            record_owner=session[
                'username'
            ]

        ).all()

    elif session.get(
        'role'
    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [
            user.username
            for user in commercial_users
        ]

        all_meetings = Meeting.query.filter(
            Meeting.record_owner.in_(
                usernames
            )
        ).all()

    else:

        all_meetings = Meeting.query.all()
    if session.get(
        'role'
    ) == 'SALES':

        all_drawings = Drawing.query.filter_by(

            record_owner=session[
                'username'
            ]

        ).all()

    elif session.get(
        'role'
    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [
            user.username
            for user in commercial_users
        ]

        all_drawings = Drawing.query.filter(
            Drawing.record_owner.in_(
                usernames
            )
        ).all()

    else:

        all_drawings = Drawing.query.all()
    incharge_users, sales_users = get_lead_assignment_users()
    shared_by_users = get_proposal_shared_by_users()
    return render_template(

        'add_proposal.html',

        proposals=all_proposals,

        meetings=all_meetings,

        drawings=all_drawings,

        incharge_users=incharge_users,

        sales_users=sales_users,

        shared_by_users=shared_by_users,

        admin_view=(

            session.get('role')

            == 'ADMIN'

        ),

        page_view='commercial',

        clear_route='add_proposal'

    )

@app.route('/proposal/<int:proposal_id>')
def proposal_details(proposal_id):
    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):

        return redirect(
            url_for('dashboard')
        )
    proposal = Proposal.query.get_or_404(
        proposal_id
    )
    if not can_view_record(

        proposal.record_owner

    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )

    payable_amount, total_received, balance_due = get_proposal_payment_summary(proposal)

    payment_status = (
        'Pending' if total_received <= 0
        else 'Fully Paid' if total_received >= payable_amount
        else 'Partially Paid'
    )

    return render_template(
        'proposal_details.html',
        proposal=proposal,
        payable_amount=payable_amount,
        total_received=total_received,
        balance_due=balance_due,
        payment_status=payment_status,
        employees=User.query.order_by(
            User.full_name
        ).all(),
        today=date.today()
    )

def get_proposal_payment_summary(proposal, exclude_payment_id=None):
    total_amount = Decimal(str(proposal.total_amount or 0))
    discount = Decimal(str(proposal.discount or 0))

    taxable_amount = max(
        total_amount,
        Decimal('0')
    )

    gst_percentage = Decimal(
        str(proposal.gst_percentage or 0)
    )

    gst_multiplier = (
        Decimal('1') + (gst_percentage / Decimal('100'))
    )

    payable_amount = (
        taxable_amount * gst_multiplier
    ).quantize(
        Decimal('0.01'),
        rounding=ROUND_HALF_UP
    )

    payments_query = ProposalPaymentHistory.query.filter_by(
        proposal_id=proposal.proposal_id
    )

    if exclude_payment_id is not None:
        payments_query = payments_query.filter(
            ProposalPaymentHistory.payment_id != exclude_payment_id
        )

    total_received = sum(
        (Decimal(str(p.payment_amount)) for p in payments_query.all()),
        Decimal('0')
    )

    balance_due = max(payable_amount - total_received, Decimal('0'))

    return payable_amount, total_received, balance_due


@app.route('/add-proposal-payment/<int:proposal_id>', methods=['POST'])
def add_proposal_payment(proposal_id):
    if not has_access('ADMIN', 'SALES', 'COMMERCIALS'):
        return redirect(url_for('dashboard'))

    proposal = Proposal.query.get_or_404(proposal_id)

    if not can_view_record(proposal.record_owner):
        return redirect(url_for('dashboard'))

    try:
        payment_amount = Decimal(request.form.get('payment_amount', '0'))
        payment_amount = payment_amount.quantize(Decimal('0.01'))

        payment_date = date.fromisoformat(request.form.get('payment_date', ''))
        payment_mode = request.form.get('payment_mode', '').strip()
        collected_by = request.form.get('collected_by', '').strip()

        if payment_amount <= 0:
            raise ValueError("Payment amount must be greater than zero.")

        if not payment_mode or not collected_by:
            raise ValueError("Payment Mode and Collected By are required.")

        payable, received, balance = get_proposal_payment_summary(proposal)

        if payment_amount > balance:
            raise ValueError(
                f"Payment exceeds balance due of ?{balance:.2f}."
            )

        payment = ProposalPaymentHistory(
            proposal_id=proposal.proposal_id,
            payment_date=payment_date,
            payment_amount=payment_amount,
            payment_mode=payment_mode,
            transaction_reference=request.form.get('transaction_reference', '').strip(),
            remarks=(
                f"[{datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%d-%b-%y %I:%M %p')}] "
                f"{request.form.get('remarks', '').strip()}"
                if request.form.get('remarks', '').strip()
                else None
            ),
            created_by=session.get('username', 'Unknown'),
            collected_by=collected_by
        )

        db.session.add(payment)
        db.session.commit()
        flash("Proposal payment added successfully.", "success")

    except (ValueError, ArithmeticError) as e:
        db.session.rollback()
        flash(str(e), "danger")

    return redirect(url_for('proposal_details', proposal_id=proposal_id))


@app.route('/edit-proposal-payment/<int:payment_id>', methods=['POST'])
def edit_proposal_payment(payment_id):
    if not has_access('ADMIN', 'SALES', 'COMMERCIALS'):
        return redirect(url_for('dashboard'))

    payment = ProposalPaymentHistory.query.get_or_404(payment_id)
    proposal = Proposal.query.get_or_404(payment.proposal_id)

    if not can_view_record(proposal.record_owner):
        return redirect(url_for('dashboard'))

    try:
        payment_amount = Decimal(request.form.get('payment_amount', '0'))
        payment_amount = payment_amount.quantize(Decimal('0.01'))

        payment_date = date.fromisoformat(request.form.get('payment_date', ''))
        payment_mode = request.form.get('payment_mode', '').strip()
        collected_by = request.form.get('collected_by', '').strip()

        if payment_amount <= 0:
            raise ValueError("Payment amount must be greater than zero.")

        if not payment_mode or not collected_by:
            raise ValueError("Payment Mode and Collected By are required.")



        payable, received, balance = get_proposal_payment_summary(
            proposal, exclude_payment_id=payment.payment_id
        )

        if payment_amount > balance:
            raise ValueError(
                f"Payment exceeds balance due of ?{balance:.2f}."
            )

        payment.payment_date = payment_date
        payment.payment_amount = payment_amount
        payment.payment_mode = payment_mode
        payment.transaction_reference = request.form.get(
            'transaction_reference', ''
        ).strip()
        new_remarks = request.form.get(
            'new_remarks',
            ''
        ).strip()

        if new_remarks:
            timestamp = datetime.now(
                ZoneInfo('Asia/Kolkata')
            ).strftime('%d-%b-%y %I:%M %p')

            timestamped_remark = (
                f"[{timestamp}] {new_remarks}"
            )

            payment.remarks = (
                f"{payment.remarks.rstrip()}\n{timestamped_remark}"
                if payment.remarks and payment.remarks.strip()
                else timestamped_remark
            )
        payment.collected_by = collected_by

        db.session.commit()
        flash("Proposal payment updated successfully.", "success")

    except (ValueError, ArithmeticError) as e:
        db.session.rollback()
        flash(str(e), "danger")

    return redirect(url_for('proposal_details', proposal_id=proposal.proposal_id))


@app.route('/delete-proposal-payment/<int:payment_id>', methods=['POST'])
def delete_proposal_payment(payment_id):
    if not has_access('ADMIN', 'SALES', 'COMMERCIALS'):
        return redirect(url_for('dashboard'))

    payment = ProposalPaymentHistory.query.get_or_404(payment_id)
    proposal = Proposal.query.get_or_404(payment.proposal_id)

    if not can_view_record(proposal.record_owner):
        return redirect(url_for('dashboard'))

    db.session.delete(payment)
    db.session.commit()

    flash("Proposal payment deleted successfully.", "success")

    return redirect(url_for('proposal_details', proposal_id=proposal.proposal_id))

@app.route(
    '/generate-proposal-advance-receipt/<int:proposal_id>',
    methods=['POST']
)
def generate_proposal_advance_receipt(proposal_id):

    if not has_access('ADMIN', 'SALES', 'COMMERCIALS'):
        return redirect(url_for('dashboard'))

    proposal = Proposal.query.get_or_404(proposal_id)

    if not can_view_record(proposal.record_owner):
        return redirect(url_for('dashboard'))

    payment_id = request.form.get('payment_id')

    payment = ProposalPaymentHistory.query.filter_by(
        payment_id=payment_id,
        proposal_id=proposal.proposal_id
    ).first_or_404()

    receipt_no = request.form.get('receipt_no', '').strip()
    receipt_date = parse_date(request.form.get('receipt_date'))
    hsn_code = request.form.get('hsn_code', '').strip()

    if not receipt_no or not receipt_date or not hsn_code:
        flash("Please fill all receipt details.", "danger")
        return redirect(
            url_for('proposal_details', proposal_id=proposal_id)
        )

    payable_amount, total_received, balance_due = (
        get_proposal_payment_summary(proposal)
    )

    if payment.payment_amount is None:
        flash("Payment amount is missing.", "danger")
        return redirect(
            url_for('proposal_details', proposal_id=proposal_id)
        )

    payment_amount = Decimal(str(payment.payment_amount))
    rupees = int(payment_amount)
    paise = int(
        (payment_amount - Decimal(rupees)) * 100
    )

    amount_in_words = (
        num2words(rupees, lang='en_IN')
        .replace(',', '')
        .title()
        + ' Rupees'
    )

    if paise:
        amount_in_words += (
            ' And '
            + num2words(paise, lang='en_IN').title()
            + ' Paise'
        )

    amount_in_words += ' Only'

    template_path = os.path.join(
        app.root_path,
        'templates',
        'advance_receipt_template.docx'
    )

    doc = DocxTemplate(template_path)

    context = {
        'receipt_no': receipt_no,
        'receipt_date': receipt_date.strftime('%d-%m-%Y'),
        'hsn_code': hsn_code,
        'name': proposal.name,
        'address': proposal.site_address or '',
        'revenue': indian_format(proposal.total_amount or 0),
        'total_revenue': indian_format(payable_amount),
        'total_units': proposal.total_no_of_units or '',
        'amount_received': indian_format(payment.payment_amount),
        'amount_due': indian_format(balance_due),
        'amount_in_words': amount_in_words
    }

    doc.render(context)

    output_folder = os.path.join(
        app.root_path,
        'generated_proposal_advance_receipts'
    )

    os.makedirs(output_folder, exist_ok=True)

    filename = (
        f'Proposal_Advance_Receipt_{proposal.proposal_id}_'
        f'{payment.payment_id}_{receipt_no}.docx'
    )

    output_path = os.path.join(
        output_folder,
        filename
    )

    doc.save(output_path)

    return send_file(
        output_path,
        as_attachment=True
    )

@app.route(
    '/edit-proposal/<int:proposal_id>',
    methods=['GET', 'POST']
)
def edit_proposal(proposal_id):
    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):

        return redirect(
            url_for('dashboard')
        )
    proposal = Proposal.query.get_or_404(
        proposal_id
    )

    role = session.get('role')
    username = session.get('username')

    if role == 'ADMIN':
        pass

    elif role == 'COMMERCIALS':
        if not can_access_record(proposal.record_owner):
            return redirect(url_for('dashboard'))

    elif role == 'SALES':
        if not (
            proposal.record_owner == username
            or proposal.sales_executive == username
        ):
            return redirect(url_for('dashboard'))

    else:
        return redirect(url_for('dashboard'))

    if session.get(
        'role'
    ) == 'SALES':

        all_meetings = Meeting.query.filter_by(

            record_owner=session[
                'username'
            ]

        ).all()

    elif session.get(
        'role'
    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [
            user.username
            for user in commercial_users
        ]

        all_meetings = Meeting.query.filter(
            Meeting.record_owner.in_(
                usernames
            )
        ).all()

    else:

        all_meetings = Meeting.query.all()
    if session.get(
        'role'
    ) == 'SALES':

        all_drawings = Drawing.query.filter_by(

            record_owner=session[
                'username'
            ]

        ).all()

    elif session.get(
        'role'
    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [
            user.username
            for user in commercial_users
        ]

        all_drawings = Drawing.query.filter(
            Drawing.record_owner.in_(
                usernames
            )
        ).all()

    else:

        all_drawings = Drawing.query.all()

    if request.method == 'POST':

        required_fields = {
            'proposal_shared_by': 'Proposal Shared By',
            'date_of_last_followup': 'Date Of Last Followup',
            'next_to_call': 'Next To Call',
            'proposal_incharge': 'Proposal Incharge',
            'sales_executive': 'Sales Executive'
        }

        for field, label in required_fields.items():
            if not request.form.get(field, '').strip():
                flash(f'{label} is required.')
                return redirect(
                    url_for(
                        'edit_proposal',
                        proposal_id=proposal_id
                    )
                )
        incharge_users, sales_users = get_lead_assignment_users()
        shared_by_users = get_proposal_shared_by_users()
        valid_shared_by_users = {
            user.username for user in shared_by_users
        }
        valid_incharges = {
            user.username for user in incharge_users
        }

        valid_sales_users = {
            user.username for user in sales_users
        }

        proposal_incharge = request.form.get(
            'proposal_incharge', ''
        ).strip()

        sales_executive = request.form.get(
            'sales_executive', ''
        ).strip()
        proposal_shared_by = request.form.get(
            'proposal_shared_by', ''
        ).strip()

        if proposal_shared_by not in valid_shared_by_users:
            flash('Please select a valid Proposal Shared By.')
            return redirect(
                url_for(
                    'edit_proposal',
                    proposal_id=proposal_id
                )
            )
        if proposal_incharge not in valid_incharges:
            flash('Please select a valid Proposal Incharge.')
            return redirect(
                url_for(
                    'edit_proposal',
                    proposal_id=proposal_id
                )
            )

        if (
            sales_executive not in valid_sales_users
            and sales_executive not in (
                'Chirag',
                'Not Decided Yet'
            )
        ):
            flash('Please select a valid Sales Executive.')
            return redirect(
                url_for(
                    'edit_proposal',
                    proposal_id=proposal_id
                )
            )
        proposal.meeting_id = (
            int(request.form['meeting_id'])
            if request.form.get('meeting_id')
            else None
        )

        proposal.drawing_id = (
            int(request.form['drawing_id'])
            if request.form.get('drawing_id')
            else None
        )

        proposal.reference_no = request.form.get(
            'reference_no'
        )
        proposal.name = request.form.get(
            'name'
        )
        proposal.company_name = request.form.get(
            'company_name'
        ) or None
        proposal.phone_no_client = request.form.get(
            'phone_no_client'
        )
        proposal.source = request.form.get(
            'source'
        )
        proposal.type = request.form.get(
            'type'
        )
        proposal.reference_source_details = request.form.get(
            'reference_source_details'
        )
        proposal.phone_no_source = request.form.get(
            'phone_no_source'
        )
        proposal.contact_person = request.form.get(
            'contact_person'
        )
        proposal.phone_no_contact_person = request.form.get(
            'phone_no_contact_person'
        )
        proposal.email = request.form.get(
            'email'
        )
        proposal.site_address = request.form.get(
            'site_address'
        )
        proposal.state = request.form.get(
            'state'
        )
        proposal.total_area_sqft = (
            Decimal(request.form.get('total_area_sqft', '').strip())
            if request.form.get('total_area_sqft', '').strip()
            else None
        )

        proposal.type_of_units = request.form.get(
            'type_of_units'
        )

        proposal.product = request.form.get(
            'product'
        )

        proposal.cost_total_per_unit = request.form.get(
            'cost_total_per_unit'
        )

        proposal.no_of_monitors = (
            int(request.form['no_of_monitors'])
            if request.form.get('no_of_monitors')
            else None
        )

        proposal.cmc = request.form.get('cmc')

        proposal.area_covered = request.form.get(
            'area_covered'
        )

        proposal.area_not_covered = request.form.get(
            'area_not_covered'
        )

        proposal.no_of_mvd_units = (
            int(request.form['no_of_mvd_units'])
            if request.form.get('no_of_mvd_units')
            else None
        )

        proposal.no_of_mvd_max_units = (
            int(request.form['no_of_mvd_max_units'])
            if request.form.get('no_of_mvd_max_units')
            else None
        )

        proposal.per_unit_cost = (
            Decimal(request.form['per_unit_cost'])
            if request.form.get('per_unit_cost')
            else None
        )

        proposal.per_unit_cost_max_unit = (
            Decimal(request.form['per_unit_cost_max_unit'])
            if request.form.get('per_unit_cost_max_unit')
            else None
        )

        proposal.discount_per_unit = (
            Decimal(request.form['discount_per_unit'])
            if request.form.get('discount_per_unit')
            else None
        )

        proposal.discount_per_max_unit = (
            Decimal(request.form['discount_per_max_unit'])
            if request.form.get('discount_per_max_unit')
            else None
        )

        proposal.cmc_cost = (
            Decimal(request.form['cmc_cost'])
            if request.form.get('cmc_cost')
            else None
        )

        proposal.monitor_cost = (
            Decimal(request.form['monitor_cost'])
            if request.form.get('monitor_cost')
            else None
        )

        proposal.installation_cost = (
            Decimal(request.form['installation_cost'])
            if request.form.get('installation_cost')
            else None
        )

        proposal.cmc_starting_period = request.form.get(
            'cmc_starting_period'
        )

        proposal.gst_percentage = Decimal(
            request.form.get('gst_percentage') or '18'
        )


        if proposal.type_of_units == 'MVC Unit Only':

            proposal.no_of_mvd_max_units = None
            proposal.per_unit_cost_max_unit = None
            proposal.discount_per_max_unit = None

        elif proposal.type_of_units == 'MVC Max Unit':

            proposal.no_of_mvd_units = None
            proposal.per_unit_cost = None
            proposal.discount_per_unit = None

        elif proposal.type_of_units in ('', 'N/A', None):

            proposal.no_of_mvd_units = None
            proposal.no_of_mvd_max_units = None

            proposal.per_unit_cost = None
            proposal.per_unit_cost_max_unit = None

            proposal.discount_per_unit = None
            proposal.discount_per_max_unit = None


        proposal.total_no_of_units = (
            (proposal.no_of_mvd_units or 0)
            + (proposal.no_of_mvd_max_units or 0)
        )

        mvc_discount_total = (
            Decimal(str(proposal.no_of_mvd_units or 0))
            * Decimal(str(proposal.discount_per_unit or 0))
        )

        max_discount_total = (
            Decimal(str(proposal.no_of_mvd_max_units or 0))
            * Decimal(str(proposal.discount_per_max_unit or 0))
        )

        proposal.discount = (
            mvc_discount_total + max_discount_total
        )


        mvc_amount = (
            Decimal(str(proposal.no_of_mvd_units or 0))
            * Decimal(str(proposal.per_unit_cost or 0))
        ) - mvc_discount_total

        max_amount = (
            Decimal(str(proposal.no_of_mvd_max_units or 0))
            * Decimal(str(proposal.per_unit_cost_max_unit or 0))
        ) - max_discount_total

        installation_amount = (
            Decimal(str(proposal.total_no_of_units))
            * Decimal(str(proposal.installation_cost or 0))
        )

        monitor_amount = (
            Decimal(str(proposal.no_of_monitors or 0))
            * Decimal(str(proposal.monitor_cost or 0))
        )

        cmc_amount = Decimal('0')

        if (
            proposal.cmc == 'YES'
            and (
                proposal.cmc_starting_period or ''
            ).strip().lower() == '1st year'
        ):

            cmc_amount = Decimal(
                str(proposal.cmc_cost or 0)
            )


        proposal.total_amount = (
            mvc_amount
            + max_amount
            + installation_amount
            + monitor_amount
            + cmc_amount
        )

        proposal.final_amount = (
            proposal.total_amount
            * (
                Decimal('1')
                + proposal.gst_percentage / Decimal('100')
            )
        )

        proposal.proposal_prepared_by = request.form.get(
            'proposal_prepared_by'
        )
        proposal.proposal_shared_by = proposal_shared_by
        proposal.proposal_incharge = proposal_incharge

        proposal.sales_executive = sales_executive
        proposal.status = request.form.get(
            'status'
        )
        new_remarks = request.form.get(
            'new_remarks',
            ''
        ).strip()

        if new_remarks:
            timestamp = datetime.now(
                ZoneInfo('Asia/Kolkata')
            ).strftime('%d-%b-%y %I:%M %p')

            timestamped_remark = (
                f"[{timestamp}] {new_remarks}"
            )

            proposal.remarks = (
                f"{proposal.remarks.rstrip()}\n{timestamped_remark}"
                if proposal.remarks and proposal.remarks.strip()
                else timestamped_remark
            )
        date_of_proposal_sent = request.form.get(
            'date_of_proposal_sent'
        )
        if date_of_proposal_sent:

            proposal.date_of_proposal_sent = datetime.strptime(
                date_of_proposal_sent,
                '%Y-%m-%d'
            ).date()

        else:

            proposal.date_of_proposal_sent = None
        date_of_last_followup = request.form.get(
            'date_of_last_followup'
        )
        if date_of_last_followup:
            proposal.date_of_last_followup = datetime.strptime(
                date_of_last_followup,
                '%Y-%m-%d'
            ).date()

        else:
            proposal.date_of_last_followup = None
        next_to_call = request.form.get(
            'next_to_call'
        )
        if next_to_call:
            proposal.next_to_call = datetime.strptime(
                next_to_call,
                '%Y-%m-%d'
            ).date()
        else:
            proposal.next_to_call = None

        proposal.next_action = request.form.get(
            'next_action'
        )

        proposal_files = request.files.getlist(
            'proposal_files'
        )

        for file in proposal_files:

            if file and file.filename:

                filename = secure_filename(
                    file.filename
                )

                relative_path = (
                    'proposals/' +
                    filename
                )

                file.save(

                    os.path.join(

                        app.config[
                            'UPLOAD_FOLDER'
                        ],

                        relative_path

                    )

                )

                new_file = ProposalFile(

                    proposal_id=
                    proposal.proposal_id,

                    file_name=filename,

                    file_path=relative_path,

                    file_type=file.content_type

                )

                db.session.add(
                    new_file
                )
        db.session.flush()
        log_activity(

            'PROPOSAL',

            proposal.proposal_id,

            'UPDATED'

        )
        db.session.commit()
        return redirect(
            url_for(
                'add_proposal'
            )
        )
    incharge_users, sales_users = get_lead_assignment_users()
    shared_by_users = get_proposal_shared_by_users()

    return render_template(
        'edit_proposal.html',
        proposal=proposal,
        meetings=all_meetings,
        drawings=all_drawings,
        current_gst=float(proposal.gst_percentage or 18),
        incharge_users=incharge_users,
        sales_users=sales_users,
        shared_by_users=shared_by_users
    )

@app.route(
    '/request-delete-proposal/<int:proposal_id>',
    methods=['GET', 'POST']
)
def request_delete_proposal(proposal_id):

    proposal = Proposal.query.get_or_404(
        proposal_id
    )

    role = session.get('role')
    username = session.get('username')

    if role == 'ADMIN':
        pass

    elif role == 'COMMERCIALS':
        if not can_access_record(proposal.record_owner):
            return redirect(url_for('dashboard'))

    elif role == 'SALES':
        if not (
            proposal.record_owner == username
            or proposal.sales_executive == username
        ):
            return redirect(url_for('dashboard'))

    else:
        return redirect(url_for('dashboard'))

    # ADMIN -> DELETE DIRECTLY
    if session.get(
        'role'
    ) == 'ADMIN':

        try:

            db.session.delete(
                proposal
            )

            db.session.flush()

            log_activity(

                'PROPOSAL',

                proposal_id,

                'DELETED'

            )

            db.session.commit()

            flash(

                'Proposal deleted successfully.'

            )

        except Exception:

            db.session.rollback()

            flash(

                'Cannot delete this Proposal because it is linked with other records.'

            )

        return redirect(

            url_for(
                'add_proposal'
            )

        )

    # EMPLOYEE -> DELETE REQUEST
    if request.method == 'POST':

        delete_request = DeleteRequest(

            module_name='PROPOSAL',

            record_id=proposal_id,

            requested_by=session[
                'username'
            ],

            reason=request.form.get(
                'reason'
            )

        )

        db.session.add(
            delete_request
        )

        db.session.flush()

        log_activity(

            'PROPOSAL',

            proposal_id,

            'DELETE REQUESTED',

            request.form.get(
                'reason'
            )

        )

        db.session.commit()

        flash(
            'Delete request sent.'
        )

        return redirect(

            url_for(
                'add_proposal'
            )

        )

    return render_template(

        'delete_request.html',

        module='PROPOSAL',

        record_id=proposal_id

    )

@app.route(
    '/delete-proposal-file/<int:file_id>'
)
def delete_proposal_file(file_id):

    file_record = ProposalFile.query.get_or_404(
        file_id
    )

    proposal_id = file_record.proposal_id

    full_path = os.path.join(

        app.config[
            'UPLOAD_FOLDER'
        ],

        file_record.file_path

    )

    if os.path.exists(
        full_path
    ):

        os.remove(
            full_path
        )

    db.session.delete(
        file_record
    )

    db.session.commit()

    flash(

        'File deleted successfully.'

    )

    return redirect(

        url_for(

            'proposal_details',

            proposal_id=proposal_id

        )

    )

@app.route('/add-sales',
           methods=['GET','POST'])
def add_sales():
    if not has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )
    if request.method == 'POST':

        proposal_id=(
            int(request.form['proposal_id'])
            if request.form.get('proposal_id')
            else None
        )

        name = request.form.get(
            'name'
        )

        reference_no = request.form.get(
            'reference_no'
        )

        source = request.form.get(
            'source'
        )

        address = request.form.get(
            'address'
        )

        contact_no = request.form.get(
            'contact_no'
        )

        email_id = request.form.get(
            'email_id'
        )

        project_stage = request.form.get(
            'project_stage'
        )

        moc = request.form.get(
            'moc'
        )

        next_action = request.form.get(
            'next_action'
        )

        sales_person = request.form.get(
            'sales_person'
        )

        price = Decimal(request.form.get('price_of_units') or 0)

        cmc = Decimal(request.form.get('first_year_cmc') or 0)

        installation = Decimal(request.form.get('installation') or 0)

        sensor_cost = Decimal(request.form.get('sensor_cost') or 0)

        total_sensor = Decimal(request.form.get('total_sensor') or 0)

        discount = Decimal(request.form.get('discount') or 0)

        revenue = (
            price +
            cmc +
            installation +
            (total_sensor * sensor_cost) -
            discount
        )

        total_revenue = revenue * Decimal("1.18")

        sales = SalesPipeline(
            proposal_id=proposal_id,

            name=name,

            reference_no=reference_no,

            source=source,

            address=address,

            contact_no=contact_no,

            email_id=email_id,

            project_stage=project_stage,

            moc=moc,

            next_action=next_action,

            sales_person=sales_person,

            project_type=request.form.get('project_type'),

            category=request.form.get('category'),

            site_incharge=request.form.get('site_incharge'),

            site_incharge_contact=request.form.get('site_incharge_contact'),

            first_contact=datetime.strptime(request.form.get('first_contact'), '%Y-%m-%d').date() if request.form.get('first_contact') else None,

            last_contact=datetime.strptime(request.form.get('last_contact'), '%Y-%m-%d').date() if request.form.get('last_contact') else None,

            followup_date=datetime.strptime(request.form.get('followup_date'), '%Y-%m-%d').date() if request.form.get('followup_date') else None,

            no_of_site_visits = (
                int(request.form['no_of_site_visits'])
                if request.form.get('no_of_site_visits')
                else None
            ),

            area_covered=(
                Decimal(request.form['area_covered'])
                if request.form.get('area_covered')
                else None
            ),

            total_units = (
                int(request.form['total_units'])
                if request.form.get('total_units')
                else None
            ),

            price_of_units=(
                Decimal(request.form['price_of_units'])
                if request.form.get('price_of_units')
                else None
            ),

            first_year_cmc=(
                Decimal(request.form['first_year_cmc'])
                if request.form.get('first_year_cmc')
                else None
            ),

            installation=(
                Decimal(request.form['installation'])
                if request.form.get('installation')
                else None
            ),

            total_sensor=request.form.get('total_sensor'),

            sensor_cost=(
                Decimal(request.form['sensor_cost'])
                if request.form.get('sensor_cost')
                else None
            ),

            discount=request.form.get('discount'),

            revenue=revenue,

            amount_received=0,

            amount_due=total_revenue,

            total_revenue=total_revenue,

            gst_no=request.form.get('gst_no'),

            cmc_onwards=(
                Decimal(request.form['cmc_onwards'])
                if request.form.get('cmc_onwards')
                else None
            ),

            total_cmc=(
                Decimal(request.form['total_cmc'])
                if request.form.get('total_cmc')
                else None
            ),
            record_owner=session[
                'username'
            ]
        )

        db.session.add(
            sales
        )
        db.session.flush()


        log_activity(

            'SALES',

            sales.sales_id,

            'CREATED'

        )
        db.session.commit()

        return redirect(
            url_for(
                'add_sales'
            )
        )

    search=request.args.get(
        'search'
    )
    if session.get(
        'role'
    ) == 'SALES':

        base_query = SalesPipeline.query.filter_by(

            record_owner=session[
                'username'
            ]

        )

    elif session.get(
        'role'
    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [
            user.username
            for user in commercial_users
        ]

        base_query = SalesPipeline.query.filter(

            SalesPipeline.record_owner.in_(
                usernames
            )

        )

    else:

        base_query = SalesPipeline.query

    if search:

        all_sales = base_query.filter(

            or_(

                SalesPipeline.name.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.reference_no.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.project_stage.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.moc.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.source.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.next_action.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.address.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.contact_no.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.project_type.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.category.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.email_id.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.site_incharge.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.site_incharge_contact.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.gst_no.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.sales_person.ilike(
                    f'%{search}%'
                )

            )

        ).all()

    else:

        all_sales = base_query.all()
    if session.get(
        'role'
    ) == 'SALES':

        all_proposals = Proposal.query.filter_by(

            record_owner=session[
                'username'
            ]

        ).all()

    elif session.get(
        'role'
    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [
            user.username
            for user in commercial_users
        ]

        all_proposals = Proposal.query.filter(

            Proposal.record_owner.in_(
                usernames
            )

        ).all()

    else:

        all_proposals = Proposal.query.all()

    return render_template(

        'add_sales.html',

        sales=all_sales,

        proposals=all_proposals,



        admin_view=session.get(
            'role'
        ) == 'ADMIN'

    )

@app.route('/sales/<int:sales_id>')
def sales_details(sales_id):
    if not has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )
    sale = SalesPipeline.query.get_or_404(
        sales_id
    )
    payments = PaymentHistory.query.filter_by(

        sales_id=sale.sales_id

    ).order_by(

        PaymentHistory.payment_date.desc(),

        PaymentHistory.payment_id.desc()

    ).all()
    if not can_view_record(

        sale.record_owner

    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )
    return render_template(

        'sales_details.html',

        sale=sale,

        payments=payments,

        today=date.today()

    )

@app.route(
    '/edit-sales/<int:sales_id>',
    methods=['GET', 'POST']
)
def edit_sales(sales_id):
    if not has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )
    sales = SalesPipeline.query.get_or_404(
        sales_id
    )
    payments = PaymentHistory.query.filter_by(

        sales_id=sales.sales_id

    ).order_by(

        PaymentHistory.payment_date.desc(),

        PaymentHistory.payment_id.desc()

    ).all()
    if not can_access_record(

        sales.record_owner

    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )
    if session.get(
        'role'
    ) == 'SALES':

        all_proposals = Proposal.query.filter_by(

            record_owner=session[
                'username'
            ]

        ).all()

    elif session.get(
        'role'
    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [
            user.username
            for user in commercial_users
        ]

        all_proposals = Proposal.query.filter(

            Proposal.record_owner.in_(
                usernames
            )

        ).all()

    else:

        all_proposals = Proposal.query.all()

    if request.method == 'POST':

        sales.proposal_id = (
            int(request.form['proposal_id'])
            if request.form.get('proposal_id')
            else None
        )

        sales.name = request.form.get(
            'name'
        )

        sales.reference_no = request.form.get(
            'reference_no'
        )

        sales.source = request.form.get(
            'source'
        )

        sales.address = request.form.get(
            'address'
        )

        sales.contact_no = request.form.get(
            'contact_no'
        )

        sales.email_id = request.form.get(
            'email_id'
        )

        sales.project_stage = request.form.get(
            'project_stage'
        )

        sales.moc = request.form.get(
            'moc'
        )

        sales.next_action = request.form.get(
            'next_action'
        )

        sales.sales_person = request.form.get(
            'sales_person'
        )

        sales.project_type = request.form.get(
            'project_type'
        )

        sales.category = request.form.get(
            'category'
        )

        sales.site_incharge = request.form.get(
            'site_incharge'
        )

        sales.site_incharge_contact = request.form.get(
            'site_incharge_contact'
        )

        sales.first_contact = (
            datetime.strptime(
                request.form.get(
                    'first_contact'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'first_contact'
            )
            else None
        )

        sales.last_contact = (
            datetime.strptime(
                request.form.get(
                    'last_contact'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'last_contact'
            )
            else None
        )

        sales.followup_date = (
            datetime.strptime(
                request.form.get(
                    'followup_date'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'followup_date'
            )
            else None
        )

        sales.no_of_site_visits = (
            int(request.form['no_of_site_visits'])
            if request.form.get('no_of_site_visits')
            else None
        )

        sales.area_covered=(
            Decimal(request.form['area_covered'])
            if request.form.get('area_covered')
            else None
        )

        sales.total_units = (
            int(request.form['total_units'])
            if request.form.get('total_units')
            else None
        )

        sales.price_of_units=(
            Decimal(request.form['price_of_units'])
            if request.form.get('price_of_units')
            else None
        )
        sales.first_year_cmc=(
            Decimal(request.form['first_year_cmc'])
            if request.form.get('first_year_cmc')
            else None
        )

        sales.installation=(
            Decimal(request.form['installation'])
            if request.form.get('installation')
            else None
        )

        sales.total_sensor = request.form.get(
            'total_sensor'
        )

        sales.sensor_cost=(
            Decimal(request.form['sensor_cost'])
            if request.form.get('sensor_cost')
            else None
        )

        sales.discount=(
            Decimal(request.form['discount'])
            if request.form.get('discount')
            else None
        )

        price = Decimal(request.form.get('price_of_units') or 0)

        cmc = Decimal(request.form.get('first_year_cmc') or 0)

        installation = Decimal(request.form.get('installation') or 0)

        sensor_cost = Decimal(request.form.get('sensor_cost') or 0)

        total_sensor = Decimal(request.form.get('total_sensor') or 0)

        discount = Decimal(request.form.get('discount') or 0)

        revenue = (
            price +
            cmc +
            installation +
            (total_sensor * sensor_cost) -
            discount
        )

        total_revenue = revenue * Decimal("1.18")

        sales.revenue = revenue

        sales.total_revenue = total_revenue

        sales.gst_no = request.form.get(
            'gst_no'
        )

        sales.cmc_onwards=(
            Decimal(request.form['cmc_onwards'])
            if request.form.get('cmc_onwards')
            else None
        )

        sales.total_cmc=(
            Decimal(request.form['total_cmc'])
            if request.form.get('total_cmc')
            else None
        )

        total_received = db.session.query(

            db.func.coalesce(

                db.func.sum(

                    PaymentHistory.payment_amount

                ),

                0

            )

        ).filter(

            PaymentHistory.sales_id == sales.sales_id

        ).scalar()

        sales.amount_received = total_received

        sales.amount_due = Decimal(

            sales.total_revenue or 0

        ) - Decimal(

            total_received or 0

        )

        db.session.flush()
        log_activity(

            'SALES',

            sales.sales_id,

            'UPDATED'

        )
        db.session.commit()

        return redirect(
            url_for(
                'add_sales'
            )
        )

    return render_template(

        'edit_sales.html',

        sales=sales,

        proposals=all_proposals,

        payments=payments,

        today=date.today()

    )

@app.route(
    '/request-delete-sales/<int:sales_id>',
    methods=['GET', 'POST']
)
def request_delete_sales(sales_id):

    sales = SalesPipeline.query.get_or_404(
        sales_id
    )

    # ADMIN -> DELETE DIRECTLY
    if session.get(
        'role'
    ) == 'ADMIN':

        try:

            db.session.delete(
                sales
            )

            db.session.flush()

            log_activity(

                'SALES',

                sales_id,

                'DELETED'

            )

            db.session.commit()

            flash(

                'Sales record deleted successfully.'

            )

        except Exception:

            db.session.rollback()

            flash(

                'Cannot delete this Sales record because it is linked with other records.'

            )

        return redirect(

            url_for(
                'add_sales'
            )

        )

    # EMPLOYEE -> DELETE REQUEST
    if request.method == 'POST':

        delete_request = DeleteRequest(

            module_name='SALES',

            record_id=sales_id,

            requested_by=session[
                'username'
            ],

            reason=request.form.get(
                'reason'
            )

        )

        db.session.add(
            delete_request
        )

        db.session.flush()

        log_activity(

            'SALES',

            sales_id,

            'DELETE REQUESTED',

            request.form.get(
                'reason'
            )

        )

        db.session.commit()

        flash(
            'Delete request sent.'
        )

        return redirect(

            url_for(
                'add_sales'
            )

        )

    return render_template(

        'delete_request.html',

        module='SALES',

        record_id=sales_id

    )

@app.route(
    '/add-payment/<int:sales_id>',
    methods=['POST']
)
def add_payment(
    sales_id
):

    if not has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    ):
        return redirect(
            url_for(
                'dashboard'
            )
        )

    sale = SalesPipeline.query.get_or_404(
        sales_id
    )

    payment = PaymentHistory(

        sales_id=sale.sales_id,

        payment_date=datetime.strptime(
            request.form['payment_date'],
            '%Y-%m-%d'
        ).date(),

        payment_amount=request.form['payment_amount'],

        payment_mode=request.form['payment_mode'],

        transaction_reference=request.form.get(
            'transaction_reference'
        ),

        remarks=(
            f"[{datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%d-%b-%y %I:%M %p')}] "
            f"{request.form.get('remarks', '').strip()}"
            if request.form.get('remarks', '').strip()
            else None
        ),

        created_by=session.get(
            'username'
        )

    )

    db.session.add(
        payment
    )

    db.session.flush()

    total_received = db.session.query(

        db.func.coalesce(

            db.func.sum(

                PaymentHistory.payment_amount

            ),

            0

        )

    ).filter(

        PaymentHistory.sales_id == sale.sales_id

    ).scalar()

    sale.amount_received = total_received

    sale.amount_due = (

        sale.total_revenue or 0

    ) - (

        total_received or 0

    )

    db.session.commit()

    flash(
        'Payment added successfully.',
        'success'
    )

    return redirect(

        url_for(

            'edit_sales',

            sales_id=sale.sales_id

        )

    )

@app.route(
    '/edit-payment/<int:payment_id>',
    methods=['POST']
)
def edit_payment(payment_id):

    if not has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    ):
        return redirect(
            url_for('dashboard')
        )

    payment = PaymentHistory.query.get_or_404(
        payment_id
    )

    sale = payment.sale

    if not can_access_record(
        sale.record_owner
    ):
        return redirect(
            url_for('dashboard')
        )

    payment.payment_date = datetime.strptime(
        request.form.get('payment_date'),
        '%Y-%m-%d'
    ).date()

    payment.payment_amount = request.form.get(
        'payment_amount'
    )

    payment.payment_mode = request.form.get(
        'payment_mode'
    )

    payment.transaction_reference = request.form.get(
        'transaction_reference'
    )

    new_remarks = request.form.get(
        'new_remarks',
        ''
    ).strip()

    if new_remarks:
        timestamp = datetime.now(
            ZoneInfo('Asia/Kolkata')
        ).strftime('%d-%b-%y %I:%M %p')

        timestamped_remark = (
            f"[{timestamp}] {new_remarks}"
        )

        payment.remarks = (
            f"{payment.remarks.rstrip()}\n{timestamped_remark}"
            if payment.remarks and payment.remarks.strip()
            else timestamped_remark
        )

    total_received = db.session.query(
        db.func.coalesce(
            db.func.sum(
                PaymentHistory.payment_amount
            ),
            0
        )
    ).filter(
        PaymentHistory.sales_id == sale.sales_id
    ).scalar()

    sale.amount_received = total_received

    sale.amount_due = (
        sale.total_revenue
        -
        total_received
    )

    db.session.commit()

    flash('Payment updated.')

    return redirect(
        url_for(
            'edit_sales',
            sales_id=sale.sales_id
        )
    )


@app.route(
    '/delete-payment/<int:payment_id>',
    methods=['POST']
)
def delete_payment(payment_id):

    if not has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    ):
        return redirect(
            url_for('dashboard')
        )

    payment = PaymentHistory.query.get_or_404(
        payment_id
    )

    sale = payment.sale

    if not can_access_record(
        sale.record_owner
    ):
        return redirect(
            url_for('dashboard')
        )

    db.session.delete(payment)

    db.session.flush()

    total_received = db.session.query(
        db.func.coalesce(
            db.func.sum(
                PaymentHistory.payment_amount
            ),
            0
        )
    ).filter(
        PaymentHistory.sales_id == sale.sales_id
    ).scalar()

    sale.amount_received = total_received

    sale.amount_due = (
        sale.total_revenue or 0
    ) - (
        total_received or 0
    )

    db.session.commit()

    flash(
        'Payment deleted successfully.',
        'success'
    )

    return redirect(
        url_for(
            'edit_sales',
            sales_id=sale.sales_id
        )
    )


@app.route('/add-invoice',
           methods=['GET','POST'])
def add_invoice():
    if not has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )
    if request.method == 'POST':

        sales_id = (
            int(request.form['sales_id'])
            if request.form.get('sales_id')
            else None
        )

        doi_input = request.form.get(
            'doi'
        )

        if doi_input:

            doi = datetime.strptime(
                doi_input,
                '%Y-%m-%d'
            ).date()

        else:

            doi = None

        invoice_no = request.form.get(
            'invoice_no'
        )

        name = request.form.get(
            'name'
        )

        gst_no = request.form.get(
            'gst_no'
        )

        product_sold = request.form.get(
            'product_sold'
        )



        total_units = (
            int(request.form['total_units'])
            if request.form.get('total_units')
            else None
        )

        price_of_units = (
            Decimal(request.form['price_of_units'])
            if request.form.get('price_of_units')
            else None
        )

        first_year_cmc = (
            Decimal(request.form['first_year_cmc'])
            if request.form.get('first_year_cmc')
            else None
        )

        installation = (
            Decimal(request.form['installation'])
            if request.form.get('installation')
            else None
        )

        total_sensor = (
            int(request.form['total_sensor'])
            if request.form.get('total_sensor')
            else None
        )

        sensor_cost = (
            Decimal(request.form['sensor_cost'])
            if request.form.get('sensor_cost')
            else None
        )

        revenue = (
            Decimal(request.form['revenue'])
            if request.form.get('revenue')
            else None
        )

        total_revenue = (
            Decimal(request.form['total_revenue'])
            if request.form.get('total_revenue')
            else None
        )





        invoice = Invoice(

            sales_id=sales_id,

            name=name,

            doi=doi,

            invoice_no=invoice_no,

            gst_no=gst_no,

            product_sold=product_sold,

            total_units=total_units,

            price_of_units=price_of_units,

            first_year_cmc=first_year_cmc,

            installation=installation,

            total_sensor=total_sensor,

            sensor_cost=sensor_cost,

            revenue=revenue,

            total_revenue=total_revenue,


            record_owner=session[
                'username'
            ]
        )

        db.session.add(
            invoice
        )
        db.session.flush()
        invoice_files = request.files.getlist(
            'invoice_files'
        )

        for file in invoice_files:

            if file and file.filename:

                filename = secure_filename(
                    file.filename
                )

                relative_path = (
                    'invoices/' +
                    filename
                )

                file.save(

                    os.path.join(

                        app.config[
                            'UPLOAD_FOLDER'
                        ],

                        relative_path

                    )

                )

                new_file = InvoiceFile(

                    invoice_id=
                    invoice.invoice_id,

                    file_name=filename,

                    file_path=relative_path,

                    file_type=file.content_type

                )

                db.session.add(
                    new_file
                )
        log_activity(

            'INVOICE',

            invoice.invoice_id,

            'CREATED'

        )
        db.session.commit()

        return redirect(
            url_for(
                'add_invoice'
            )
        )

    search=request.args.get(
        'search'
    )
    start_date = request.args.get(
        'start_date'
    )

    end_date = request.args.get(
        'end_date'
    )
    if session.get(
        'role'
    ) == 'SALES':

        base_query = Invoice.query.filter_by(

            record_owner=session[
                'username'
            ]

        )

    elif session.get(
        'role'
    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [
            user.username
            for user in commercial_users
        ]

        base_query = Invoice.query.filter(

            Invoice.record_owner.in_(
                usernames
            )

        )

    else:

        base_query = Invoice.query

    if search:

        base_query = base_query.filter(

            or_(

                Invoice.name.ilike(
                    f'%{search}%'
                ),

                Invoice.invoice_no.ilike(
                    f'%{search}%'
                ),

                Invoice.gst_no.ilike(
                    f'%{search}%'
                ),

                Invoice.product_sold.ilike(
                    f'%{search}%'
                )

            )

        )

    if start_date:

        base_query = base_query.filter(

            Invoice.doi >= start_date

        )

    if end_date:

        base_query = base_query.filter(

            Invoice.doi <= end_date

        )

    all_invoices = base_query.order_by(

    Invoice.invoice_id.desc()

).all()

    if session.get(
        'role'
    ) == 'SALES':

        all_sales = SalesPipeline.query.filter_by(

            record_owner=session[
                'username'
            ]

        ).all()

    elif session.get(
        'role'
    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [
            user.username
            for user in commercial_users
        ]

        all_sales = SalesPipeline.query.filter(

            SalesPipeline.record_owner.in_(
                usernames
            )

        ).all()

    else:

        all_sales = SalesPipeline.query.all()

    return render_template(

        'add_invoice.html',

        invoices=all_invoices,

        sales=all_sales,

        search=search,

        start_date=start_date,

        end_date=end_date,

        page_view='my',

        clear_route='add_invoice',

        admin_view=session.get(
            'role'
        ) == 'ADMIN'

    )

@app.route('/invoice/<int:invoice_id>')
def invoice_details(invoice_id):
    if not has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )
    invoice = Invoice.query.get_or_404(
        invoice_id
    )
    if not can_view_record(

        invoice.record_owner

    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )
    return render_template(
        'invoice_details.html',
        invoice=invoice

    )

@app.route(
    '/edit-invoice/<int:invoice_id>',
    methods=['GET', 'POST']
)
def edit_invoice(invoice_id):
    if not has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )
    invoice = Invoice.query.get_or_404(
        invoice_id
    )
    if not can_access_record(

        invoice.record_owner

    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )
    if session.get(
        'role'
    ) == 'SALES':

        all_sales = SalesPipeline.query.filter_by(

            record_owner=session[
                'username'
            ]

        ).all()

    elif session.get(
        'role'
    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [
            user.username
            for user in commercial_users
        ]

        all_sales = SalesPipeline.query.filter(

            SalesPipeline.record_owner.in_(
                usernames
            )

        ).all()

    else:

        all_sales = SalesPipeline.query.all()

    if request.method == 'POST':
        invoice.sales_id = (
            int(request.form['sales_id'])
            if request.form.get('sales_id')
            else None
        )

        doi_input = request.form.get(
            'doi'
        )

        if doi_input:

            invoice.doi = datetime.strptime(
                doi_input,
                '%Y-%m-%d'
            ).date()

        else:

            invoice.doi = None

        invoice.invoice_no = request.form.get(
            'invoice_no'
        )

        invoice.name = request.form.get(
            'name'
        )

        invoice.gst_no = request.form.get(
            'gst_no'
        )

        invoice.product_sold = request.form.get(
            'product_sold'
        )

        invoice.total_units = (
            int(request.form['total_units'])
            if request.form.get('total_units')
            else None
        )

        invoice.price_of_units = (
            Decimal(request.form['price_of_units'])
            if request.form.get('price_of_units')
            else None
        )

        invoice.first_year_cmc = (
            Decimal(request.form['first_year_cmc'])
            if request.form.get('first_year_cmc')
            else None
        )
        invoice.installation = (
            Decimal(request.form['installation'])
            if request.form.get('installation')
            else None
        )
        invoice.total_sensor = (
            int(request.form['total_sensor'])
            if request.form.get('total_sensor')
            else None
        )
        invoice.sensor_cost = (
            Decimal(request.form['sensor_cost'])
            if request.form.get('sensor_cost')
            else None
        )
        invoice.revenue = (
            Decimal(request.form['revenue'])
            if request.form.get('revenue')
            else None
        )
        invoice.total_revenue = (
            Decimal(request.form['total_revenue'])
            if request.form.get('total_revenue')
            else None
        )
        invoice_files = request.files.getlist(
            'invoice_files'
        )

        for file in invoice_files:

            if file and file.filename:

                filename = secure_filename(
                    file.filename
                )

                relative_path = (
                    'invoices/' +
                    filename
                )

                file.save(

                    os.path.join(

                        app.config[
                            'UPLOAD_FOLDER'
                        ],

                        relative_path

                    )

                )

                new_file = InvoiceFile(

                    invoice_id=
                    invoice.invoice_id,

                    file_name=filename,

                    file_path=relative_path,

                    file_type=file.content_type

                )

                db.session.add(
                    new_file
                )
        db.session.flush()
        log_activity(

            'INVOICE',

            invoice.invoice_id,

            'UPDATED'

        )
        db.session.commit()

        return redirect(
            url_for(
                'add_invoice'
            )
        )

    return render_template(
        'edit_invoice.html',
        invoice=invoice,
        sales=all_sales
    )

@app.route(
    '/request-delete-invoice/<int:invoice_id>',
    methods=['GET', 'POST']
)
def request_delete_invoice(invoice_id):

    invoice = Invoice.query.get_or_404(
        invoice_id
    )

    # ADMIN -> DELETE DIRECTLY
    if session.get(
        'role'
    ) == 'ADMIN':

        try:

            db.session.delete(
                invoice
            )

            db.session.flush()

            log_activity(

                'INVOICE',

                invoice_id,

                'DELETED'

            )

            db.session.commit()

            flash(

                'Invoice deleted successfully.'

            )

        except Exception:

            db.session.rollback()

            flash(

                'Cannot delete this Invoice because it is linked with other records.'

            )

        return redirect(

            url_for(
                'add_invoice'
            )

        )

    # EMPLOYEE -> DELETE REQUEST
    if request.method == 'POST':

        delete_request = DeleteRequest(

            module_name='INVOICE',

            record_id=invoice_id,

            requested_by=session[
                'username'
            ],

            reason=request.form.get(
                'reason'
            )

        )

        db.session.add(
            delete_request
        )

        db.session.flush()

        log_activity(

            'INVOICE',

            invoice_id,

            'DELETE REQUESTED',

            request.form.get(
                'reason'
            )

        )

        db.session.commit()

        flash(
            'Delete request sent.'
        )

        return redirect(

            url_for(
                'add_invoice'
            )

        )

    return render_template(

        'delete_request.html',

        module='INVOICE',

        record_id=invoice_id

    )

@app.route(
    '/delete-invoice-file/<int:file_id>'
)
def delete_invoice_file(file_id):

    file_record = InvoiceFile.query.get_or_404(
        file_id
    )

    invoice_id = file_record.invoice_id

    full_path = os.path.join(

        app.config[
            'UPLOAD_FOLDER'
        ],

        file_record.file_path

    )

    if os.path.exists(
        full_path
    ):

        os.remove(
            full_path
        )

    db.session.delete(
        file_record
    )

    db.session.commit()

    flash(
        'File deleted successfully.'
    )

    return redirect(

        url_for(

            'invoice_details',

            invoice_id=invoice_id

        )

    )

@app.route(
    '/add-installation',
    methods=['GET', 'POST']
)
def add_installation():

    if not has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )

    if request.method == 'POST':

        installation = Installation(


            client_name=request.form.get(
                'client_name'
            ),

            address=request.form.get(
                'address'
            ),

            installation_for=request.form.get(
                'installation_for'
            ),

            piping_type=request.form.get(
                'piping_type'
            ),

            machine_position=request.form.get(
                'machine_position'
            ),

            installation_status=request.form.get(
                'installation_status'
            ),

            installation_notes=request.form.get(
                'installation_notes'
            ),

            created_by=session[
                'username'
            ],
            record_owner=session[
                'username'
            ],

        )

        db.session.add(
            installation
        )

        db.session.flush()
        diffuser_files = request.files.getlist(
            'diffuser_files'
        )

        machine_files = request.files.getlist(
            'machine_files'
        )
        for file in diffuser_files:

            if file and file.filename:

                filename = secure_filename(
                    file.filename
                )

                file_path = (
                    'installations/' +
                    filename
                )

                file.save(

                    os.path.join(

                        app.config[
                            'UPLOAD_FOLDER'
                        ],

                        file_path

                    )

                )

                installation_file = InstallationFile(

                    installation_id=
                        installation.installation_id,

                    file_name=
                        filename,

                    file_path=
                        file_path,

                    file_type=
                        'DIFFUSER'

                )

                db.session.add(
                    installation_file
                )
        for file in machine_files:

            if file and file.filename:

                filename = secure_filename(
                    file.filename
                )

                file_path = (
                    'installations/' +
                    filename
                )

                file.save(

                    os.path.join(

                        app.config[
                            'UPLOAD_FOLDER'
                        ],

                        file_path

                    )

                )

                installation_file = InstallationFile(

                    installation_id=
                        installation.installation_id,

                    file_name=
                        filename,

                    file_path=
                        file_path,

                    file_type=
                        'MACHINE'

                )

                db.session.add(
                    installation_file
                )
        cutting_types = request.form.getlist(
            'cutting_type[]'
        )

        core_sizes = request.form.getlist(
            'core_size[]'
        )

        glass_sizes = request.form.getlist(
            'glass_size[]'
        )

        quantities = request.form.getlist(
            'quantity[]'
        )

        for i in range(
            len(cutting_types)
        ):

            if cutting_types[i] == 'Core Cutting':

                cutting_size = core_sizes[i]

            else:

                cutting_size = glass_sizes[i]

            cutting = InstallationCutting(

                installation_id=
                    installation.installation_id,

                cutting_type=
                    cutting_types[i],

                size=
                    cutting_size,

                quantity=
                    int(
                        quantities[i]
                    )

            )

            db.session.add(
                cutting
            )
        log_activity(

            'INSTALLATION',

            installation.installation_id,

            'CREATED'

        )

        db.session.commit()

        return redirect(
            url_for(
                'add_installation'
            )
        )

    search = request.args.get(
        'search'
    )

    query = Installation.query

    if search:

        query = query.filter(

            or_(

                Installation.client_name.ilike(
                    f'%{search}%'
                ),

                Installation.address.ilike(
                    f'%{search}%'
                ),

                Installation.installation_for.ilike(
                    f'%{search}%'
                ),

                Installation.piping_type.ilike(
                    f'%{search}%'
                ),

                Installation.machine_position.ilike(
                    f'%{search}%'
                ),

                Installation.installation_status.ilike(
                    f'%{search}%'
                )

            )

        )

    installations = query.order_by(

        Installation.created_on.asc()

    ).all()



    return render_template(

        'add_installation.html',

        installations=installations,



        search=search,

        admin_view=session.get(
            'role'
        ) == 'ADMIN'

    )

@app.route(
    '/installation/<int:installation_id>'
)
def installation_details(
    installation_id
):

    if not has_access(

        'ADMIN',
        'SALES',
        'COMMERCIALS'

    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )

    installation = Installation.query.get_or_404(

        installation_id

    )

    diffuser_files = InstallationFile.query.filter_by(
        installation_id=installation_id,
        file_type='DIFFUSER'
    ).all()

    machine_files = InstallationFile.query.filter_by(
        installation_id=installation_id,
        file_type='MACHINE'
    ).all()

    cuttings = InstallationCutting.query.filter_by(

        installation_id=installation_id

    ).all()

    return render_template(

        'installation_details.html',

        installation=installation,

        diffuser_files=diffuser_files,

        machine_files=machine_files,

        cuttings=cuttings

    )

@app.route(
    '/edit-installation/<int:installation_id>',
    methods=['GET', 'POST']
)
def edit_installation(
    installation_id
):

    if not has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )

    installation = Installation.query.get_or_404(
        installation_id
    )



    cuttings = InstallationCutting.query.filter_by(
        installation_id=installation_id
    ).all()

    diffuser_files = InstallationFile.query.filter_by(
        installation_id=installation_id,
        file_type='DIFFUSER'
    ).all()

    machine_files = InstallationFile.query.filter_by(
        installation_id=installation_id,
        file_type='MACHINE'
    ).all()

    if request.method == 'POST':

        installation.client_name = request.form.get(
            'client_name'
        )

        installation.address = request.form.get(
            'address'
        )

        installation.installation_for = request.form.get(
            'installation_for'
        )

        installation.piping_type = request.form.get(
            'piping_type'
        )

        installation.machine_position = request.form.get(
            'machine_position'
        )

        installation.installation_status = request.form.get(
            'installation_status'
        )

        installation.installation_notes = request.form.get(
            'installation_notes'
        )

        files_to_delete = request.form.getlist(
            'delete_files'
        )

        for file_id in files_to_delete:

            file_record = InstallationFile.query.get(
                file_id
            )

            if file_record:

                try:

                    os.remove(
                        os.path.join(
                            app.config[
                                'UPLOAD_FOLDER'
                            ],
                            file_record.file_path
                        )
                    )

                except:

                    pass

                db.session.delete(
                    file_record
                )

        InstallationCutting.query.filter_by(
            installation_id=installation_id
        ).delete()

        cutting_types = request.form.getlist(
            'cutting_type[]'
        )

        core_sizes = request.form.getlist(
            'core_size[]'
        )

        glass_sizes = request.form.getlist(
            'glass_size[]'
        )

        quantities = request.form.getlist(
            'quantity[]'
        )

        for i in range(
            len(cutting_types)
        ):

            if cutting_types[i] == 'Core Cutting':

                cutting_size = core_sizes[i]

            else:

                cutting_size = glass_sizes[i]

            db.session.add(

                InstallationCutting(

                    installation_id=
                        installation_id,

                    cutting_type=
                        cutting_types[i],

                    size=
                        cutting_size,

                    quantity=
                        int(
                            quantities[i]
                        )

                )

            )
        diffuser_uploads = request.files.getlist(
            'diffuser_files'
        )

        for file in diffuser_uploads:

            if file and file.filename:

                filename = secure_filename(
                    file.filename
                )

                file_path = (
                    'installations/' +
                    filename
                )

                file.save(

                    os.path.join(

                        app.config[
                            'UPLOAD_FOLDER'
                        ],

                        file_path

                    )

                )

                db.session.add(

                    InstallationFile(

                        installation_id=
                            installation.installation_id,

                        file_name=
                            filename,

                        file_path=
                            file_path,

                        file_type=
                            'DIFFUSER'

                    )

                )

        machine_uploads = request.files.getlist(
            'machine_files'
        )

        for file in machine_uploads:

            if file and file.filename:

                filename = secure_filename(
                    file.filename
                )

                file_path = (
                    'installations/' +
                    filename
                )

                file.save(

                    os.path.join(

                        app.config[
                            'UPLOAD_FOLDER'
                        ],

                        file_path

                    )

                )

                db.session.add(

                    InstallationFile(

                        installation_id=
                            installation.installation_id,

                        file_name=
                            filename,

                        file_path=
                            file_path,

                        file_type=
                            'MACHINE'

                    )

                )

        log_activity(

            'INSTALLATION',

            installation.installation_id,

            'UPDATED'

        )

        db.session.commit()

        return redirect(

            url_for(

                'add_installation'

            )

        )

    return render_template(

        'edit_installation.html',

        installation=installation,



        cuttings=cuttings,

        diffuser_files=diffuser_files,

        machine_files=machine_files

    )

@app.route(
    '/request-delete-installation/<int:installation_id>',
    methods=['GET', 'POST']
)
def request_delete_installation(installation_id):

    installation = Installation.query.get_or_404(
        installation_id
    )

    # ADMIN -> DELETE DIRECTLY
    if session.get(
        'role'
    ) == 'ADMIN':

        try:

            db.session.delete(
                installation
            )

            db.session.flush()

            log_activity(

                'INSTALLATION',

                installation_id,

                'DELETED'

            )

            db.session.commit()

            flash(

                'Installation deleted successfully.'

            )

        except Exception:

            db.session.rollback()

            flash(

                'Cannot delete this Installation because it is linked with other records.'

            )

        return redirect(

            url_for(
                'add_installation'
            )

        )

    # EMPLOYEE -> DELETE REQUEST
    if request.method == 'POST':

        delete_request = DeleteRequest(

            module_name='INSTALLATION',

            record_id=installation_id,

            requested_by=session[
                'username'
            ],

            reason=request.form.get(
                'reason'
            )

        )

        db.session.add(
            delete_request
        )

        db.session.flush()

        log_activity(

            'INSTALLATION',

            installation_id,

            'DELETE REQUESTED',

            request.form.get(
                'reason'
            )

        )

        db.session.commit()

        flash(
            'Delete request sent.'
        )

        return redirect(

            url_for(
                'add_installation'
            )

        )

    return render_template(

        'delete_request.html',

        module='INSTALLATION',

        record_id=installation_id

    )

@app.route('/add-client',
           methods=['GET', 'POST'])
def add_client():

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )

    if request.method == 'POST':

        proposal_id = (
            int(request.form['proposal_id'])
            if request.form.get('proposal_id')
            else None
        )

        invoice_id = (
            int(request.form['invoice_id'])
            if request.form.get('invoice_id')
            else None
        )
        company_name = (
            request.form.get('company_name') or None
        )

        if not company_name and proposal_id:

            selected_proposal = Proposal.query.get(
                proposal_id
            )

            if selected_proposal:
                company_name = selected_proposal.company_name
        installation_date = (
            datetime.strptime(
                request.form.get(
                    'installation_date'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'installation_date'
            )
            else None
        )

        activation_date = (
            datetime.strptime(
                request.form.get(
                    'activation_date'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'activation_date'
            )
            else None
        )

        next_cmc_renewal_date = (
            datetime.strptime(
                request.form.get(
                    'next_cmc_renewal_date'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'next_cmc_renewal_date'
            )
            else None
        )

        last_service_date = (
            datetime.strptime(
                request.form.get(
                    'last_service_date'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'last_service_date'
            )
            else None
        )

        today = datetime.today().date()

        # CMC CALCULATIONS

        if installation_date:

            cmc_due_days = (
                today -
                installation_date
            ).days

        else:

            cmc_due_days = 0

        if cmc_due_days >= 345:

            cmc_due = 'YES'

        else:

            cmc_due = 'NO'

        # SERVICE CALCULATIONS
        service_interval_days = request.form.get(
            'service_interval_days'
        )

        if service_interval_days:

            service_interval_days = int(
                service_interval_days
            )

        else:

            service_interval_days = 30

        if last_service_date:

            last_service_days = (
                today -
                last_service_date
            ).days

        else:
            if activation_date:

                last_service_days = (
                    today -
                    activation_date
                ).days
            else:
                last_service_days=0

        if last_service_days >= service_interval_days:

            service_due = 'YES'

        else:

            service_due = 'NO'

        address = request.form.get("address")
        state = request.form.get("state")

        lat, lon = get_coordinates_from_address(address, state)

        print("="*50)
        print("ADDRESS:", address)
        print("STATE:", state)
        print("MATCHED:", lat, lon)
        print("="*50)

        client = Client(

            proposal_id=proposal_id,

            invoice_id=invoice_id,

            client_name=request.form.get(
                'client_name'
            ),

            company_name=company_name,

            monitor_present=request.form.get(
                'monitor_present'
            ),

            property_type=request.form.get(
                'property_type'
            ),

            address=address,

            latitude=lat,

            longitude=lon,

            location_link=request.form.get(
                'location_link'
            ),

            nearest_metrostation=request.form.get(
                'nearest_metrostation'
            ),

            mail_id=request.form.get(
                'mail_id'
            ),

            state=request.form.get(
                'state'
            ),

            mobile_no=request.form.get(
                'mobile_no'
            ),

            product=request.form.get(
                'product'
            ),

            installation_date=
            installation_date,

            activation_date=
            activation_date,

            filter_colour=request.form.get(
                'filter_colour'
            ),

            no_of_units_installed=(
                int(request.form['no_of_units_installed'])
                if request.form.get('no_of_units_installed')
                else None
            ),

            solution_working=request.form.get(
                'solution_working'
            ),

            cmc_applicable=request.form.get(
                'cmc_applicable'
            ),

            cmc_due_days=
            cmc_due_days,

            cmc_due=
            cmc_due,

            next_cmc_renewal_date=
            next_cmc_renewal_date,

            cmc_amount=(
                Decimal(request.form['cmc_amount'])
                if request.form.get('cmc_amount')
                else None
            ),

            last_service_days=
            last_service_days,

            last_service_date=
            last_service_date,

            service_interval_days=
            service_interval_days,

            service_due=
            service_due,

            filter_clean=(
                datetime.strptime(
                    request.form.get(
                        'filter_clean'
                    ),
                    '%Y-%m-%d'
                ).date()
                if request.form.get(
                    'filter_clean'
                )
                else None
            ),

            service_for=request.form.get(
                'service_for'
            ),

            no_of_filters_replaced=(
                int(request.form['no_of_filters_replaced'])
                if request.form.get('no_of_filters_replaced')
                else None
            ),

            pre_service_msg=request.form.get(
                'pre_service_msg'
            ),

            post_service_msg=request.form.get(
                'post_service_msg'
            ),

            remark=(
                f"[{datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%d-%b-%y %I:%M %p')}] "
                f"{request.form.get('remark', '').strip()}"
                if request.form.get('remark', '').strip()
                else None
            ),
            record_owner=session[
                'username'
            ]
        )

        db.session.add(
            client
        )
        db.session.flush()
        log_activity(

            'CLIENT',

            client.client_id,

            'CREATED'

        )
        db.session.commit()

        return redirect(
            url_for(
                'add_client'
            )
        )

    search = request.args.get(
        'search',
        ''
    ).strip()

    query = Client.query

    if search:
        query = query.filter(
            or_(
                Client.client_name.ilike(f'%{search}%'),
                Client.property_type.ilike(f'%{search}%'),
                Client.nearest_metrostation.ilike(f'%{search}%'),
                Client.mail_id.ilike(f'%{search}%'),
                Client.state.ilike(f'%{search}%'),
                Client.mobile_no.ilike(f'%{search}%'),
                Client.product.ilike(f'%{search}%'),
                Client.filter_colour.ilike(f'%{search}%'),
                Client.remark.ilike(f'%{search}%')
            )
        )

    all_clients = query.all()

    latest_complaint_dates = dict(
        db.session.query(
            Complaint.client_id,
            func.max(Complaint.complaint_date)
        ).group_by(
            Complaint.client_id
        ).all()
    )

    today = date.today()

    for client in all_clients:
        update_client_status(client)

    db.session.commit()
    all_proposals = Proposal.query.all()

    all_invoices = Invoice.query.all()



    return render_template(

        'add_client.html',

        clients=all_clients,

        latest_complaint_dates=latest_complaint_dates,

        proposals=all_proposals,

        invoices=all_invoices,

        admin_view=session.get(
            'role'
        ) == 'ADMIN'

    )

@app.route('/export-clients')
def export_clients():

    if not has_access('ADMIN', 'COMMERCIALS'):
        return redirect(url_for('dashboard'))

    scope = request.args.get('scope', 'all')
    search = request.args.get('search', '').strip()

    query = Client.query

    if scope == 'filtered' and search:
        query = query.filter(
            or_(
                Client.client_name.ilike(f'%{search}%'),
                Client.property_type.ilike(f'%{search}%'),
                Client.nearest_metrostation.ilike(f'%{search}%'),
                Client.mail_id.ilike(f'%{search}%'),
                Client.state.ilike(f'%{search}%'),
                Client.mobile_no.ilike(f'%{search}%'),
                Client.product.ilike(f'%{search}%'),
                Client.filter_colour.ilike(f'%{search}%'),
                Client.remark.ilike(f'%{search}%')
            )
        )

    clients = query.order_by(Client.client_name.asc()).all()

    wb = Workbook()
    ws = wb.active
    ws.title = 'Client Records'

    columns = list(Client.__table__.columns)

    headers = [
        column.name.replace('_', ' ').title()
        for column in columns
    ]

    ws.append(headers)

    for client in clients:
        row = []

        for column in columns:
            value = getattr(client, column.name)

            if value is not None and hasattr(value, 'as_tuple'):
                value = float(value)

            # Prevent spreadsheet formula execution from text fields.
            if isinstance(value, str) and value.startswith(
                ('=', '+', '-', '@')
            ):
                value = "'" + value

            row.append(value)

        ws.append(row)

    ws.freeze_panes = 'A2'
    ws.auto_filter.ref = ws.dimensions

    for cell in ws[1]:
        cell.font = cell.font.copy(bold=True)

    for column_cells in ws.columns:
        max_length = max(
            len(str(cell.value or ''))
            for cell in column_cells
        )
        ws.column_dimensions[
            column_cells[0].column_letter
        ].width = min(max_length + 2, 35)

    output = BytesIO()
    wb.save(output)
    output.seek(0)

    filename = (
        'All_Client_Records.xlsx'
        if scope == 'all'
        else 'Filtered_Client_Records.xlsx'
    )

    return send_file(
        output,
        as_attachment=True,
        download_name=filename,
        mimetype=(
            'application/vnd.openxmlformats-officedocument.'
            'spreadsheetml.sheet'
        )
    )

@app.route('/client/<int:client_id>')
def client_details(client_id):
    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )
    client = Client.query.get_or_404(
        client_id
    )
    update_client_status(client)

    db.session.commit()
    return render_template(
        'client_details.html',
        client=client
    )

@app.route(
    '/edit-client/<int:client_id>',
    methods=['GET', 'POST']
)
def edit_client(client_id):
    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )
    client = Client.query.get_or_404(client_id)

    update_client_status(client)

    all_proposals = Proposal.query.all()

    all_invoices = Invoice.query.all()

    if request.method == 'POST':
        client.proposal_id = (
            int(request.form['proposal_id'])
            if request.form.get('proposal_id')
            else None
        )

        client.invoice_id = (
            int(request.form['invoice_id'])
            if request.form.get('invoice_id')
            else None
        )
        installation_date = (
            datetime.strptime(
                request.form.get(
                    'installation_date'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'installation_date'
            )
            else None
        )

        activation_date = (
            datetime.strptime(
                request.form.get(
                    'activation_date'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'activation_date'
            )
            else None
        )

        next_cmc_renewal_date = (
            datetime.strptime(
                request.form.get(
                    'next_cmc_renewal_date'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'next_cmc_renewal_date'
            )
            else None
        )

        last_service_date = (
            datetime.strptime(
                request.form.get(
                    'last_service_date'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'last_service_date'
            )
            else None
        )

        today = datetime.today().date()

        # CMC CALCULATIONS



        # SERVICE CALCULATIONS

        service_interval_days = request.form.get(
            'service_interval_days'
        )

        if service_interval_days:

            service_interval_days = int(
                service_interval_days
            )

        else:

            service_interval_days = 30

        if last_service_date:

            last_service_days = (
                today -
                last_service_date
            ).days

        else:
            if activation_date:

                last_service_days = (
                    today -
                    activation_date
                ).days
            else:
                last_service_days=0

        if last_service_days >= service_interval_days:

            service_due = 'YES'

        else:

            service_due = 'NO'

        client.client_name=request.form.get(
            'client_name'
        )
        client.company_name = request.form.get(
            'company_name'
        ) or None
        client.monitor_present=request.form.get(
            'monitor_present'
        )

        client.property_type=request.form.get(
            'property_type'
        )

        address = request.form.get("address")
        state = request.form.get("state")

        lat, lon = get_coordinates_from_address(address, state)

        client.address = address
        client.latitude = lat
        client.longitude = lon

        client.location_link=request.form.get(
            'location_link'
        )

        client.nearest_metrostation=request.form.get(
            'nearest_metrostation'
        )

        client.mail_id=request.form.get(
            'mail_id'
        )

        client.state=request.form.get(
            'state'
        )

        client.mobile_no=request.form.get(
            'mobile_no'
        )

        client.product=request.form.get(
            'product'
        )

        client.installation_date= installation_date

        client.activation_date= activation_date

        client.filter_colour=request.form.get(
            'filter_colour'
        )

        client.no_of_units_installed=(
            int(request.form['no_of_units_installed'])
            if request.form.get('no_of_units_installed')
            else None
        )

        client.solution_working=request.form.get(
            'solution_working'
        )

        client.cmc_applicable=request.form.get(
            'cmc_applicable'
        )



        client.next_cmc_renewal_date=next_cmc_renewal_date

        client.cmc_amount=(
            Decimal(request.form['cmc_amount'])
            if request.form.get('cmc_amount')
            else None
        )

        client.last_service_days=last_service_days

        client.last_service_date=last_service_date

        client.service_interval_days=service_interval_days

        client.service_due=service_due

        client.filter_clean = (
            datetime.strptime(
                request.form.get(
                    'filter_clean'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'filter_clean'
            )
            else None
        )

        client.service_for=request.form.get(
            'service_for'
        )

        client.no_of_filters_replaced=(
            int(request.form['no_of_filters_replaced'])
            if request.form.get('no_of_filters_replaced')
            else None
        )

        client.pre_service_msg=request.form.get(
            'pre_service_msg'
        )

        client.post_service_msg=request.form.get(
            'post_service_msg'
        )

        new_remark = request.form.get(
            'new_remark',
            ''
        ).strip()

        if new_remark:
            timestamp = datetime.now(
                ZoneInfo('Asia/Kolkata')
            ).strftime('%d-%b-%y %I:%M %p')

            timestamped_remark = (
                f"[{timestamp}] {new_remark}"
            )

            client.remark = (
                f"{client.remark.rstrip()}\n{timestamped_remark}"
                if client.remark and client.remark.strip()
                else timestamped_remark
            )

        update_client_status(client)

        db.session.flush()
        log_activity(

            'CLIENT',

            client.client_id,

            'UPDATED'

        )
        db.session.commit()

        return redirect(
            url_for(
                'add_client'
            )
        )

    return render_template(

        'edit_client.html',

        client=client,

        proposals=all_proposals,

        invoices=all_invoices

    )

@app.route(
    '/request-delete-client/<int:client_id>',
    methods=['GET', 'POST']
)
def request_delete_client(client_id):

    client = Client.query.get_or_404(
        client_id
    )

    # ADMIN -> DELETE DIRECTLY
    if session.get(
        'role'
    ) == 'ADMIN':

        try:
            service_count = CustomerCareCard.query.filter_by(
                client_id=client_id
            ).count()

            if service_count > 0:

                flash(

                    f'Cannot delete this client. {service_count} service record(s) exist.'

                )

                return redirect(

                    url_for(
                        'add_client'
                    )

                )
            db.session.delete(
                client
            )

            db.session.flush()

            log_activity(

                'CLIENT',

                client_id,

                'DELETED'

            )

            db.session.commit()

            flash(

                'Client deleted successfully.'

            )

        except Exception:

            db.session.rollback()

            flash(

                'Cannot delete this Client because it is linked with other records.'

            )

        return redirect(

            url_for(
                'add_client'
            )

        )

    # EMPLOYEE -> DELETE REQUEST
    if request.method == 'POST':

        delete_request = DeleteRequest(

            module_name='CLIENT',

            record_id=client_id,

            requested_by=session[
                'username'
            ],

            reason=request.form.get(
                'reason'
            )

        )

        db.session.add(
            delete_request
        )

        db.session.flush()

        log_activity(

            'CLIENT',

            client_id,

            'DELETE REQUESTED',

            request.form.get(
                'reason'
            )

        )

        db.session.commit()

        flash(
            'Delete request sent.'
        )

        return redirect(

            url_for(
                'add_client'
            )

        )

    return render_template(

        'delete_request.html',

        module='CLIENT',

        record_id=client_id

    )

@app.route('/client-services/<int:client_id>')
def client_services(client_id):
    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )
    client = Client.query.get_or_404(
        client_id
    )

    search = request.args.get(
        'search'
    )

    if search:

        services = CustomerCareCard.query.filter(
            CustomerCareCard.client_id == client_id
        ).filter(

            or_(

                CustomerCareCard.service_of.ilike(
                    f'%{search}%'
                ),

                CustomerCareCard.serviced_by.ilike(
                    f'%{search}%'
                ),

                CustomerCareCard.remark.ilike(
                    f'%{search}%'
                ),

                CustomerCareCard.miscellaneous_messages.ilike(
                    f'%{search}%'
                ),

                CustomerCareCard.tips_and_tricks.ilike(
                    f'%{search}%'
                ),

                CustomerCareCard.referrals_program.ilike(
                    f'%{search}%'
                )

            )

        ).order_by(
            CustomerCareCard.service_date.desc()
        ).all()

    else:

        services = CustomerCareCard.query.filter_by(
            client_id=client_id
        ).order_by(
            CustomerCareCard.service_date.desc()
        ).all()

    service_count = len(
        services
    )

    complaints = Complaint.query.filter_by(
        client_id=client_id
    ).order_by(
        Complaint.complaint_date.desc(),
        Complaint.complaint_id.desc()
    ).all()

    cmc_records = CMCRecord.query.filter_by(
        client_id=client_id
    ).order_by(
        CMCRecord.cmc_date.desc(),
        CMCRecord.cmc_record_id.desc()
    ).all()

    return render_template(

        'client_services.html',

        client=client,

        services=services,

        complaints=complaints,

        service_count=service_count,

        cmc_records=cmc_records,

        admin_view=session.get(
            'role'
        ) == 'ADMIN'

    )

@app.route(
    '/add-service/<int:client_id>',
    methods=['GET', 'POST']
)
def add_service(client_id):
    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )
    client = Client.query.get_or_404(
        client_id
    )

    if request.method == 'POST':

        service_date = (
            datetime.strptime(
                request.form.get(
                    'service_date'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'service_date'
            )
            else None
        )

        communication_date = (
            datetime.strptime(
                request.form.get(
                    'communication_date'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'communication_date'
            )
            else None
        )

        service = CustomerCareCard(

            client_id=client_id,

            service_date=
            service_date,

            service_of=request.form.get(
                'service_of'
            ),

            no_of_filters=(
                int(request.form['no_of_filters'])
                if request.form.get('no_of_filters')
                else None
            ),

            no_of_filters_cleaned=(
                int(request.form['no_of_filters_cleaned'])
                if request.form.get('no_of_filters_cleaned')
                else None
            ),

            controller_changed=request.form.get(
                'controller_changed'
            ),

            fan_changed=request.form.get(
                'fan_changed'
            ),

            serviced_by=request.form.get(
                'serviced_by'
            ),

            pre_service_msgd=request.form.get(
                'pre_service_msgd'
            ),

            post_service_report_sent=request.form.get(
                'post_service_report_sent'
            ),

            miscellaneous_messages=request.form.get(
                'miscellaneous_messages'
            ),

            tips_and_tricks=request.form.get(
                'tips_and_tricks'
            ),

            referrals_program=request.form.get(
                'referrals_program'
            ),

            news_sent=request.form.get(
                'news_sent'
            ),

            communication_date=
            communication_date,

            remark=(
                f"[{datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%d-%b-%y %I:%M %p')}] "
                f"{request.form.get('remark', '').strip()}"
                if request.form.get('remark', '').strip()
                else None
            ),
            record_owner=session[
                'username'
            ]
        )

        db.session.add(
            service
        )

        # UPDATE CLIENT STATUS

        if service_date:

            client.last_service_date = service_date

            client.filter_clean = service_date

            client.last_service_days = 0

            client.service_due = 'NO'
        db.session.flush()
        log_activity(

            'SERVICE',

            service.client_id,

            'CREATED'

        )
        db.session.commit()

        return redirect(

            url_for(

                'client_services',

                client_id=client_id

            )

        )

    return render_template(

        'add_service.html',

        client=client

    )

@app.route('/service/<int:card_id>')
def service_details(card_id):
    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )
    service = CustomerCareCard.query.get_or_404(
        card_id
    )

    client = Client.query.get(
        service.client_id
    )

    return render_template(

        'service_details.html',

        service=service,

        client=client

    )

@app.route(
    '/edit-service/<int:card_id>',
    methods=['GET', 'POST']
)
def edit_service(card_id):
    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )
    service = CustomerCareCard.query.get_or_404(
        card_id
    )

    if request.method == 'POST':

        service.service_date = (
            datetime.strptime(
                request.form.get(
                    'service_date'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'service_date'
            )
            else None
        )

        service.communication_date = (
            datetime.strptime(
                request.form.get(
                    'communication_date'
                ),
                '%Y-%m-%d'
            ).date()
            if request.form.get(
                'communication_date'
            )
            else None
        )

        service.service_of = request.form.get(
            'service_of'
        )

        service.no_of_filters=(
            int(request.form['no_of_filters'])
            if request.form.get('no_of_filters')
            else None
        )

        service.no_of_filters_cleaned = (
            int(request.form['no_of_filters_cleaned'])
            if request.form.get('no_of_filters_cleaned')
            else None
        )

        service.controller_changed = request.form.get(
            'controller_changed'
        )

        service.fan_changed = request.form.get(
            'fan_changed'
        )

        service.serviced_by = request.form.get(
            'serviced_by'
        )

        service.pre_service_msgd = request.form.get(
            'pre_service_msgd'
        )

        service.post_service_report_sent = request.form.get(
            'post_service_report_sent'
        )

        service.miscellaneous_messages = request.form.get(
            'miscellaneous_messages'
        )

        service.tips_and_tricks = request.form.get(
            'tips_and_tricks'
        )

        service.referrals_program = request.form.get(
            'referrals_program'
        )

        service.news_sent = request.form.get(
            'news_sent'
        )

        new_remark = request.form.get(
            'new_remark',
            ''
        ).strip()

        if new_remark:
            timestamp = datetime.now(
                ZoneInfo('Asia/Kolkata')
            ).strftime('%d-%b-%y %I:%M %p')

            timestamped_remark = (
                f"[{timestamp}] {new_remark}"
            )

            service.remark = (
                f"{service.remark.rstrip()}\n{timestamped_remark}"
                if service.remark and service.remark.strip()
                else timestamped_remark
            )

        client = Client.query.get(
            service.client_id
        )

        latest_service = CustomerCareCard.query.filter_by(
            client_id=service.client_id
        ).order_by(
            CustomerCareCard.service_date.desc()
        ).first()

        if latest_service:

            client.last_service_date = (
                latest_service.service_date
            )

            client.filter_clean = (
                latest_service.service_date
            )

            client.last_service_days = 0

            client.service_due = 'NO'

        else:

            client.last_service_date = None

            client.filter_clean = None

            client.last_service_days = 0
        db.session.flush()
        log_activity(

            'SERVICE',

            service.client_id,

            'UPDATED'

        )
        db.session.commit()

        return redirect(
            url_for(
                'client_services',
                client_id=service.client_id
            )
        )
    client= Client.query.get(
        service.client_id
    )

    return render_template(
        'edit_service.html',
        service=service,
        client=client
    )

@app.route(
    '/request-delete-service/<int:card_id>',
    methods=['GET', 'POST']
)
def request_delete_service(card_id):

    service = CustomerCareCard.query.get_or_404(
        card_id
    )

    # ADMIN
    if session.get(
        'role'
    ) == 'ADMIN':

        try:

            db.session.delete(
                service
            )

            db.session.flush()

            log_activity(

                'SERVICE',

                card_id,

                'DELETED'

            )

            db.session.commit()

            flash(

                'Service deleted successfully.'

            )

        except Exception:

            db.session.rollback()

            flash(

                'Cannot delete this Service.'

            )

        return redirect(

            url_for(

                'client_services',

                client_id=service.client_id

            )

        )

    # EMPLOYEE

    if request.method == 'POST':

        delete_request = DeleteRequest(

            module_name='SERVICE',

            record_id=card_id,

            requested_by=session[
                'username'
            ],

            reason=request.form.get(
                'reason'
            )

        )

        db.session.add(
            delete_request
        )

        db.session.flush()

        log_activity(

            'SERVICE',

            card_id,

            'DELETE REQUESTED',

            request.form.get(
                'reason'
            )

        )

        db.session.commit()

        flash(
            'Delete request sent.'
        )

        return redirect(

            url_for(

                'client_services',

                client_id=service.client_id

            )

        )

    return render_template(

        'delete_request.html',

        module='SERVICE',

        record_id=card_id

    )


@app.route('/add-complaint/<int:client_id>', methods=['POST'])
def add_complaint(client_id):

    if not has_access('ADMIN', 'COMMERCIALS'):
        return redirect(url_for('dashboard'))

    client = Client.query.get_or_404(client_id)

    try:

        raw_date = request.form.get('complaint_date', '').strip()

        if not raw_date:
            flash('Please select a complaint date.')
            return redirect(url_for('client_services', client_id=client_id))

        complaint_date = datetime.strptime(
            raw_date,
            '%Y-%m-%d'
        ).date()

        issue_text = request.form.get(
            'issue',
            ''
        ).strip()

        timestamp = datetime.now(
            ZoneInfo('Asia/Kolkata')
        ).strftime('%d-%b-%y %I:%M %p')

        issue = (
            f"[{timestamp}] {issue_text}"
            if issue_text
            else ''
        )

        if not issue:
            flash('Please enter the complaint details.')
            return redirect(url_for('client_services', client_id=client_id))

        complaint = Complaint(
            client_id=client_id,
            complaint_date=complaint_date,
            issue=issue,
            resolved=(
                request.form.get('resolved', 'NO')
                if request.form.get('resolved', 'NO') in ('YES', 'NO')
                else 'NO'
            ),
            record_owner=session.get('username')
        )

        db.session.add(complaint)
        db.session.flush()

        log_activity(
            'COMPLAINT',
            complaint.complaint_id,
            'CREATED'
        )

        db.session.commit()
        flash('Complaint added successfully.')

    except Exception:
        db.session.rollback()
        flash('Unable to add complaint. Please try again.')

    return redirect(url_for('client_services', client_id=client_id))


@app.route('/edit-complaint/<int:complaint_id>', methods=['POST'])
def edit_complaint(complaint_id):

    if not has_access('ADMIN', 'COMMERCIALS'):
        return redirect(url_for('dashboard'))

    complaint = Complaint.query.get_or_404(complaint_id)

    client_id = complaint.client_id

    try:

        raw_date = request.form.get('complaint_date', '').strip()

        if not raw_date:
            flash('Please select a complaint date.')
            return redirect(url_for(
                'client_services',
                client_id=client_id
            ))

        complaint_date = datetime.strptime(
            raw_date,
            '%Y-%m-%d'
        ).date()

        new_issue = request.form.get(
            'new_issue',
            ''
        ).strip()

        if not new_issue:
            flash('Please enter the new complaint details.')
            return redirect(url_for(
                'client_services',
                client_id=complaint.client_id
            ))

        complaint.complaint_date = complaint_date
        timestamp = datetime.now(
            ZoneInfo('Asia/Kolkata')
        ).strftime('%d-%b-%y %I:%M %p')

        timestamped_issue = (
            f"[{timestamp}] {new_issue}"
        )

        complaint.issue = (
            f"{complaint.issue.rstrip()}\n{timestamped_issue}"
            if complaint.issue and complaint.issue.strip()
            else timestamped_issue
        )
        complaint.resolved = (
            request.form.get('resolved', 'NO')
            if request.form.get('resolved', 'NO') in ('YES', 'NO')
            else 'NO'
        )

        log_activity(
            'COMPLAINT',
            complaint.complaint_id,
            'UPDATED'
        )

        db.session.commit()
        flash('Complaint updated successfully.')

    except Exception:
        db.session.rollback()
        flash('Unable to update complaint. Please try again.')

    return redirect(url_for(
        'client_services',
        client_id=client_id
    ))

@app.route('/delete-complaint/<int:complaint_id>', methods=['POST'])
def delete_complaint(complaint_id):

    if not has_access('ADMIN', 'COMMERCIALS'):
        return redirect(url_for('dashboard'))

    complaint = Complaint.query.get_or_404(complaint_id)
    client_id = complaint.client_id

    try:
        db.session.delete(complaint)
        db.session.flush()

        log_activity(
            'COMPLAINT',
            complaint_id,
            'DELETED'
        )

        db.session.commit()
        flash('Complaint deleted successfully.')

    except Exception:
        db.session.rollback()
        flash('Unable to delete complaint. Please try again.')

    return redirect(url_for(
        'client_services',
        client_id=client_id
    ))

@app.route('/add-cmc-record/<int:client_id>', methods=['POST'])
def add_cmc_record(client_id):

    if not has_access('ADMIN', 'COMMERCIALS'):
        return redirect(url_for('dashboard'))

    Client.query.get_or_404(client_id)

    try:

        raw_date = request.form.get('cmc_date', '').strip()
        raw_amount = request.form.get('cmc_amount', '').strip()
        remark_text = request.form.get(
            'remark',
            ''
        ).strip()

        timestamp = datetime.now(
            ZoneInfo('Asia/Kolkata')
        ).strftime('%d-%b-%y %I:%M %p')

        remark = (
            f"[{timestamp}] {remark_text}"
            if remark_text
            else None
        )

        if not raw_date:
            flash('Please select a CMC date.')
            return redirect(url_for('client_services', client_id=client_id))

        if not raw_amount:
            flash('Please enter the CMC amount.')
            return redirect(url_for('client_services', client_id=client_id))

        cmc_date = datetime.strptime(
            raw_date,
            '%Y-%m-%d'
        ).date()

        cmc_amount = float(raw_amount)

        if cmc_amount < 0:
            flash('CMC amount cannot be negative.')
            return redirect(url_for('client_services', client_id=client_id))

        cmc_record = CMCRecord(
            client_id=client_id,
            cmc_date=cmc_date,
            cmc_amount=cmc_amount,
            remark=remark,
            record_owner=session.get('username')
        )

        db.session.add(cmc_record)
        db.session.flush()

        log_activity(
            'CMC',
            cmc_record.cmc_record_id,
            'CREATED'
        )

        db.session.commit()
        flash('CMC record added successfully.')

    except Exception:
        db.session.rollback()
        flash('Unable to add CMC record. Please try again.')

    return redirect(url_for('client_services', client_id=client_id))


@app.route('/edit-cmc-record/<int:cmc_record_id>', methods=['POST'])
def edit_cmc_record(cmc_record_id):

    if not has_access('ADMIN', 'COMMERCIALS'):
        return redirect(url_for('dashboard'))

    cmc_record = CMCRecord.query.get_or_404(cmc_record_id)
    client_id = cmc_record.client_id

    try:

        raw_date = request.form.get('cmc_date', '').strip()
        raw_amount = request.form.get('cmc_amount', '').strip()
        new_remark = request.form.get(
            'new_remark',
            ''
        ).strip()

        if not raw_date:
            flash('Please select a CMC date.')
            return redirect(url_for('client_services', client_id=client_id))

        if not raw_amount:
            flash('Please enter the CMC amount.')
            return redirect(url_for('client_services', client_id=client_id))

        cmc_date = datetime.strptime(
            raw_date,
            '%Y-%m-%d'
        ).date()

        cmc_amount = float(raw_amount)

        if cmc_amount < 0:
            flash('CMC amount cannot be negative.')
            return redirect(url_for('client_services', client_id=client_id))

        cmc_record.cmc_date = cmc_date
        cmc_record.cmc_amount = cmc_amount
        if new_remark:
            timestamp = datetime.now(
                ZoneInfo('Asia/Kolkata')
            ).strftime('%d-%b-%y %I:%M %p')

            timestamped_remark = (
                f"[{timestamp}] {new_remark}"
            )

            cmc_record.remark = (
                f"{cmc_record.remark.rstrip()}\n{timestamped_remark}"
                if cmc_record.remark and cmc_record.remark.strip()
                else timestamped_remark
            )

        log_activity(
            'CMC',
            cmc_record.cmc_record_id,
            'UPDATED'
        )

        db.session.commit()
        flash('CMC record updated successfully.')

    except Exception:
        db.session.rollback()
        flash('Unable to update CMC record. Please try again.')

    return redirect(url_for('client_services', client_id=client_id))


@app.route('/delete-cmc-record/<int:cmc_record_id>', methods=['POST'])
def delete_cmc_record(cmc_record_id):

    if not has_access('ADMIN', 'COMMERCIALS'):
        return redirect(url_for('dashboard'))

    cmc_record = CMCRecord.query.get_or_404(cmc_record_id)
    client_id = cmc_record.client_id

    try:
        db.session.delete(cmc_record)
        db.session.flush()

        log_activity(
            'CMC',
            cmc_record_id,
            'DELETED'
        )

        db.session.commit()
        flash('CMC record deleted successfully.')

    except Exception:
        db.session.rollback()
        flash('Unable to delete CMC record. Please try again.')

    return redirect(url_for(
        'client_services',
        client_id=client_id
    ))

@app.route('/sales-department')
def sales_department():

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )

    sales_users = User.query.filter_by(
        role='SALES'
    ).all()

    return render_template(
        'sales_department.html',
        sales_users=sales_users
    )

@app.route(
    '/sales-employee/<username>'
)
def sales_employee(
    username
):

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )

    user = User.query.filter_by(
        username=username
    ).first_or_404()

    lead_count = Lead.query.filter(
        Lead.record_owner == username,
        or_(
            Lead.status.is_(None),
            ~Lead.status.in_([
                'Proposal Sent',
                'Advance Received'
            ])
        )
    ).count()

    meeting_count = Meeting.query.filter_by(
        record_owner=username
    ).count()

    visit_count = Visit.query.filter_by(
        record_owner=username
    ).count()

    drawing_count = Drawing.query.filter_by(
        record_owner=username
    ).count()

    proposal_count = Proposal.query.filter_by(
        record_owner=username
    ).count()

    sales_count = SalesPipeline.query.filter_by(
        record_owner=username
    ).count()

    invoice_count = Invoice.query.filter_by(
        record_owner=username
    ).count()

    return render_template(

        'sales_employee.html',

        user=user,

        lead_count=lead_count,

        meeting_count=meeting_count,

        visit_count=visit_count,

        drawing_count=drawing_count,

        proposal_count=proposal_count,

        sales_count=sales_count,

        invoice_count=invoice_count

    )

@app.route(
    '/employee-leads/<username>'
)
def employee_leads(
    username
):

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )

    user = User.query.filter_by(
        username=username
    ).first_or_404()

    query = Lead.query.filter(
        or_(
            Lead.record_owner == username,
            Lead.sales_executive == username
        )
    )
    query = query.filter(
        or_(
            Lead.status.is_(None),
            ~Lead.status.in_([
                'Proposal Sent',
                'Advance Received'
            ])
        )
    )
    query = query.filter(
        ~Lead.lead_id.in_(
            db.session.query(
                RecordArchive.source_record_id
            ).filter_by(
                source_module='LEAD'
            )
        )
    )
    query = apply_export_filters(

        query=query,

        model=Lead,

        request=request,

        date_field="next_to_call",

        search_fields=[

            "name",

            "reference",

            "location",

            "phone",

            "responses",

            "recent"

        ]

    )

    leads = query.order_by(
        Lead.lead_id.desc()
    ).all()

    return render_template(

        'employee_leads.html',

        user=user,

        leads=leads,

        page_view='employee'

    )


@app.route(
    '/employee-meetings/<username>'
)
def employee_meetings(
    username
):

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )

    user = User.query.filter_by(
        username=username
    ).first_or_404()

    query = Meeting.query.filter_by(

        record_owner=username

    )
    query = query.filter(
        ~Meeting.meeting_id.in_(
            db.session.query(
                RecordArchive.source_record_id
            ).filter_by(
                source_module='MEETING'
            )
        )
    )
    query = apply_export_filters(

        query=query,

        model=Meeting,

        request=request,

        date_field="date_of_meeting",

        status_field="meeting_status",

        search_fields=[

            "firm_name",

            "name",

            "contact_no",

            "reference",

            "source",

            "email"

        ]

    )

    meetings = query.order_by(

        Meeting.date_of_meeting.desc()

    ).all()

    return render_template(

        'employee_meetings.html',

        user=user,

        meetings=meetings,

        page_view='employee'

    )

@app.route(
    '/employee-visits/<username>'
)
def employee_visits(
    username
):

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )

    user = User.query.filter_by(
        username=username
    ).first_or_404()

    search = request.args.get(
        'search'
    )

    query = Visit.query.filter_by(
        record_owner=username
    )

    if search:

        query = query.filter(
            or_(
                Visit.company_name.ilike(
                    f'%{search}%'
                ),
                Visit.person_name.ilike(
                    f'%{search}%'
                ),
                Visit.contact_no.ilike(
                    f'%{search}%'
                ),
                Visit.state.ilike(
                    f'%{search}%'
                )
            )
        )

    visits = query.order_by(
        Visit.visit_id.desc()
    ).all()

    return render_template(

        'employee_visits.html',

        user=user,

        visits=visits,

        search=search

    )

@app.route(
    '/employee-drawings/<username>'
)
def employee_drawings(
    username
):

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )

    user = User.query.filter_by(
        username=username
    ).first_or_404()

    search = request.args.get(
        'search'
    )

    query = Drawing.query.filter_by(
        record_owner=username
    )

    if search:

        query = query.filter(
            or_(
                Drawing.name.ilike(
                    f'%{search}%'
                ),
                Drawing.address.ilike(
                    f'%{search}%'
                ),
                Drawing.moca.ilike(
                    f'%{search}%'
                )
            )
        )

    drawings = query.order_by(
        Drawing.drawing_id.desc()
    ).all()

    return render_template(

        'employee_drawings.html',

        user=user,

        drawings=drawings,

        search=search

    )

@app.route(
    '/employee-proposals/<username>'
)
def employee_proposals(
    username
):

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )

    user = User.query.filter_by(
        username=username
    ).first_or_404()

    query = Proposal.query.filter(
        or_(
            Proposal.record_owner == username,
            Proposal.sales_executive == username
        )
    )
    query = query.filter(
        ~Proposal.proposal_id.in_(
            db.session.query(
                RecordArchive.source_record_id
            ).filter_by(
                source_module='PROPOSAL'
            )
        )
    )
    query = apply_export_filters(

        query=query,

        model=Proposal,

        request=request,

        date_field="next_to_call",

        status_field="status",

        search_fields=[

            "reference_no",

            "name",

            "phone_no_client",

            "source",

            "type",

            "reference_source_details",

            "phone_no_source",

            "contact_person",

            "phone_no_contact_person",

            "email",

            "site_address",

            "state",

            "type_of_units",

            "product",

            "proposal_prepared_by",

            "proposal_shared_by",

            "remarks"

        ]

    )

    proposals = query.order_by(

        Proposal.proposal_id.desc()

    ).all()

    return render_template(

        'employee_proposals.html',

        user=user,

        proposals=proposals,

        page_view='employee'

    )

@app.route(
    '/employee-sales/<username>'
)
def employee_sales(
    username
):

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )

    user = User.query.filter_by(
        username=username
    ).first_or_404()

    search = request.args.get(
        'search'
    )

    query = SalesPipeline.query.filter_by(
        record_owner=username
    )

    if search:

        query = query.filter(
            or_(
                SalesPipeline.name.ilike(
                    f'%{search}%'
                ),
                SalesPipeline.reference_no.ilike(
                    f'%{search}%'
                ),
                SalesPipeline.project_stage.ilike(
                    f'%{search}%'
                ),
                SalesPipeline.contact_no.ilike(
                    f'%{search}%'
                )
            )
        )

    sales = query.order_by(
        SalesPipeline.sales_id.desc()
    ).all()

    return render_template(

        'employee_sales.html',

        user=user,

        sales=sales,

        search=search

    )

@app.route(
    '/employee-invoices/<username>'
)
def employee_invoices(
    username
):

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )

    user = User.query.filter_by(
        username=username
    ).first_or_404()

    search = request.args.get(
        'search'
    )

    start_date = request.args.get(
        'start_date'
    )

    end_date = request.args.get(
        'end_date'
    )

    query = Invoice.query.filter_by(
        record_owner=username
    )

    if search:

        query = query.filter(

            or_(

                Invoice.name.ilike(
                    f'%{search}%'
                ),

                Invoice.invoice_no.ilike(
                    f'%{search}%'
                ),

                Invoice.gst_no.ilike(
                    f'%{search}%'
                ),

                Invoice.product_sold.ilike(
                    f'%{search}%'
                )

            )

        )

    if start_date:

        query = query.filter(

            Invoice.doi >= start_date

        )

    if end_date:

        query = query.filter(

            Invoice.doi <= end_date

        )

    invoices = query.order_by(

        Invoice.invoice_id.desc()

    ).all()

    return render_template(

        'employee_invoices.html',

        user=user,

        invoices=invoices,

        search=search,

        start_date=start_date,

        end_date=end_date,

        page_view='employee'

    )

@app.route('/employee/<username>/molecular-filters')
def employee_molecular_filters(username):
    if session.get('role') not in ['ADMIN', 'COMMERCIALS', 'SALES']:
        abort(403)

    employee = User.query.filter_by(username=username, role='SALES').first_or_404()

    if session.get('role') == 'SALES' and session.get('username') != username:
        abort(403)

    projects = MolecularFilterProject.query.filter_by(
        record_owner=username
    ).order_by(
        MolecularFilterProject.created_at.desc()
    ).all()

    role = session.get('role')
    can_add = role == 'SALES'
    can_edit = role in ['SALES', 'ADMIN']
    can_delete = role in ['SALES', 'ADMIN']

    return render_template(
        'employee_molecular_filters.html',
        user=employee,
        projects=projects,
        can_add=can_add,
        can_edit=can_edit,
        can_delete=can_delete
    )

@app.route('/employee/<username>/molecular-filters/new', methods=['GET', 'POST'])
def add_molecular_filter_project(username):
    if session.get('role') != 'SALES' or session.get('username') != username:
        abort(403)

    employee = User.query.filter_by(username=username, role='SALES').first_or_404()

    if request.method == 'POST':
        try:
            project_type = request.form.get('project_type')
            project_type_other = request.form.get('project_type_other', '').strip()

            if not project_type:
                raise ValueError('Please select a project type.')

            if project_type == 'Others' and not project_type_other:
                raise ValueError('Please enter the project type.')

            unit_types = request.form.getlist('unit_type[]')
            unit_custom = request.form.getlist('unit_custom_type[]')
            unit_quantities = request.form.getlist('unit_quantity[]')

            product_names = request.form.getlist('product[]')
            filter_types = request.form.getlist('filter_type[]')
            filter_custom = request.form.getlist('filter_custom_type[]')

            costing_filters = request.form.getlist('costing_filter_type[]')
            costing_sizes = request.form.getlist('costing_filter_size[]')
            costing_costs = request.form.getlist('costing_cost_per_filter[]')
            costing_testing = request.form.getlist('costing_cost_of_testing[]')

            revenue_names = request.form.getlist('revenue_item_name[]')
            revenue_quantities = request.form.getlist('revenue_quantity[]')
            revenue_prices = request.form.getlist('revenue_price_per_item[]')

            units = []
            total_units = 0

            for i, unit_type in enumerate(unit_types):
                quantity = int(unit_quantities[i] or 0)

                if quantity < 0:
                    raise ValueError('Unit quantity cannot be negative.')

                custom_type = unit_custom[i].strip() if i < len(unit_custom) else ''

                if unit_type == 'Other' and not custom_type:
                    raise ValueError('Please enter the custom unit type.')

                units.append((unit_type, custom_type, quantity))
                total_units += quantity

            gst_option = request.form.get('gst_percent', '0')
            gst_percent = (
                float(request.form.get('custom_gst_percent') or 0)
                if gst_option == 'other'
                else float(gst_option)
            )

            if gst_percent < 0 or gst_percent > 100:
                raise ValueError('GST percentage must be between 0 and 100.')

            revenue_items = []
            total_amount = 0

            for i, item_name in enumerate(revenue_names):
                quantity = int(revenue_quantities[i] or 0)
                price = float(revenue_prices[i] or 0)

                if quantity < 0 or price < 0:
                    raise ValueError('Revenue quantity and price cannot be negative.')

                if item_name.strip():
                    amount = quantity * price
                    total_amount += amount
                    revenue_items.append((item_name.strip(), quantity, price, amount))

            gst_amount = total_amount * gst_percent / 100
            final_amount = total_amount + gst_amount

            project = MolecularFilterProject(
                project_type=project_type,
                project_type_other=project_type_other or None,
                client_name=request.form.get('client_name', '').strip() or None,
                client_address=request.form.get('client_address', '').strip() or None,
                concerned_person=request.form.get('concerned_person', '').strip() or None,
                department=request.form.get('department', '').strip() or None,
                total_units=total_units,
                gst_percent=gst_percent,
                total_amount=total_amount,
                gst_amount=gst_amount,
                final_amount=final_amount,
                record_owner=username
            )

            for unit_type, custom_type, quantity in units:
                project.units.append(
                    MolecularFilterUnit(
                        unit_type=unit_type,
                        custom_unit_type=custom_type or None,
                        quantity=quantity
                    )
                )

            for product in product_names:
                project.products.append(
                    MolecularFilterProduct(product_name=product)
                )

            for filter_type in filter_types:
                project.filter_types.append(
                    MolecularFilterType(
                        filter_type=filter_type,
                        custom_filter_type=(
                            filter_custom[0].strip()
                            if filter_type == 'Others' and filter_custom and filter_custom[0].strip()
                            else None
                        )
                    )
                )

            for i, filter_type in enumerate(costing_filters):
                project.costing.append(
                    MolecularFilterCosting(
                        filter_type=filter_type or None,
                        filter_size=costing_sizes[i] if i < len(costing_sizes) else None,
                        cost_per_filter=float(costing_costs[i] or 0) if i < len(costing_costs) else 0,
                        cost_of_testing=float(costing_testing[i] or 0) if i < len(costing_testing) else 0
                    )
                )

            for item_name, quantity, price, amount in revenue_items:
                project.revenue_items.append(
                    MolecularFilterRevenue(
                        item_name=item_name,
                        quantity=quantity,
                        price_per_item=price,
                        amount=amount
                    )
                )

            db.session.add(project)
            db.session.flush()

            upload_folder = os.path.join(
                app.config['UPLOAD_FOLDER'],
                'molecular_filters',
                str(project.project_id)
            )
            os.makedirs(upload_folder, exist_ok=True)

            for file in request.files.getlist('project_documents'):
                if file and file.filename:
                    filename = secure_filename(file.filename)

                    if not filename:
                        continue

                    relative_path = os.path.join(
                        'molecular_filters',
                        str(project.project_id),
                        filename
                    )

                    file.save(
                        os.path.join(
                            app.config['UPLOAD_FOLDER'],
                            relative_path
                        )
                    )

                    project.documents.append(
                        MolecularFilterProjectFile(
                            file_name=filename,
                            file_path=relative_path,
                            file_type=file.content_type
                        )
                    )

            db.session.commit()

            flash('Molecular Filter project added successfully.', 'success')
            return redirect(url_for('employee_molecular_filters', username=username))

        except (ValueError, TypeError, IndexError) as e:
            db.session.rollback()
            flash(str(e), 'danger')

    return render_template(
        'add_molecular_filter_project.html',
        user=employee
    )

@app.route('/molecular-filters/<int:project_id>')
def view_molecular_filter_project(project_id):
    if session.get('role') not in ['ADMIN', 'COMMERCIALS', 'SALES']:
        abort(403)

    project = MolecularFilterProject.query.get_or_404(project_id)

    if session.get('role') == 'SALES' and project.record_owner != session.get('username'):
        abort(403)

    employee = User.query.filter_by(
        username=project.record_owner,
        role='SALES'
    ).first_or_404()

    return render_template(
        'view_molecular_filter_project.html',
        project=project,
        user=employee
    )

@app.route('/molecular-filters/<int:project_id>/delete', methods=['GET', 'POST'])
def delete_molecular_filter_project(project_id):
    if session.get('role') not in ['ADMIN', 'SALES']:
        abort(403)

    project = MolecularFilterProject.query.get_or_404(project_id)

    if session.get('role') == 'SALES' and project.record_owner != session.get('username'):
        abort(403)

    username = project.record_owner

    if request.method == 'POST':
        upload_root = app.config['UPLOAD_FOLDER']

        for document in project.documents:
            if document.file_path:
                file_path = os.path.join(upload_root, document.file_path)

                if os.path.isfile(file_path):
                    os.remove(file_path)

        db.session.delete(project)
        db.session.commit()

        flash('Molecular Filter project deleted successfully.', 'success')

        return redirect(
            url_for('employee_molecular_filters', username=username)
        )

    return render_template(
        'confirm_delete_molecular_filter.html',
        project=project
    )

@app.route('/molecular-filters/<int:project_id>/edit', methods=['GET', 'POST'])
def edit_molecular_filter_project(project_id):
    if session.get('role') not in ['ADMIN', 'SALES']:
        abort(403)

    project = MolecularFilterProject.query.get_or_404(project_id)

    if session.get('role') == 'SALES' and project.record_owner != session.get('username'):
        abort(403)

    employee = User.query.filter_by(
        username=project.record_owner,
        role='SALES'
    ).first_or_404()

    if request.method == 'POST':
        try:
            project_type = request.form.get('project_type')
            project_type_other = request.form.get('project_type_other', '').strip()

            if not project_type:
                raise ValueError('Please select a project type.')

            if project_type == 'Others' and not project_type_other:
                raise ValueError('Please enter the project type.')

            unit_types = request.form.getlist('unit_type[]')
            unit_custom = request.form.getlist('unit_custom_type[]')
            unit_quantities = request.form.getlist('unit_quantity[]')

            product_names = request.form.getlist('product[]')
            filter_types = request.form.getlist('filter_type[]')
            filter_custom = request.form.getlist('filter_custom_type[]')

            costing_filters = request.form.getlist('costing_filter_type[]')
            costing_sizes = request.form.getlist('costing_filter_size[]')
            costing_costs = request.form.getlist('costing_cost_per_filter[]')
            costing_testing = request.form.getlist('costing_cost_of_testing[]')

            revenue_names = request.form.getlist('revenue_item_name[]')
            revenue_quantities = request.form.getlist('revenue_quantity[]')
            revenue_prices = request.form.getlist('revenue_price_per_item[]')

            units = []
            total_units = 0

            for i, unit_type in enumerate(unit_types):
                quantity = int(unit_quantities[i] or 0)

                if quantity < 0:
                    raise ValueError('Unit quantity cannot be negative.')

                custom_type = unit_custom[i].strip() if i < len(unit_custom) else ''

                if unit_type == 'Other' and not custom_type:
                    raise ValueError('Please enter the custom unit type.')

                units.append(
                    MolecularFilterUnit(
                        unit_type=unit_type,
                        custom_unit_type=custom_type or None,
                        quantity=quantity
                    )
                )
                total_units += quantity

            gst_option = request.form.get('gst_percent', '0')
            gst_percent = (
                float(request.form.get('custom_gst_percent') or 0)
                if gst_option == 'other'
                else float(gst_option)
            )

            if gst_percent < 0 or gst_percent > 100:
                raise ValueError('GST percentage must be between 0 and 100.')

            revenue_items = []
            total_amount = 0

            for i, item_name in enumerate(revenue_names):
                quantity = int(revenue_quantities[i] or 0)
                price = float(revenue_prices[i] or 0)

                if quantity < 0 or price < 0:
                    raise ValueError('Revenue quantity and price cannot be negative.')

                if item_name.strip():
                    amount = quantity * price
                    revenue_items.append(
                        MolecularFilterRevenue(
                            item_name=item_name.strip(),
                            quantity=quantity,
                            price_per_item=price,
                            amount=amount
                        )
                    )
                    total_amount += amount

            gst_amount = total_amount * gst_percent / 100

            project.project_type = project_type
            project.project_type_other = project_type_other or None

            project.client_name = request.form.get('client_name', '').strip() or None
            project.client_address = request.form.get('client_address', '').strip() or None
            project.concerned_person = request.form.get('concerned_person', '').strip() or None
            project.department = request.form.get('department', '').strip() or None

            project.total_units = total_units
            project.gst_percent = gst_percent
            project.total_amount = total_amount
            project.gst_amount = gst_amount
            project.final_amount = total_amount + gst_amount

            project.units = units

            project.products = [
                MolecularFilterProduct(product_name=name)
                for name in product_names
            ]

            project.filter_types = [
                MolecularFilterType(
                    filter_type=name,
                    custom_filter_type=(
                        filter_custom[0].strip()
                        if name == 'Others' and filter_custom and filter_custom[0].strip()
                        else None
                    )
                )
                for name in filter_types
            ]

            project.costing = [
                MolecularFilterCosting(
                    filter_type=costing_filters[i] or None,
                    filter_size=costing_sizes[i] if i < len(costing_sizes) else None,
                    cost_per_filter=float(costing_costs[i] or 0) if i < len(costing_costs) else 0,
                    cost_of_testing=float(costing_testing[i] or 0) if i < len(costing_testing) else 0
                )
                for i in range(len(costing_filters))
            ]

            project.revenue_items = revenue_items

            upload_folder = os.path.join(
                app.config['UPLOAD_FOLDER'],
                'molecular_filters',
                str(project.project_id)
            )
            os.makedirs(upload_folder, exist_ok=True)

            for file in request.files.getlist('project_documents'):
                if file and file.filename:
                    filename = secure_filename(file.filename)

                    if not filename:
                        continue

                    relative_path = os.path.join(
                        'molecular_filters',
                        str(project.project_id),
                        filename
                    )

                    file.save(
                        os.path.join(
                            app.config['UPLOAD_FOLDER'],
                            relative_path
                        )
                    )

                    project.documents.append(
                        MolecularFilterProjectFile(
                            file_name=filename,
                            file_path=relative_path,
                            file_type=file.content_type
                        )
                    )

            db.session.commit()

            flash('Molecular Filter project updated successfully.', 'success')
            return redirect(
                url_for('employee_molecular_filters', username=project.record_owner)
            )

        except (ValueError, TypeError, IndexError) as e:
            db.session.rollback()
            flash(str(e), 'danger')

    return render_template(
        'edit_molecular_filter_project.html',
        user=employee,
        project=project
    )

@app.route('/molecular-filters/documents/<int:file_id>')
def download_molecular_filter_document(file_id):
    if session.get('role') not in ['ADMIN', 'COMMERCIALS', 'SALES']:
        abort(403)

    document = MolecularFilterProjectFile.query.get_or_404(file_id)
    project = document.project

    if session.get('role') == 'SALES' and project.record_owner != session.get('username'):
        abort(403)

    upload_root = os.path.realpath(app.config['UPLOAD_FOLDER'])
    file_path = os.path.realpath(os.path.join(upload_root, document.file_path))

    if os.path.commonpath([upload_root, file_path]) != upload_root:
        abort(403)

    if not os.path.isfile(file_path):
        abort(404)

    return send_file(
        file_path,
        as_attachment=True,
        download_name=document.file_name
    )
@app.route(
    '/commercial-department'
)
def commercial_department():

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )

    return render_template(
        'commercial_department.html'
    )

@app.route(
    '/commercial-leads'
)
def commercial_leads():

    if not has_access(

        'ADMIN',

        'COMMERCIALS'

    ):

        return redirect(

            url_for(
                'dashboard'
            )

        )

    query = Lead.query
    query = query.filter(
        or_(
            Lead.status.is_(None),
            ~Lead.status.in_([
                'Proposal Sent',
                'Advance Received'
            ])
        )
    )
    query = query.filter(
        ~Lead.lead_id.in_(
            db.session.query(
                RecordArchive.source_record_id
            ).filter_by(
                source_module='LEAD'
            )
        )
    )
    query = apply_export_filters(

        query=query,

        model=Lead,

        request=request,

        date_field="next_to_call",



        search_fields=[

            "name",

            "reference",

            "location",

            "phone",

            "responses",

            "recent"

        ]

    )

    lead_incharge = request.args.get(
        'lead_incharge',
        ''
    ).strip()

    if lead_incharge:
        query = query.filter(
            Lead.lead_incharge.ilike(
                f'%{lead_incharge}%'
            )
        )

    leads = query.order_by(

        Lead.lead_id.desc()

    ).all()

    owners = User.query.filter_by(

        role='COMMERCIALS'

    ).order_by(

        User.full_name

    ).all()
    incharge_users, sales_users = get_lead_assignment_users()
    shared_by_users = get_proposal_shared_by_users()
    return render_template(

        'add_lead.html',

        leads=leads,

        owners=owners,
        incharge_users=incharge_users,

        sales_users=sales_users,
        shared_by_users=shared_by_users,
        admin_view=(
            session.get('role')
            == 'ADMIN'
        ),

        page_view='commercial',

        clear_route='commercial_leads'

    )

@app.route('/commercial-meetings')
def commercial_meetings():

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):
        return redirect(
            url_for('dashboard')
        )

    query = Meeting.query
    query = query.filter(
        ~Meeting.meeting_id.in_(
            db.session.query(
                RecordArchive.source_record_id
            ).filter_by(
                source_module='MEETING'
            )
        )
    )
    query = apply_export_filters(

        query=query,

        model=Meeting,

        request=request,

        date_field="date_of_meeting",

        status_field="meeting_status",

        search_fields=[

            "firm_name",

            "name",

            "contact_no",

            "reference",

            "source",

            "email"

        ]

    )

    meetings = query.order_by(

        Meeting.date_of_meeting.desc()

    ).all()

    leads = Lead.query.all()
    return render_template(

        'add_meeting.html',

        meetings=meetings,

        leads=leads,

        admin_view=(

            session.get('role')

            == 'ADMIN'

        ),

        page_view='commercial',

        clear_route='commercial_meetings'

    )

@app.route('/commercial-visits')
def commercial_visits():

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):
        return redirect(
            url_for('dashboard')
        )

    commercial_users = User.query.filter_by(
        role='COMMERCIALS'
    ).all()

    usernames = [
        user.username
        for user in commercial_users
    ]

    visits = Visit.query.filter(
        Visit.record_owner.in_(
            usernames
        )
    ).all()

    meetings = Meeting.query.filter(
        Meeting.record_owner.in_(
            usernames
        )
    ).all()

    return render_template(

        'add_visit.html',

        visits=visits,

        meetings=meetings,

        admin_view=(
            session.get('role')
            == 'ADMIN'
        )

    )

@app.route('/commercial-drawings')
def commercial_drawings():

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):
        return redirect(
            url_for('dashboard')
        )

    commercial_users = User.query.filter_by(
        role='COMMERCIALS'
    ).all()

    usernames = [
        user.username
        for user in commercial_users
    ]

    drawings = Drawing.query.filter(
        Drawing.record_owner.in_(
            usernames
        )
    ).all()

    visits = Visit.query.filter(
        Visit.record_owner.in_(
            usernames
        )
    ).all()

    return render_template(

        'add_drawing.html',

        drawings=drawings,

        visits=visits,

        admin_view=(
            session.get('role')
            == 'ADMIN'
        )

    )

@app.route('/commercial-proposals')
def commercial_proposals():

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):
        return redirect(
            url_for('dashboard')
        )

    query = Proposal.query

    query = apply_export_filters(

        query=query,

        model=Proposal,

        request=request,

        date_field="next_to_call",

        status_field="status",

        search_fields=[

            "reference_no",

            "name",

            "phone_no_client",

            "source",

            "type",

            "reference_source_details",

            "phone_no_source",

            "contact_person",

            "phone_no_contact_person",

            "email",

            "site_address",

            "state",

            "type_of_units",

            "product",

            "proposal_prepared_by",

            "proposal_shared_by",

            "remarks"

        ]

    )

    proposals = query.order_by(

        Proposal.proposal_id.desc()

    ).all()

    meetings = Meeting.query.all()

    drawings = Drawing.query.all()
    incharge_users, sales_users = get_lead_assignment_users()
    shared_by_users = get_proposal_shared_by_users()
    return render_template(

        'add_proposal.html',

        proposals=proposals,

        meetings=meetings,

        drawings=drawings,
        incharge_users=incharge_users,

        sales_users=sales_users,
        shared_by_users=shared_by_users,
        admin_view=(

            session.get('role')

            == 'ADMIN'

        ),

        page_view='commercial',

        clear_route='commercial_proposals'

    )

@app.route('/commercial-sales')
def commercial_sales():

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):
        return redirect(
            url_for('dashboard')
        )

    commercial_users = User.query.filter_by(
        role='COMMERCIALS'
    ).all()

    usernames = [
        user.username
        for user in commercial_users
    ]

    sales = SalesPipeline.query.filter(
        SalesPipeline.record_owner.in_(
            usernames
        )
    ).all()

    proposals = Proposal.query.filter(
        Proposal.record_owner.in_(
            usernames
        )
    ).all()

    return render_template(

        'add_sales.html',

        sales=sales,

        proposals=proposals,

        admin_view=(
            session.get('role')
            == 'ADMIN'
        )

    )

@app.route('/commercial-invoices')
def commercial_invoices():

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):
        return redirect(
            url_for('dashboard')
        )

    commercial_users = User.query.filter_by(
        role='COMMERCIALS'
    ).all()

    usernames = [
        user.username
        for user in commercial_users
    ]

    invoices = Invoice.query.filter(
        Invoice.record_owner.in_(
            usernames
        )
    ).all()

    sales = SalesPipeline.query.filter(
        SalesPipeline.record_owner.in_(
            usernames
        )
    ).all()

    return render_template(

        'add_invoice.html',

        invoices=invoices,

        sales=sales,

        admin_view=(
            session.get('role')
            == 'ADMIN'
        )

    )

@app.route('/commercial-clients')
def commercial_clients():

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):
        return redirect(
            url_for('dashboard')
        )

    search = request.args.get(
        'search',
        ''
    ).strip()

    query = Client.query

    if search:
        query = query.filter(
            or_(
                Client.client_name.ilike(f'%{search}%'),
                Client.property_type.ilike(f'%{search}%'),
                Client.nearest_metrostation.ilike(f'%{search}%'),
                Client.mail_id.ilike(f'%{search}%'),
                Client.state.ilike(f'%{search}%'),
                Client.mobile_no.ilike(f'%{search}%'),
                Client.product.ilike(f'%{search}%'),
                Client.filter_colour.ilike(f'%{search}%'),
                Client.remark.ilike(f'%{search}%')
            )
        )

    clients = query.all()

    latest_complaint_dates = dict(
        db.session.query(
            Complaint.client_id,
            func.max(Complaint.complaint_date)
        ).group_by(
            Complaint.client_id
        ).all()
    )

    proposals = Proposal.query.all()

    invoices = Invoice.query.all()

    return render_template(

        'add_client.html',

        clients=clients,

        latest_complaint_dates=latest_complaint_dates,

        proposals=proposals,

        invoices=invoices,

        admin_view=(
            session.get('role')
            == 'ADMIN'
        )

    )

@app.route(
    '/organization'
)
def organization():
    start = time.perf_counter()
    if session.get(
        'role'
    ) != 'ADMIN':

        return redirect(
            url_for(
                'dashboard'
            )
        )
    total_leads = Lead.query.filter(
        or_(
            Lead.status.is_(None),
            ~Lead.status.in_([
                'Proposal Sent',
                'Advance Received'
            ])
        )
    ).count()
    total_meetings = Meeting.query.count()
    total_visits = Visit.query.count()
    total_drawings = Drawing.query.count()
    total_proposals = Proposal.query.count()
    total_sales = SalesPipeline.query.count()
    total_invoices = Invoice.query.count()
    total_clients = Client.query.count()

    return render_template(
        'organization.html',
        total_leads=total_leads,
        total_meetings=total_meetings,
        total_visits=total_visits,
        total_drawings=total_drawings,
        total_proposals=total_proposals,
        total_sales=total_sales,
        total_invoices=total_invoices,
        total_clients=total_clients
    )

@app.route(
    '/organization-leads'
)
def organization_leads():

    if session.get(
        'role'
    ) != 'ADMIN':

        return redirect(
            url_for(
                'dashboard'
            )
        )

    query = Lead.query
    query = query.filter(
        or_(
            Lead.status.is_(None),
            ~Lead.status.in_([
                'Proposal Sent',
                'Advance Received'
            ])
        )
    )
    query = query.filter(
        ~Lead.lead_id.in_(
            db.session.query(
                RecordArchive.source_record_id
            ).filter_by(
                source_module='LEAD'
            )
        )
    )
    query = apply_export_filters(

        query=query,

        model=Lead,

        request=request,

        date_field="next_to_call",

        owner_field="record_owner",

        search_fields=[

            "name",

            "reference",

            "location",

            "phone",

            "responses",

            "recent"

        ]

    )

    leads = query.order_by(
        Lead.lead_id.desc()
    ).all()

    owners = User.query.order_by(
        User.full_name
    ).all()

    return render_template(

        'organization_leads.html',

        leads=leads,

        owners=owners,

        page_view='organization',

        clear_route='organization_leads'

    )

@app.route('/organization-meetings')
def organization_meetings():

    if session.get('role') != 'ADMIN':
        return redirect(url_for('dashboard'))

    query = Meeting.query
    query = query.filter(
        ~Meeting.meeting_id.in_(
            db.session.query(
                RecordArchive.source_record_id
            ).filter_by(
                source_module='MEETING'
            )
        )
    )
    query = apply_export_filters(

        query=query,

        model=Meeting,

        request=request,

        date_field="date_of_meeting",

        status_field="meeting_status",

        owner_field="record_owner",

        search_fields=[

            "firm_name",

            "name",

            "contact_no",

            "reference",

            "source",

            "email"

        ]

    )

    meetings = query.order_by(

        Meeting.date_of_meeting.desc()

    ).all()

    owners = User.query.order_by(

        User.full_name

    ).all()

    return render_template(

        'organization_meetings.html',

        meetings=meetings,

        owners=owners,

        page_view='organization',

        clear_route='organization_meetings'

    )

@app.route('/organization-visits')
def organization_visits():

    if session.get('role') != 'ADMIN':
        return redirect(url_for('dashboard'))

    search = request.args.get('search')

    query = Visit.query

    if search:

        query = query.filter(

            or_(

                Visit.company_name.ilike(
                    f'%{search}%'
                ),

                Visit.person_name.ilike(
                    f'%{search}%'
                ),

                Visit.contact_no.ilike(
                    f'%{search}%'
                ),

                Visit.record_owner.ilike(
                    f'%{search}%'
                )

            )

        )

    visits = query.all()

    return render_template(

        'organization_visits.html',

        visits=visits,

        search=search

    )

@app.route('/organization-drawings')
def organization_drawings():

    if session.get('role') != 'ADMIN':
        return redirect(url_for('dashboard'))

    search = request.args.get('search')

    query = Drawing.query

    if search:

        query = query.filter(

            or_(

                Drawing.name.ilike(
                    f'%{search}%'
                ),

                Drawing.address.ilike(
                    f'%{search}%'
                ),

                Drawing.record_owner.ilike(
                    f'%{search}%'
                )

            )

        )

    drawings = query.all()

    return render_template(

        'organization_drawings.html',

        drawings=drawings,

        search=search

    )

@app.route('/organization-proposals')
def organization_proposals():

    if session.get('role') != 'ADMIN':
        return redirect(url_for('dashboard'))

    query = Proposal.query

    query = apply_export_filters(

        query=query,

        model=Proposal,

        request=request,

        date_field="next_to_call",

        status_field="status",

        owner_field="record_owner",

        search_fields=[

            "reference_no",

            "name",

            "phone_no_client",

            "source",

            "type",

            "reference_source_details",

            "phone_no_source",

            "contact_person",

            "phone_no_contact_person",

            "email",

            "site_address",

            "state",

            "type_of_units",

            "product",

            "proposal_prepared_by",

            "proposal_shared_by",

            "remarks"

        ]

    )

    proposals = query.order_by(

        Proposal.proposal_id.desc()

    ).all()

    owners = User.query.order_by(

        User.full_name

    ).all()

    return render_template(

        'organization_proposals.html',

        proposals=proposals,

        owners=owners,

        page_view='organization',

        clear_route='organization_proposals'

    )

@app.route('/organization-sales')
def organization_sales():

    if session.get('role') != 'ADMIN':
        return redirect(url_for('dashboard'))

    search = request.args.get('search')

    query = SalesPipeline.query

    if search:

        query = query.filter(

            or_(

                SalesPipeline.name.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.contact_no.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.project_stage.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.record_owner.ilike(
                    f'%{search}%'
                )

            )

        )

    sales = query.all()

    return render_template(

        'organization_sales.html',

        sales=sales,

        search=search

    )

@app.route(
    '/organization-invoices',
    methods=['GET', 'POST']
)
def organization_invoices():

    if session.get('role') != 'ADMIN':
        return redirect(url_for('dashboard'))

    if request.method == 'POST':

        sales_id = request.form.get(
            'sales_id'
        )

        doi_input = request.form.get(
            'doi'
        )

        if doi_input:

            doi = datetime.strptime(
                doi_input,
                '%Y-%m-%d'
            ).date()

        else:

            doi = None

        invoice_no = request.form.get(
            'invoice_no'
        )

        name = request.form.get(
            'name'
        )

        gst_no = request.form.get(
            'gst_no'
        )

        product_sold = request.form.get(
            'product_sold'
        )



        total_units = request.form.get(
            'total_units'
        )

        price_of_units = request.form.get(
            'price_of_units'
        )

        first_year_cmc = request.form.get(
            'first_year_cmc'
        )

        installation = request.form.get(
            'installation'
        )

        total_sensor = request.form.get(
            'total_sensor'
        )

        sensor_cost = request.form.get(
            'sensor_cost'
        )

        revenue = request.form.get(
            'revenue'
        )

        total_revenue = request.form.get(
            'total_revenue'
        )





        invoice = Invoice(

            sales_id=sales_id,

            name=name,

            doi=doi,

            invoice_no=invoice_no,

            gst_no=gst_no,

            product_sold=product_sold,

            total_units=total_units,

            price_of_units=price_of_units,

            first_year_cmc=first_year_cmc,

            installation=installation,

            total_sensor=total_sensor,

            sensor_cost=sensor_cost,

            revenue=revenue,

            total_revenue=total_revenue,


            record_owner=session[
                'username'
            ]
        )

        db.session.add(
            invoice
        )
        db.session.flush()
        invoice_files = request.files.getlist(
            'invoice_files'
        )

        for file in invoice_files:

            if file and file.filename:

                filename = secure_filename(
                    file.filename
                )

                relative_path = (
                    'invoices/' +
                    filename
                )

                file.save(

                    os.path.join(

                        app.config[
                            'UPLOAD_FOLDER'
                        ],

                        relative_path

                    )

                )

                new_file = InvoiceFile(

                    invoice_id=
                    invoice.invoice_id,

                    file_name=filename,

                    file_path=relative_path,

                    file_type=file.content_type

                )

                db.session.add(
                    new_file
                )
        log_activity(

            'INVOICE',

            invoice.invoice_id,

            'CREATED'

        )
        db.session.commit()

        return redirect(
            url_for(
                'add_invoice'
            )
        )

    search=request.args.get(
        'search'
    )
    start_date = request.args.get(
        'start_date'
    )

    end_date = request.args.get(
        'end_date'
    )

    owner = request.args.get(
        'owner'
    )
    if session.get(
        'role'
    ) == 'SALES':

        base_query = Invoice.query.filter_by(

            record_owner=session[
                'username'
            ]

        )

    elif session.get(
        'role'
    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [
            user.username
            for user in commercial_users
        ]

        base_query = Invoice.query.filter(

            Invoice.record_owner.in_(
                usernames
            )

        )

    else:

        base_query = Invoice.query

    if search:

        base_query = base_query.filter(

            or_(

                Invoice.name.ilike(
                    f'%{search}%'
                ),

                Invoice.invoice_no.ilike(
                    f'%{search}%'
                ),

                Invoice.gst_no.ilike(
                    f'%{search}%'
                ),

                Invoice.product_sold.ilike(
                    f'%{search}%'
                )

            )

        )

    if start_date:

        base_query = base_query.filter(

            Invoice.doi >= start_date

        )

    if end_date:

        base_query = base_query.filter(

            Invoice.doi <= end_date

        )

    if owner:

        base_query = base_query.filter(

            Invoice.record_owner == owner

        )

    all_invoices = base_query.order_by(

        Invoice.invoice_id.desc()

    ).all()

    if session.get(
        'role'
    ) == 'SALES':

        all_sales = SalesPipeline.query.filter_by(

            record_owner=session[
                'username'
            ]

        ).all()

    elif session.get(
        'role'
    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [
            user.username
            for user in commercial_users
        ]

        all_sales = SalesPipeline.query.filter(

            SalesPipeline.record_owner.in_(
                usernames
            )

        ).all()

    else:

        all_sales = SalesPipeline.query.all()

    owners = db.session.query(

        Invoice.record_owner

    ).distinct().all()

    return render_template(

        'organization_invoices.html',

        invoices=all_invoices,

        sales=all_sales,

        search=search,

        start_date=start_date,

        end_date=end_date,

        owner=owner,

        owners=owners,

        page_view='organization'

    )

@app.route('/organization-clients')
def organization_clients():

    if session.get('role') != 'ADMIN':
        return redirect(url_for('dashboard'))

    search = request.args.get('search')

    query = Client.query

    if search:
        query = query.filter(
            or_(
                Client.client_name.ilike(f'%{search}%'),
                Client.mobile_no.ilike(f'%{search}%'),
                Client.product.ilike(f'%{search}%'),
                Client.record_owner.ilike(f'%{search}%')
            )
        )

    clients = query.all()

    latest_complaint_dates = dict(
        db.session.query(
            Complaint.client_id,
            func.max(Complaint.complaint_date)
        ).group_by(
            Complaint.client_id
        ).all()
    )

    for client in clients:
        update_client_status(client)

    db.session.commit()

    return render_template(
        "organization_clients.html",
        organization_clients=clients,
        latest_complaint_dates=latest_complaint_dates,
        search=search
    )

@app.route(
    '/global-search'
)
def global_search():

    search = request.args.get(
        'search',
        ''
    )

    leads = []
    meetings = []
    visits = []
    drawings = []
    proposals = []
    sales = []
    invoices = []
    clients = []
    services = []
    installations = []

    if search:

        leads = search_records(
            Lead,
            [
                Lead.name,
                Lead.reference,
                Lead.location,
                Lead.phone,
                Lead.responses,
                Lead.recent
            ],
            search
        )

        leads = [
            lead
            for lead in leads
            if (
                lead.status not in (
                    'Proposal Sent',
                    'Advance Received'
                )
                and lead.lead_id not in {
                    row[0]
                    for row in db.session.query(
                        RecordArchive.source_record_id
                    ).filter_by(
                        source_module='LEAD'
                    ).all()
                }
            )
        ]

        meetings = search_records(

            Meeting,

            [

                Meeting.meeting_fixed_by,

                Meeting.source,

                Meeting.name,

                Meeting.reference,

                Meeting.firm_name,

                Meeting.designation,

                Meeting.address,

                Meeting.state,

                Meeting.contact_no,

                Meeting.email,

                Meeting.mode_of_meeting,

                Meeting.meeting_status,

                Meeting.meeting_conducted_by,

                Meeting.final_remarks,

                Meeting.reason_for_reschedule,

                Meeting.remarks

            ],

            search

        )

        visits = search_records(

            Visit,

            [

                Visit.state,

                Visit.region,

                Visit.abc,

                Visit.company_name,

                Visit.person_name,

                Visit.designation,

                Visit.contact_no,

                Visit.address,

                Visit.brief

            ],

            search

        )

        drawings = search_records(

            Drawing,

            [

                Drawing.name,

                Drawing.address,

                Drawing.moca

            ],

            search

        )

        proposals = search_records(

            Proposal,

            [

                Proposal.reference_no,

                Proposal.name,

                Proposal.phone_no_client,

                Proposal.source,

                Proposal.type,

                Proposal.reference_source_details,

                Proposal.phone_no_source,

                Proposal.contact_person,

                Proposal.phone_no_contact_person,

                Proposal.email,

                Proposal.site_address,

                Proposal.state,

                Proposal.type_of_units,

                Proposal.product,

                Proposal.proposal_prepared_by,

                Proposal.proposal_shared_by,

                Proposal.status,

                Proposal.remarks

            ],

            search

        )
        sales = search_records(

            SalesPipeline,

            [

                SalesPipeline.name,

                SalesPipeline.reference_no,

                SalesPipeline.project_stage,

                SalesPipeline.moc,

                SalesPipeline.source,

                SalesPipeline.next_action,

                SalesPipeline.address,

                SalesPipeline.contact_no,

                SalesPipeline.project_type,

                SalesPipeline.category,

                SalesPipeline.email_id,

                SalesPipeline.site_incharge,

                SalesPipeline.site_incharge_contact,

                SalesPipeline.gst_no,

                SalesPipeline.sales_person

            ],

            search

        )

        invoices = search_records(

            Invoice,

            [

                Invoice.name,

                Invoice.invoice_no,

                Invoice.gst_no,

                Invoice.product_sold

            ],

            search

        )

        clients = search_records(

            Client,

            [

                Client.client_name,

                Client.property_type,

                Client.nearest_metrostation,

                Client.mail_id,

                Client.state,

                Client.mobile_no,

                Client.product,

                Client.filter_colour,

                Client.remark

            ],

            search

        )

        services = get_record_query(
            CustomerCareCard
        )

        services = services.join(

            Client,

            CustomerCareCard.client_id ==
            Client.client_id

        ).filter(

            or_(

                Client.client_name.ilike(
                    f'%{search}%'
                ),

                Client.mobile_no.ilike(
                    f'%{search}%'
                ),

                Client.product.ilike(
                    f'%{search}%'
                ),

                CustomerCareCard.service_of.ilike(
                    f'%{search}%'
                ),

                CustomerCareCard.serviced_by.ilike(
                    f'%{search}%'
                ),

                CustomerCareCard.remark.ilike(
                    f'%{search}%'
                ),

                CustomerCareCard.miscellaneous_messages.ilike(
                    f'%{search}%'
                ),

                CustomerCareCard.tips_and_tricks.ilike(
                    f'%{search}%'
                ),

                CustomerCareCard.referrals_program.ilike(
                    f'%{search}%'
                )

            )

        ).all()

        installation_query = get_record_query(
            Installation
        )

        installation_query = installation_query.join(

            SalesPipeline,

            Installation.sales_id ==
            SalesPipeline.sales_id

        ).filter(

            or_(

                Installation.installation_for.ilike(
                    f'%{search}%'
                ),

                Installation.piping_type.ilike(
                    f'%{search}%'
                ),

                Installation.machine_position.ilike(
                    f'%{search}%'
                ),

                Installation.installation_status.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.name.ilike(
                    f'%{search}%'
                ),

                SalesPipeline.reference_no.ilike(
                    f'%{search}%'
                )

            )

        )

        installations = installation_query.all()

    return render_template(

        'global_search.html',

        search=search,

        leads=leads,

        meetings=meetings,

        visits=visits,

        drawings=drawings,

        proposals=proposals,

        sales=sales,

        invoices=invoices,

        clients=clients,

        services=services,

        installations=installations,

        can_view_search_result=
            can_view_search_result,

        can_edit_search_result=
            can_edit_search_result,

        can_delete_search_result=
            can_delete_search_result

    )

@app.route('/tasks')
def tasks():

    if 'user_id' not in session:

        return redirect(
            url_for('login')
        )
    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):

        return redirect(
            url_for('dashboard')
        )
    today = date.today()

    tomorrow = today + timedelta(days=1)

    week_end = today + timedelta(days=7)


    # ADMIN: show only owner-wise follow-up summaries.
    if session.get('role') == 'ADMIN':

        def owner_followup_counts(owner_usernames):

            counts = {
                'overdue': 0,
                'today': 0,
                'tomorrow': 0,
                'week': 0,
                'total': 0
            }

            if not owner_usernames:
                return counts

            model_fields = (
                (
                    Lead,
                    Lead.lead_id,
                    Lead.next_to_call,
                    'LEAD'
                ),
                (
                    Meeting,
                    Meeting.meeting_id,
                    Meeting.date_to_call_next,
                    'MEETING'
                ),
                (
                    Proposal,
                    Proposal.proposal_id,
                    Proposal.next_to_call,
                    'PROPOSAL'
                ),
                (
                    SalesPipeline,
                    SalesPipeline.sales_id,
                    SalesPipeline.followup_date,
                    None
                )
            )

            for model, id_column, date_column, module_name in model_fields:

                owner_query = model.query.filter(
                    model.record_owner.in_(owner_usernames),
                    date_column.isnot(None),
                    date_column <= week_end
                )

                if module_name:

                    owner_query = owner_query.filter(
                        ~id_column.in_(
                            db.session.query(
                                RecordArchive.source_record_id
                            ).filter_by(
                                source_module=module_name
                            )
                        )
                    )
                if model is Lead:

                    owner_query = owner_query.filter(
                        or_(
                            Lead.status.is_(None),
                            ~Lead.status.in_([
                                'Proposal Sent',
                                'Advance Received'
                            ])
                        )
                    )
                counts['overdue'] += owner_query.filter(
                    date_column < today
                ).count()

                counts['today'] += owner_query.filter(
                    date_column == today
                ).count()

                counts['tomorrow'] += owner_query.filter(
                    date_column == tomorrow
                ).count()

                counts['week'] += owner_query.filter(
                    date_column > tomorrow
                ).count()

            counts['total'] = (
                counts['overdue']
                + counts['today']
                + counts['tomorrow']
                + counts['week']
            )

            return counts

        sales_followup_summary = []

        sales_users = User.query.filter_by(
            role='SALES'
        ).order_by(
            User.full_name.asc(),
            User.username.asc()
        ).all()

        for sales_user in sales_users:

            counts = owner_followup_counts([
                sales_user.username
            ])

            sales_followup_summary.append({
                'name': sales_user.full_name or sales_user.username,
                'username': sales_user.username,
                **counts
            })

        commercial_usernames = [
            user.username
            for user in User.query.filter_by(
                role='COMMERCIALS'
            ).all()
        ]

        commercials_followup_summary = owner_followup_counts(
            commercial_usernames
        )

        return render_template(
            'tasks.html',
            today=today,
            sales_followup_summary=sales_followup_summary,
            commercials_followup_summary=commercials_followup_summary
        )

    lead_base, meeting_base, proposal_base, pipeline_base, _, _ = get_role_queries(
        session['username'],
        session['role']
    )

    overdue_leads = lead_base.filter(
        Lead.next_to_call < today
    ).all()

    today_leads = lead_base.filter(
        Lead.next_to_call == today
    ).all()

    tomorrow_leads = lead_base.filter(
        Lead.next_to_call == tomorrow
    ).all()

    week_leads = lead_base.filter(
        Lead.next_to_call > tomorrow,
        Lead.next_to_call <= week_end
    ).all()


    overdue_meetings = meeting_base.filter(
        Meeting.date_to_call_next < today
    ).all()

    today_meetings = meeting_base.filter(
        Meeting.date_to_call_next == today
    ).all()

    tomorrow_meetings = meeting_base.filter(
        Meeting.date_to_call_next == tomorrow
    ).all()

    week_meetings = meeting_base.filter(
        Meeting.date_to_call_next > tomorrow,
        Meeting.date_to_call_next <= week_end
    ).all()

    overdue_proposals = proposal_base.filter(
        Proposal.next_to_call < today
    ).all()

    today_proposals = proposal_base.filter(
        Proposal.next_to_call == today
    ).all()

    tomorrow_proposals = proposal_base.filter(
        Proposal.next_to_call == tomorrow
    ).all()

    week_proposals = proposal_base.filter(
        Proposal.next_to_call > tomorrow,
        Proposal.next_to_call <= week_end
    ).all()

    overdue_pipeline = pipeline_base.filter(
        SalesPipeline.followup_date < today
    ).all()

    today_pipeline = pipeline_base.filter(
        SalesPipeline.followup_date == today
    ).all()

    tomorrow_pipeline = pipeline_base.filter(
        SalesPipeline.followup_date == tomorrow
    ).all()

    week_pipeline = pipeline_base.filter(
        SalesPipeline.followup_date > tomorrow,
        SalesPipeline.followup_date <= week_end
    ).all()


    return render_template(

        'tasks.html',

        today=today,

        overdue_leads=
            overdue_leads,

        today_leads=
            today_leads,

        tomorrow_leads=
            tomorrow_leads,

        week_leads=
            week_leads,

        overdue_meetings=
            overdue_meetings,

        today_meetings=
            today_meetings,

        tomorrow_meetings=
            tomorrow_meetings,

        week_meetings=
            week_meetings,

        overdue_proposals=
            overdue_proposals,

        today_proposals=
            today_proposals,

        tomorrow_proposals=
            tomorrow_proposals,

        week_proposals=
            week_proposals,

        overdue_pipeline=overdue_pipeline,

        today_pipeline=today_pipeline,

        tomorrow_pipeline=tomorrow_pipeline,

        week_pipeline=week_pipeline

    )

@app.route('/services-due')
def service_due():

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )




    service_due_clients = []

    for client in Client.query.all():

        update_client_status(client)

        if client.service_due == "YES":
            service_due_clients.append(client)

    db.session.commit()


    service_due_clients.sort(

        key=lambda x:
        x.last_service_date
        or x.activation_date
        or date.min

    )



    return render_template(
        'service_due.html',
        service_due_clients=service_due_clients
    )

@app.route('/cmc-due')
def cmc_due():

    if not has_access(
        'ADMIN',
        'COMMERCIALS'
    ):

        return redirect(
            url_for('dashboard')
        )

    today = date.today()

    for client in Client.query.all():
        update_client_status(client)

    db.session.commit()

    cmc_due_clients = Client.query.filter(
        Client.cmc_applicable == "YES",
        Client.cmc_due == "YES"
    ).order_by(
        Client.cmc_due_days.desc()
    ).all()

    return render_template(
        'cmc_due.html',
        cmc_due_clients=cmc_due_clients
    )

@app.route(
    '/complete-lead-followup/<int:lead_id>'
)
def complete_lead_followup(lead_id):
    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):

        return redirect(
            url_for('dashboard')
        )
    lead = Lead.query.get_or_404(
        lead_id
    )

    completed_task = CompletedTask(

        module_type='LEAD',

        record_id=lead.lead_id,

        task_name=lead.name,

        completed_by=session.get(
            'username'
        )

    )

    db.session.add(
        completed_task
    )

    lead.next_to_call = None
    db.session.flush()
    log_activity(

        'TASK',

        lead_id,

        'COMPLETED'

    )
    db.session.commit()

    return redirect(
        url_for('tasks')
    )

@app.route(
    '/complete-meeting-followup/<int:meeting_id>'
)
def complete_meeting_followup(meeting_id):
    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):

        return redirect(
            url_for('dashboard')
        )
    meeting = Meeting.query.get_or_404(
        meeting_id
    )

    completed_task = CompletedTask(

        module_type='MEETING',

        record_id=meeting.meeting_id,

        task_name=meeting.name,

        completed_by=session.get(
            'username',
            'Unknown User'
        )

    )
    db.session.add(
        completed_task
    )

    meeting.date_to_call_next = None
    db.session.flush()
    log_activity(

        'TASK',

        meeting_id,

        'COMPLETED'

    )

    db.session.commit()

    return redirect(
        url_for('tasks')
    )

@app.route(
    '/complete-proposal-followup/<int:proposal_id>'
)
def complete_proposal_followup(
    proposal_id
):
    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):

        return redirect(
            url_for('dashboard')
        )
    proposal = Proposal.query.get_or_404(
        proposal_id
    )

    completed_task = CompletedTask(

        module_type='PROPOSAL',

        record_id=proposal.proposal_id,

        task_name=proposal.name,

        completed_by=session.get(
            'username',
            'Unknown User'
        )

    )

    db.session.add(
        completed_task
    )

    proposal.next_to_call = None
    db.session.flush()
    log_activity(

        'TASK',

        proposal_id,

        'COMPLETED'

    )

    db.session.commit()

    return redirect(
        url_for('tasks')
    )

@app.route(
    '/complete-pipeline-followup/<int:sales_id>'
)
def complete_pipeline_followup(sales_id):

    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):

        return redirect(
            url_for('dashboard')
        )

    pipeline = SalesPipeline.query.get_or_404(
        sales_id
    )

    completed_task = CompletedTask(

        module_type='PIPELINE',

        record_id=pipeline.sales_id,

        task_name=pipeline.name,

        completed_by=session.get(
            'username',
            'Unknown User'
        )

    )

    db.session.add(
        completed_task
    )

    pipeline.followup_date = None

    db.session.flush()

    log_activity(

        'TASK',

        sales_id,

        'COMPLETED'

    )

    db.session.commit()

    return redirect(
        url_for('tasks')
    )

@app.route('/completed-tasks')
def completed_tasks():

    if 'user_id' not in session:

        return redirect(
            url_for('login')
        )
    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):

        return redirect(
            url_for('dashboard')
        )
    search = request.args.get(
        'search'
    )

    if session.get(
        'role'
    ) == 'SALES':

        query = CompletedTask.query.filter(

            CompletedTask.completed_by ==
            session['username']

        )

    elif session.get(
        'role'
    ) == 'COMMERCIALS':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [

            user.username

            for user in commercial_users

        ]

        query = CompletedTask.query.filter(

            CompletedTask.completed_by.in_(
                usernames
            )

        )

    else:

        query = CompletedTask.query

    if search:

        query = query.filter(

            or_(

                CompletedTask.module_type.ilike(
                    f'%{search}%'
                ),

                CompletedTask.task_name.ilike(
                    f'%{search}%'
                ),

                CompletedTask.completed_by.ilike(
                    f'%{search}%'
                )

            )

        )

    tasks = query.order_by(
        CompletedTask.completed_on.desc()
    ).all()

    return render_template(

        'completed_tasks.html',

        tasks=tasks,

        search=search

    )

@app.route('/activity-logs')
def activity_logs():

    if session.get('role') != 'ADMIN':

        return redirect(
            url_for('dashboard')
        )

    search = request.args.get(
        'search'
    )

    query = ActivityLog.query

    if search:

        query = query.filter(

            or_(

                ActivityLog.module_name.ilike(
                    f'%{search}%'
                ),

                ActivityLog.action.ilike(
                    f'%{search}%'
                ),

                ActivityLog.performed_by.ilike(
                    f'%{search}%'
                )

            )

        )

    logs = query.order_by(

        ActivityLog.performed_on.desc()

    ).all()

    return render_template(

        'activity_logs.html',

        logs=logs,

        search=search

    )

@app.route('/productivity')
def productivity():

    if session.get('role') != 'ADMIN':

        return redirect(
            url_for('dashboard')
        )

    today = date.today()

    week_start = today - timedelta(
        days=today.weekday()
    )

    month_start = today.replace(
        day=1
    )

    search = request.args.get(
    'search'
)

    query = User.query.filter(
        User.is_active == 'YES'
    )

    if search:

        query = query.filter(

            or_(

                User.username.ilike(
                    f'%{search}%'
                ),

                User.full_name.ilike(
                    f'%{search}%'
                ),

                User.role.ilike(
                    f'%{search}%'
                )

            )

        )

    users = query.all()

    productivity_data = []

    for user in users:

        today_count = ActivityLog.query.filter(

            ActivityLog.performed_by ==
            user.username,

            func.date(
                ActivityLog.performed_on
            ) == today

        ).count()

        week_count = ActivityLog.query.filter(

            ActivityLog.performed_by ==
            user.username,

            ActivityLog.performed_on >=
            week_start

        ).count()

        month_count = ActivityLog.query.filter(

            ActivityLog.performed_by ==
            user.username,

            ActivityLog.performed_on >=
            month_start

        ).count()

        productivity_data.append({

            'username':
                user.username,

            'full_name':
                user.full_name,

            'role':
                user.role,

            'today':
                today_count,

            'week':
                week_count,

            'month':
                month_count

        })

    return render_template(

        'productivity.html',

        productivity_data=
            productivity_data,

        search=search

    )

@app.route(
    '/employee-activity/<username>'
)
def employee_activity(username):

    if session.get('role') != 'ADMIN':

        return redirect(
            url_for('dashboard')
        )

    search = request.args.get(
        'search'
    )

    query = ActivityLog.query.filter(

        ActivityLog.performed_by ==
        username

    )

    if search:

        query = query.filter(

            or_(

                ActivityLog.module_name.ilike(
                    f'%{search}%'
                ),

                ActivityLog.action.ilike(
                    f'%{search}%'
                ),

                ActivityLog.details.ilike(
                    f'%{search}%'
                )

            )

        )

    logs = query.order_by(

        ActivityLog.performed_on.desc()

    ).all()
    return render_template(

        'employee_activity.html',

        logs=logs,

        username=username,

        search=search

    )

@app.route('/delete-requests')
def delete_requests():

    if session.get('role') != 'ADMIN':

        return redirect(
            url_for('dashboard')
        )

    search = request.args.get(
        'search'
    )

    query = DeleteRequest.query

    if search:

        query = query.filter(

            or_(

                DeleteRequest.module_name.ilike(
                    f'%{search}%'
                ),

                DeleteRequest.requested_by.ilike(
                    f'%{search}%'
                ),

                DeleteRequest.status.ilike(
                    f'%{search}%'
                ),

                DeleteRequest.reason.ilike(
                    f'%{search}%'
                )

            )

        )

    requests = query.order_by(

        DeleteRequest.requested_on.desc()

    ).all()

    return render_template(

        'delete_requests.html',

        requests=requests,

        search=search

    )

@app.route(
    '/view-delete-request/<int:request_id>'
)
def view_delete_request(request_id):

    if session.get('role') != 'ADMIN':

        return redirect(
            url_for('dashboard')
        )

    request_obj = DeleteRequest.query.get_or_404(
        request_id
    )

    detail_routes = {
        'LEAD': (Lead, 'lead_details', 'lead_id'),
        'MEETING': (Meeting, 'meeting_details', 'meeting_id'),
        'VISIT': (Visit, 'visit_details', 'visit_id'),
        'DRAWING': (Drawing, 'drawing_details', 'drawing_id'),
        'PROPOSAL': (Proposal, 'proposal_details', 'proposal_id'),
        'SALES': (SalesPipeline, 'sales_details', 'sales_id'),
        'INVOICE': (Invoice, 'invoice_details', 'invoice_id'),
        'INSTALLATION': (Installation, 'installation_details', 'installation_id'),
        'CLIENT': (Client, 'client_details', 'client_id'),
        'SERVICE': (CustomerCareCard, 'service_details', 'card_id')
    }

    route_info = detail_routes.get(
        request_obj.module_name
    )

    if not route_info:

        flash('Invalid record module.', 'danger')

        return redirect(
            url_for('delete_requests')
        )

    model, endpoint, id_field = route_info

    record = model.query.get(
        request_obj.record_id
    )

    if not record:

        flash('Original record could not be found.', 'danger')

        return redirect(
            url_for('delete_requests')
        )

    return redirect(
        url_for(
            endpoint,
            **{id_field: request_obj.record_id}
        )
    )

@app.route(
    '/permanently-delete-request/<int:request_id>',
    methods=['POST']
)
def permanently_delete_request(request_id):

    if session.get('role') != 'ADMIN':

        return redirect(
            url_for('dashboard')
        )

    request_obj = DeleteRequest.query.get_or_404(
        request_id
    )

    try:

        db.session.delete(
            request_obj
        )

        db.session.commit()

        flash(
            'Delete request removed successfully. Original record was not deleted.',
            'success'
        )

    except Exception:

        db.session.rollback()

        flash(
            'Unable to remove delete request.',
            'danger'
        )

    return redirect(
        url_for('delete_requests')
    )

@app.route(
    '/reject-delete-request/<int:request_id>'
)
def reject_delete_request(request_id):

    if session.get('role') != 'ADMIN':

        return redirect(
            url_for('dashboard')
        )

    request_obj = DeleteRequest.query.get_or_404(
        request_id
    )

    request_obj.status = 'REJECTED'
    db.session.flush()
    log_activity(

        request_obj.module_name,

        request_obj.record_id,

        'DELETE REJECTED'

    )

    db.session.commit()

    return redirect(
        url_for(
            'delete_requests'
        )
    )

@app.route(
    '/approve-delete-request/<int:request_id>'
)
def approve_delete_request(
    request_id
):

    if session.get(
        'role'
    ) != 'ADMIN':

        return redirect(
            url_for(
                'dashboard'
            )
        )

    request_obj = DeleteRequest.query.get_or_404(
        request_id
    )

    if request_obj.module_name == 'LEAD':

        record = Lead.query.get(
            request_obj.record_id
        )

    elif request_obj.module_name == 'MEETING':

        record = Meeting.query.get(
            request_obj.record_id
        )

    elif request_obj.module_name == 'PROPOSAL':

        record = Proposal.query.get(
            request_obj.record_id
        )

    elif request_obj.module_name == 'VISIT':

        record = Visit.query.get(
            request_obj.record_id
        )

    elif request_obj.module_name == 'DRAWING':

        record = Drawing.query.get(
            request_obj.record_id
        )

    elif request_obj.module_name == 'SALES':

        record = SalesPipeline.query.get(
            request_obj.record_id
        )

    elif request_obj.module_name == 'INVOICE':

        record = Invoice.query.get(
            request_obj.record_id
        )

    elif request_obj.module_name == 'CLIENT':

        record = Client.query.get(
            request_obj.record_id
        )

    elif request_obj.module_name == 'SERVICE':

        record = CustomerCareCard.query.get(
            request_obj.record_id
        )

    elif request_obj.module_name == 'INSTALLATION':

        record = Installation.query.get(
            request_obj.record_id
        )

    else:

        record = None

    try:

        if record:

            db.session.delete(
                record
            )

        request_obj.status = 'APPROVED'

        log_activity(

            request_obj.module_name,

            request_obj.record_id,

            'DELETE APPROVED'

        )

        db.session.commit()

        flash(

            'Delete request approved successfully.'

        )

    except Exception:

        db.session.rollback()

        flash(

            'Cannot delete because record is linked.'

        )

    return redirect(
        url_for(
            'delete_requests'
        )
    )


@app.route(
    '/generate-proposal/<int:proposal_id>'
)
def generate_proposal(proposal_id):

    proposal = Proposal.query.get_or_404(
        proposal_id
    )

    location = request.args.get(
        'location',
        'Others'
    )

    air_quality = get_air_quality(
        location
    )

    template_name = get_proposal_template(
        proposal
    )

    template_path = os.path.join(
        app.root_path,
        'templates',
        template_name
    )

    doc = DocxTemplate(
        template_path
    )

    mvc_units = Decimal(
        str(proposal.no_of_mvd_units or 0)
    )

    max_units = Decimal(
        str(proposal.no_of_mvd_max_units or 0)
    )

    total_units = mvc_units + max_units

    per_unit_cost = Decimal(
        str(proposal.per_unit_cost or 0)
    )

    per_unit_cost_max = Decimal(
        str(proposal.per_unit_cost_max_unit or 0)
    )

    discount_per_unit = Decimal(
        str(proposal.discount_per_unit or 0)
    )

    discount_per_max_unit = Decimal(
        str(proposal.discount_per_max_unit or 0)
    )

    installation_cost = Decimal(
        str(proposal.installation_cost or 0)
    )

    monitor_cost = Decimal(
        str(proposal.monitor_cost or 0)
    )

    no_of_monitors = Decimal(
        str(proposal.no_of_monitors or 0)
    )

    cmc_cost = Decimal(
        str(proposal.cmc_cost or 0)
    )

    total_mvd_cost = (
        mvc_units * (per_unit_cost - discount_per_unit)
    )

    total_mvd_max_cost = (
        max_units * (
            per_unit_cost_max - discount_per_max_unit
        )
    )

    total_cmc_cost = (
        total_units * cmc_cost
    )

    total_installation_cost = (
        total_units * installation_cost
    )

    total_monitor_cost = (
        no_of_monitors * monitor_cost
    )

    # CMC is shown separately and excluded from proposal total.

    total_amount = (
        total_mvd_cost
        + total_mvd_max_cost
        + total_installation_cost
        + total_monitor_cost
    )

    total_amount_in_words = (
        num2words(
            int(total_amount),
            lang='en_IN'
        )
        .replace(',', '')
        .title()
        + ' Rupees Only'
    )

    total_no_of_units_in_words = (
        num2words(
            int(total_units),
            lang='en_IN'
        )
        .title()
    )

    discounted_per_unit_cost = (
        per_unit_cost - discount_per_unit
    )

    discounted_per_max_unit_cost = (
        per_unit_cost_max - discount_per_max_unit
    )

    context = {

        'reference_no':
        proposal.reference_no or '',

        'name':
        proposal.name or '',

        'site_address':
        proposal.site_address or '',

        'date_of_proposal_sent':
        proposal.date_of_proposal_sent.strftime(
            '%d-%m-%Y'
        )
        if proposal.date_of_proposal_sent
        else '',

        'total_area_sqft':
        indian_format(
            proposal.total_area_sqft or 0
        ),

        'no_of_mvd_units':
        int(mvc_units),

        'no_of_mvd_max_units':
        int(max_units),

        'total_no_of_units':
        int(total_units),

        'total_no_of_units_in_words':
        total_no_of_units_in_words,

        'per_unit_cost':
        indian_format(per_unit_cost),

        'per_unit_cost_max_unit':
        indian_format(per_unit_cost_max),

        'discount_per_unit':
        indian_format(discount_per_unit),

        'discount_per_max_unit':
        indian_format(discount_per_max_unit),

        'discounted_per_unit_cost':
        indian_format(discounted_per_unit_cost),

        'discounted_per_max_unit_cost':
        indian_format(discounted_per_max_unit_cost),

        'total_mvd_cost':
        indian_format(total_mvd_cost),

        'total_mvd_max_cost':
        indian_format(total_mvd_max_cost),

        'cmc_starting_period':
        proposal.cmc_starting_period or '',

        'cmc_cost':
        indian_format(cmc_cost),

        'total_cmc_cost':
        indian_format(total_cmc_cost),

        'installation_cost':
        indian_format(installation_cost),

        'total_installation_cost':
        indian_format(total_installation_cost),

        'no_of_monitors':
        int(no_of_monitors),

        'monitor_cost':
        indian_format(monitor_cost),

        'total_monitor_cost':
        indian_format(total_monitor_cost),

        'total_amount':
        indian_format(total_amount),

        'total_amount_in_words':
        total_amount_in_words,

        'discount':
        indian_format(
            proposal.discount or 0
        ),

        'gst_percentage':
        indian_format(
            proposal.gst_percentage or 18
        ),

        'outdoor_pm25':
        air_quality['pm25'],

        'outdoor_pm10':
        air_quality['pm10'],

        'outdoor_co2':
        air_quality['co2']

    }

    doc.render(
        context
    )

    output_folder = os.path.join(
        app.root_path,
        'generated_proposals'
    )

    os.makedirs(
        output_folder,
        exist_ok=True
    )

    filename = (
        f'Proposal_{proposal.proposal_id}.docx'
    )

    output_path = os.path.join(
        output_folder,
        filename
    )

    doc.save(
        output_path
    )

    return send_file(
        output_path,
        as_attachment=True
    )

@app.route(
    '/generate-proforma/<int:proposal_id>'
)
def generate_proforma(

    proposal_id

):

    proposal = Proposal.query.get_or_404(

        proposal_id

    )

    proforma_no = request.args.get(

        'proforma_no'

    )

    proforma_date = parse_date(

        request.args.get(

            'proforma_date'

        )

    )

    hsn_code1 = request.args.get(
        'hsn_code1'
    )

    hsn_code2 = request.args.get(
        'hsn_code2'
    )

    hsn_code3 = request.args.get(
        'hsn_code3'
    )

    template_path = os.path.join(

        app.root_path,

        'templates',

        'proforma_invoice_template.docx'

    )

    doc = DocxTemplate(

        template_path

    )
    total_mvd_cost = (
        (proposal.no_of_mvd_units or 0) *
        float(proposal.per_unit_cost or 0)
    )

    total_cmc_cost = (
        (proposal.total_no_of_units or 0) *
        float(proposal.cmc_cost or 0)
    )

    total_installation_cost = (
        (proposal.total_no_of_units or 0) *
        float(proposal.installation_cost or 0)
    )

    total_amount_after_discount = (
        float(proposal.total_amount or 0)
        -
        float(proposal.discount or 0)
    )

    gst = total_amount_after_discount * 0.18

    final_amount = total_amount_after_discount + gst

    final_amount_in_words = (

        num2words(

            int(final_amount),

            lang='en_IN'

        )

        .replace(',', '')

        .title()

        + ' Rupees Only'

    )

    context = {

        'proforma_no':
        proforma_no,

        'proforma_date':
        proforma_date.strftime('%d-%m-%Y')
        if proforma_date
        else '',

        'name':
        proposal.name,

        'site_address':
        proposal.site_address,

        'hsn_code1':
        hsn_code1,

        'hsn_code2':
        hsn_code2,

        'hsn_code3':
        hsn_code3,

        'no_of_mvd_units':
        proposal.no_of_mvd_units,

        'total_no_of_units':
        proposal.total_no_of_units,

        'per_unit_cost':
        indian_format(
            proposal.per_unit_cost or 0
        ),

        'total_mvd_cost':
        indian_format(
            total_mvd_cost
        ),

        'cmc_cost':
        indian_format(
            proposal.cmc_cost or 0
        ),


        'installation_cost':
        indian_format(
            proposal.installation_cost or 0
        ),

        'total_installation_cost':
        indian_format(
            total_installation_cost or 0
        ),

        'total_amount_after_discount':
        indian_format(
             total_amount_after_discount
        ),

        'gst':
        indian_format(
            gst
        ),

        'final_amount':
        indian_format(
            final_amount
        ),

        'final_amount_in_words':
        final_amount_in_words

    }
    doc.render(

        context

    )

    output_folder = os.path.join(

        app.root_path,

        'generated_proformas'

    )

    os.makedirs(

        output_folder,

        exist_ok=True

    )

    filename = (

        f'Proforma_Invoice_{proposal.proposal_id}.docx'

    )

    output_path = os.path.join(

        output_folder,

        filename

    )

    doc.save(

        output_path

    )

    return send_file(

        output_path,

        as_attachment=True

    )

@app.route(
    '/generate-advance-receipt/<int:sales_id>',
    methods=['POST']
)
def generate_advance_receipt(

    sales_id

):

    sale = SalesPipeline.query.get_or_404(

        sales_id

    )

    payment_id = request.form.get(

        'payment_id'

    )

    payment = PaymentHistory.query.get_or_404(

        payment_id

    )

    receipt_no = request.form.get(

        'receipt_no'

    )

    receipt_date = parse_date(

        request.form.get(

            'receipt_date'

        )

    )

    hsn_code = request.form.get(

        'hsn_code'

    )

    template_path = os.path.join(

        app.root_path,

        'templates',

        'advance_receipt_template.docx'

    )

    doc = DocxTemplate(

        template_path

    )

    amount_in_words = (

        num2words(

            int(

                payment.payment_amount

            ),

            lang='en_IN'

        )

        .replace(

            ',',

            ''

        )

        .title()

        + ' Rupees Only'

    )

    context = {

        'receipt_no':
        receipt_no,

        'receipt_date':
        receipt_date.strftime(

            '%d-%m-%Y'

        )
        if receipt_date
        else '',

        'hsn_code':
        hsn_code,

        'name':
        sale.name,

        'address':
        sale.address,

        'revenue':
        indian_format(

            sale.revenue

        ),

        'total_revenue':
        indian_format(

            sale.total_revenue

        ),

        'total_units':
        sale.total_units or '',

        'payment_date':
        payment.payment_date.strftime(

            '%d-%m-%Y'

        ),

        'payment_mode':
        payment.payment_mode,

        'transaction_reference':
        payment.transaction_reference or '',

        'amount_received':
        indian_format(

            payment.payment_amount

        ),

        'amount_due':
        indian_format(

            sale.amount_due

        ),

        'amount_in_words':
        amount_in_words

    }

    doc.render(

        context

    )

    output_folder = os.path.join(

        app.root_path,

        'generated_advance_receipts'

    )

    os.makedirs(

        output_folder,

        exist_ok=True

    )

    filename = (

        f'Advance_Receipt_{sale.name}_{payment.payment_date:%d-%m-%Y}.docx'

    )

    output_path = os.path.join(

        output_folder,

        filename

    )

    doc.save(

        output_path

    )

    return send_file(

        output_path,

        as_attachment=True

    )

@app.route(
    '/reminders'
)
def reminders():

    if 'user_id' not in session:

        return redirect(
            url_for(
                'login'
            )
        )

    today = date.today()

    pending_reminders = Reminder.query.filter(

        Reminder.created_by == session.get(
            'username'
        ),

        Reminder.status == 'PENDING',

        Reminder.is_dismissed == False,

        or_(

            Reminder.snooze_until == None,

            Reminder.snooze_until <= datetime.now()

        )

    ).order_by(

        Reminder.reminder_date.asc(),

        Reminder.reminder_time.asc()

    ).all()

    completed_reminders = Reminder.query.filter(

        Reminder.created_by == session.get(
            'username'
        ),

        Reminder.status == 'COMPLETED'

    ).order_by(

        Reminder.created_on.desc()

    ).all()

    overdue_count = sum(

        1

        for reminder in pending_reminders

        if reminder.reminder_date < today

    )

    today_count = sum(

        1

        for reminder in pending_reminders

        if reminder.reminder_date == today

    )

    upcoming_count = sum(

        1

        for reminder in pending_reminders

        if reminder.reminder_date > today

    )

    return render_template(

        'reminders.html',

        reminders=pending_reminders,

        completed_reminders=completed_reminders,

        overdue_count=overdue_count,

        today_count=today_count,

        upcoming_count=upcoming_count,

        today=today

    )

@app.route(

    '/add-reminder',

    methods=['POST']

)
def add_reminder():

    if 'user_id' not in session:

        return redirect(

            url_for(

                'login'

            )

        )

    reminder = Reminder(

        title=request.form.get(

            'title'

        ),

        description=request.form.get(

            'description'

        ),

        reminder_date=parse_date(

            request.form.get(

                'reminder_date'

            )

        ),

        reminder_time=(

            datetime.strptime(

                request.form.get(

                    'reminder_time'

                ),

                '%H:%M'

            ).time()

            if request.form.get(

                'reminder_time'

            )

            else None

        ),

        priority=request.form.get(

            'priority'

        ),

        repeat_type=request.form.get(

            'repeat_type'

        ),

        created_by=session.get(

            'username'

        )

    )

    db.session.add(

        reminder

    )

    db.session.commit()

    flash(

        'Reminder added successfully.',

        'success'

    )

    return redirect(

        url_for(

            'reminders'

        )

    )

@app.route(

    '/edit-reminder/<int:reminder_id>',

    methods=['POST']

)
def edit_reminder(

    reminder_id

):

    if 'user_id' not in session:

        return redirect(

            url_for(

                'login'

            )

        )

    reminder = Reminder.query.get_or_404(

        reminder_id

    )

    if reminder.created_by != session.get(

        'username'

    ):

        flash(

            'You cannot edit this reminder.',

            'danger'

        )

        return redirect(

            url_for(

                'reminders'

            )

        )

    reminder.title = request.form.get(

        'title'

    )

    reminder.description = request.form.get(

        'description'

    )

    reminder.reminder_date = parse_date(

        request.form.get(

            'reminder_date'

        )

    )

    reminder.reminder_time = (

        datetime.strptime(

            request.form.get(

                'reminder_time'

            ),

            '%H:%M'

        ).time()

        if request.form.get(

            'reminder_time'

        )

        else None

    )

    reminder.priority = request.form.get(

        'priority'

    )

    reminder.repeat_type = request.form.get(

        'repeat_type'

    )

    db.session.commit()

    flash(

        'Reminder updated successfully.',

        'success'

    )

    return redirect(

        url_for(

            'reminders'

        )

    )

@app.route(

    '/complete-reminder/<int:reminder_id>'

)
def complete_reminder(

    reminder_id

):

    if 'user_id' not in session:

        return redirect(

            url_for(

                'login'

            )

        )

    reminder = Reminder.query.get_or_404(

        reminder_id

    )

    if reminder.created_by != session.get(

        'username'

    ):

        flash(

            'You cannot modify this reminder.',

            'danger'

        )

        return redirect(

            url_for(

                'reminders'

            )

        )

    reminder.status = 'COMPLETED'

    db.session.commit()

    flash(

        'Reminder marked as completed.',

        'success'

    )

    return redirect(

        url_for(

            'reminders'

        )

    )

@app.route(

    '/snooze-reminder/<int:reminder_id>',

    methods=['POST']

)
def snooze_reminder(

    reminder_id

):

    if 'user_id' not in session:

        return redirect(

            url_for(

                'login'

            )

        )

    reminder = Reminder.query.get_or_404(

        reminder_id

    )

    if reminder.created_by != session.get(

        'username'

    ):

        flash(

            'You cannot modify this reminder.',

            'danger'

        )

        return redirect(

            url_for(

                'reminders'

            )

        )

    snooze_option = request.form.get(

        'snooze_option'

    )

    custom_date = request.form.get(

        'custom_date'

    )

    now = datetime.now()

    if snooze_option == 'tomorrow':

        reminder.snooze_until = now + timedelta(

            days=1

        )

    elif snooze_option == '3days':

        reminder.snooze_until = now + timedelta(

            days=3

        )

    elif snooze_option == 'week':

        reminder.snooze_until = now + timedelta(

            days=7

        )

    elif snooze_option == 'custom' and custom_date:

        reminder.snooze_until = datetime.combine(

            parse_date(

                custom_date

            ),

            datetime.min.time()

        )



    db.session.commit()

    flash(

        'Reminder snoozed successfully.',

        'success'

    )

    return redirect(

        url_for(

            'reminders'

        )

    )

@app.route(

    '/delete-reminder/<int:reminder_id>',

    methods=['POST']

)
def delete_reminder(

    reminder_id

):

    if 'user_id' not in session:

        return redirect(

            url_for(

                'login'

            )

        )

    reminder = Reminder.query.get_or_404(

        reminder_id

    )

    if reminder.created_by != session.get(

        'username'

    ):

        flash(

            'You cannot delete this reminder.',

            'danger'

        )

        return redirect(

            url_for(

                'reminders'

            )

        )

    db.session.delete(

        reminder

    )

    db.session.commit()

    flash(

        'Reminder deleted successfully.',

        'success'

    )

    return redirect(

        url_for(

            'reminders'

        )

    )


@app.route(
    '/export-leads'
)
def export_leads():

    view = request.args.get(
        'view'
    )

    if view == 'organization':

        query = Lead.query

    elif view == 'commercial':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [

            user.username

            for user in commercial_users

        ]

        query = Lead.query.filter(

            Lead.record_owner.in_(
                usernames
            )

        )

    elif view == 'employee':

        username = request.args.get(
            'username'
        )

        query = Lead.query.filter_by(
            record_owner=username
        )

    else:

        query = Lead.query

    query = query.filter(
        ~Lead.lead_id.in_(
            db.session.query(
                RecordArchive.source_record_id
            ).filter_by(
                source_module='LEAD'
            )
        )
    )

    query = query.filter(
        or_(
            Lead.status.is_(None),
            ~Lead.status.in_([
                'Proposal Sent',
                'Advance Received'
            ])
        )
    )

    lead_incharge = request.args.get(
        'lead_incharge',
        ''
    ).strip()

    if lead_incharge:

        query = query.filter(
            Lead.lead_incharge.ilike(
                f'%{lead_incharge}%'
            )
        )

    query = apply_export_filters(

        query=query,

        model=Lead,

        request=request,

        date_field="next_to_call",

        owner_field="record_owner",

        search_fields=[

            "name",

            "reference",

            "location",

            "phone",

            "lead_incharge",

            "responses",

            "recent"

        ]

    )

    lead_columns = [
        column.name
        for column in Lead.__table__.columns
    ]

    lead_headers = [
        column.replace('_', ' ').title()
        for column in lead_columns
    ]

    return export_filtered_query(
        query=query,
        headers=lead_headers,
        fields=lead_columns,
        filename=f"Leads_{datetime.now():%d-%m-%Y}.xlsx"
    )

@app.route(
    '/export-meetings'
)
def export_meetings():

    view = request.args.get(
        'view'
    )

    if view == 'organization':

        query = Meeting.query

    elif view == 'commercial':

        commercial_users = User.query.filter_by(

            role='COMMERCIALS'

        ).all()

        usernames = [

            user.username

            for user in commercial_users

        ]

        query = Meeting.query.filter(

            Meeting.record_owner.in_(

                usernames

            )

        )

    elif view == 'employee':

        username = request.args.get(

            'username'

        )

        query = Meeting.query.filter_by(

            record_owner=username

        )

    else:

        query = Meeting.query

    query = apply_export_filters(

        query=query,

        model=Meeting,

        request=request,

        date_field="date_of_meeting",

        status_field="meeting_status",

        owner_field="record_owner",

        search_fields=[

            "firm_name",

            "name",

            "contact_no",

            "reference",

            "source",

            "email"

        ]

    )

    return export_filtered_query(

        query=query,

        headers=[

            "Meeting ID",

            "Company",

            "Contact Person",

            "Reference",

            "Source",

            "Contact Number",

            "Email",

            "Meeting Date",

            "Meeting Status",

            "Next Followup",

            "Record Owner"

        ],

        fields=[

            "meeting_id",

            "firm_name",

            "name",

            "reference",

            "source",

            "contact_no",

            "email",

            "date_of_meeting",

            "meeting_status",

            "date_to_call_next",

            "record_owner"

        ],

        filename=f"Meetings_{datetime.now():%d-%m-%Y}.xlsx"

    )

@app.route(
    '/export-proposals'
)
def export_proposals():

    view = request.args.get(
        'view'
    )

    if view == 'organization':

        query = Proposal.query

    elif view == 'commercial':

        commercial_users = User.query.filter_by(
            role='COMMERCIALS'
        ).all()

        usernames = [

            user.username

            for user in commercial_users

        ]

        query = Proposal.query.filter(

            Proposal.record_owner.in_(

                usernames

            )

        )

    elif view == 'employee':

        username = request.args.get(
            'username'
        )

        query = Proposal.query.filter_by(

            record_owner=username

        )

    else:

        query = Proposal.query

    query = query.filter(
        ~Proposal.proposal_id.in_(
            db.session.query(
                RecordArchive.source_record_id
            ).filter_by(
                source_module='PROPOSAL'
            )
        )
    )
    query = apply_export_filters(

        query=query,

        model=Proposal,

        request=request,

        date_field="next_to_call",

        status_field="status",

        owner_field="record_owner",

        search_fields=[

            "reference_no",

            "name",

            "phone_no_client",

            "source",

            "type",

            "reference_source_details",

            "phone_no_source",

            "contact_person",

            "phone_no_contact_person",

            "email",

            "site_address",

            "state",

            "type_of_units",

            "product",

            "proposal_prepared_by",

            "proposal_shared_by",

            "remarks"

        ]

    )

    proposal_columns = [
        column.name
        for column in Proposal.__table__.columns
    ]

    proposal_headers = [
        column.replace('_', ' ').title()
        for column in proposal_columns
    ]

    return export_filtered_query(
        query=query,
        headers=proposal_headers,
        fields=proposal_columns,
        filename=f"Proposals_{datetime.now():%d-%m-%Y}.xlsx"
    )

@app.route('/export-invoices')
def export_invoices():

    if not has_access(
        'ADMIN',
        'SALES',
        'COMMERCIALS'
    ):

        return redirect(
            url_for(
                'dashboard'
            )
        )

    view = request.args.get(
        'view',
        'my'
    )

    username = request.args.get(
        'username'
    )

    query = Invoice.query

    if view == 'employee':

        query = query.filter(

            Invoice.record_owner == username

        )

    elif view == 'organization':

        pass

    else:

        if session.get(
            'role'
        ) == 'SALES':

            query = query.filter(

                Invoice.record_owner == session[
                    'username'
                ]

            )

        elif session.get(
            'role'
        ) == 'COMMERCIALS':

            commercial_users = User.query.filter_by(

                role='COMMERCIALS'

            ).all()

            usernames = [

                user.username

                for user in commercial_users

            ]

            query = query.filter(

                Invoice.record_owner.in_(

                    usernames

                )

            )

    query = apply_export_filters(

        query=query,

        model=Invoice,

        request=request,

        date_field='doi',

        owner_field='record_owner',

        search_fields=[

            'name',

            'invoice_no',

            'gst_no',

            'product_sold'

        ]

    )

    invoices = query.order_by(

        Invoice.invoice_id.desc()

    ).all()

    wb = Workbook()

    ws = wb.active

    ws.title = 'Invoices'

    headers = [

        'Invoice ID',

        'Sales ID',

        'Name',

        'Date of Invoice',

        'Invoice No',

        'GST No',

        'Product',

        'Total Units',

        'Price of Units',

        'First Year CMC',

        'Installation',

        'Total Sensors',

        'Sensor Cost',

        'Revenue',

        'Total Revenue',

        'Record Owner'

    ]

    ws.append(

        headers

    )

    for invoice in invoices:

        ws.append([

            invoice.invoice_id,

            invoice.sales_id,

            invoice.name,

            invoice.doi,

            invoice.invoice_no,

            invoice.gst_no,

            invoice.product_sold,

            invoice.total_units,

            float(invoice.price_of_units or 0),

            float(invoice.first_year_cmc or 0),

            float(invoice.installation or 0),

            invoice.total_sensor,

            float(invoice.sensor_cost or 0),

            float(invoice.revenue or 0),

            float(invoice.total_revenue or 0),

            invoice.record_owner

        ])

    output = BytesIO()

    wb.save(

        output

    )

    output.seek(

        0

    )

    return send_file(

        output,

        as_attachment=True,

        download_name='Invoices.xlsx',

        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'

    )

@app.route('/route-planner')
def route_planner():

    if 'user_id' not in session:

        return redirect(
            url_for('login')
        )

    if not has_access(
        'ADMIN',
        'COMMERCIALS',
        'SALES'
    ):

        return redirect(
            url_for('dashboard')
        )

    return render_template(
        'route_planner.html'
    )

@app.route("/autocomplete-location")
def autocomplete_location():

    query = request.args.get("q", "").strip()

    if len(query) < 1:
        return jsonify([])

    sql = text("""
        SELECT
            area_name,
            city,
            latitude,
            longitude
        FROM area_master
        WHERE area_name LIKE :query
        ORDER BY area_name
        LIMIT 10
    """)

    result = db.session.execute(
        sql,
        {
            "query": f"{query}%"
        }
    )

    locations = []

    for row in result:
        locations.append({
            "display_name": f"{row.area_name}, {row.city}",
            "lat": float(row.latitude),
            "lon": float(row.longitude)
        })

    return jsonify(locations)

@app.route("/nearby-areas")

def nearby_areas():

    lat = request.args.get("lat", type=float)
    lng = request.args.get("lng", type=float)
    radius = request.args.get("radius", type=float)

    if lat is None or lng is None or radius is None:
        return jsonify([])

    sql = text("""
        SELECT
            area_id,
            area_name,
            city,
            latitude,
            longitude,
            place_type,

            (
                6371 * ACOS(
                    COS(RADIANS(:lat))
                    * COS(RADIANS(latitude))
                    * COS(RADIANS(longitude) - RADIANS(:lng))
                    + SIN(RADIANS(:lat))
                    * SIN(RADIANS(latitude))
                )
            ) AS distance

        FROM area_master

        HAVING distance <= :radius

        ORDER BY distance
    """)

    result = db.session.execute(
        sql,
        {
            "lat": lat,
            "lng": lng,
            "radius": radius
        }
    )

    rows = []

    for row in result:
        rows.append({
            "id": row.area_id,
            "name": row.area_name,
            "city": row.city,
            "lat": float(row.latitude),
            "lng": float(row.longitude),
            "distance": round(row.distance, 2),
            "type": row.place_type
        })

    return jsonify(rows)

@app.route("/nearby-services")
def nearby_services():

    lat = request.args.get("lat", type=float)
    lng = request.args.get("lng", type=float)
    radius = request.args.get("radius", type=float)

    if lat is None or lng is None or radius is None:
        return jsonify([])

    sql = text("""
        SELECT
            client_id,
            client_name,
            address,
            latitude,
            longitude,

            (
                6371 * ACOS(
                    COS(RADIANS(:lat))
                    * COS(RADIANS(latitude))
                    * COS(RADIANS(longitude) - RADIANS(:lng))
                    + SIN(RADIANS(:lat))
                    * SIN(RADIANS(latitude))
                )
            ) AS distance

        FROM client

        WHERE
            service_due='YES'
            AND latitude IS NOT NULL
            AND longitude IS NOT NULL

        HAVING distance <= :radius

        ORDER BY distance
    """)

    result = db.session.execute(sql, {
        "lat": lat,
        "lng": lng,
        "radius": radius
    })

    services = []

    for row in result:

        services.append({

            "id": row.client_id,

            "name": row.client_name,

            "address": row.address,

            "city": row.address,

            "lat": float(row.latitude),

            "lng": float(row.longitude),

            "distance": round(row.distance, 2),

            "type": "SERVICE"

        })

    return jsonify(services)

from math import radians, sin, cos, sqrt, atan2

AVG_SPEED_KMPH = 30.0


def haversine(a, b):

    R = 6371.0

    lat1 = radians(a["lat"])
    lon1 = radians(a["lng"])

    lat2 = radians(b["lat"])
    lon2 = radians(b["lng"])

    dlat = lat2 - lat1
    dlon = lon2 - lon1

    x = sin(dlat/2)**2 + cos(lat1) * cos(lat2) * sin(dlon/2)**2

    c = 2 * atan2(sqrt(x), sqrt(1-x))

    return R * c


def route_distance(route):

    total = 0

    for i in range(len(route)-1):

        total += haversine(route[i], route[i+1])

    return total


def nearest_neighbour(points):

    if len(points) <= 2:
        return points

    route = [points[0]]

    remaining = points[1:]

    while remaining:

        current = route[-1]

        nxt = min(

            remaining,

            key=lambda p: haversine(current, p)

        )

        route.append(nxt)

        remaining.remove(nxt)

    return route


def two_opt(route):

    improved = True

    best = route[:]

    while improved:

        improved = False

        best_distance = route_distance(best)

        for i in range(1, len(best)-2):

            for j in range(i+1, len(best)-1):

                new_route = (

                    best[:i]

                    + best[i:j+1][::-1]

                    + best[j+1:]

                )

                d = route_distance(new_route)

                if d < best_distance:

                    best = new_route

                    best_distance = d

                    improved = True

    return best


def optimize_segment(segment):

    if len(segment) <= 2:

        return segment

    nn = nearest_neighbour(segment)

    return two_opt(nn)


def optimize_with_locks(stops):

    if len(stops) <= 2:

        return stops

    result = [stops[0]]

    i = 1

    while i < len(stops):

        if stops[i]["locked"]:

            result.append(stops[i])

            i += 1
            continue

        segment = []

        while (

            i < len(stops)

            and not stops[i]["locked"]

        ):

            segment.append(stops[i])

            i += 1

        prev = result[-1]

        temp = [prev] + segment

        temp = optimize_segment(temp)

        result.extend(temp[1:])

    return result

@app.route("/optimize-route", methods=["POST"])
def optimize_route():

    data = request.get_json()

    stops = data.get("stops", [])

    if len(stops) < 2:

        return jsonify({

            "success": False,

            "message": "At least two stops are required."

        }),400

    coordinates=";".join(

        f"{s['lng']},{s['lat']}"

        for s in stops

    )

    url=(

        "https://router.project-osrm.org/trip/v1/driving/"

        f"{coordinates}"

        "?source=first"

        "&roundtrip=false"

        "&overview=full"

        "&steps=false"

    )

    response=requests.get(url)

    if response.status_code!=200:

        return jsonify({

            "success":False,

            "message":"Unable to contact routing server."

        }),500

    osrm=response.json()

    if osrm.get("code")!="Ok":

        return jsonify({

            "success":False,

            "message":"Route optimization failed."

        }),500

    trip=osrm["trips"][0]

    optimized=[]

    # Build optimized list using waypoint_index mapping

    ordered=sorted(

        osrm["waypoints"],

        key=lambda w:w["trips_index"]

    )

    for wp in ordered:

        optimized.append(

            stops[wp["waypoint_index"]]

        )

    print("\n========== OPTIMIZED ROUTE ==========")

    for i,s in enumerate(optimized,1):

        print(i,s["name"])

    print("Distance:",trip["distance"])

    print("Duration:",trip["duration"])

    print("====================================")

    return jsonify({

        "success":True,

        "distance":trip["distance"],

        "duration":trip["duration"],

        "stops":optimized

    })


@app.route("/admin/service-reminders")
def admin_service_reminders():
    if "user_id" not in session:
        return redirect(url_for("login"))

    if session.get("role") not in ("ADMIN", "COMMERCIALS"):
        return redirect(url_for("dashboard"))

    counts = {
        status: WhatsAppServiceReminder.query.filter_by(
            status=status
        ).count()
        for status in (
            "PENDING",
            "SENDING",
            "SENT",
            "FAILED",
            "REVIEW_REQUIRED"
        )
    }

    reminders = (
        db.session.query(
            WhatsAppServiceReminder,
            Client.client_name
        )
        .outerjoin(
            Client,
            WhatsAppServiceReminder.client_id == Client.client_id
        )
        .order_by(
            WhatsAppServiceReminder.created_at.desc()
        )
        .limit(500)
        .all()
    )

    return render_template(
        "admin_service_reminders.html",
        counts=counts,
        reminders=reminders
    )


def process_service_due_reminders(clients=None):
    """
    Send one approved WhatsApp template reminder per service cycle.
    Safe to call repeatedly; successful reminders are never resent.
    """

    today = date.today()

    access_token = os.getenv("WHATSAPP_ACCESS_TOKEN")
    phone_number_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID")
    api_version = os.getenv("WHATSAPP_GRAPH_API_VERSION")
    template_name = os.getenv("WHATSAPP_SERVICE_TEMPLATE_NAME")
    template_language = os.getenv(
        "WHATSAPP_SERVICE_TEMPLATE_LANGUAGE",
        "en"
    )

    if not all([
        access_token,
        phone_number_id,
        api_version,
        template_name
    ]):
        app.logger.warning(
            "Service reminders skipped: WhatsApp credentials or "
            "approved service template are not configured."
        )
        return {
            "sent": 0,
            "skipped": 0,
            "failed": 0,
            "reason": "WhatsApp template/configuration missing"
        }

    summary = {
        "sent": 0,
        "skipped": 0,
        "failed": 0
    }

    if clients is None:
        clients = Client.query.all()

    for client in clients:

        interval = client.service_interval_days

        if not interval or interval <= 0:
            summary["skipped"] += 1
            continue

        update_client_status(client)

        if client.service_due != "YES":
            summary["skipped"] += 1
            continue

        base_date = (
            client.last_service_date
            or client.activation_date
        )

        if not base_date:
            summary["skipped"] += 1
            continue

        due_date = base_date + timedelta(days=interval)

        if due_date > today:
            summary["skipped"] += 1
            continue

        phone_matches = extract_phone_numbers(
            client.mobile_no
        )

        # Never guess which number belongs to the customer.
        if len(phone_matches) != 1:
            summary["skipped"] += 1
            continue

        recipient = phone_matches[0]["phone_e164"]
        recipient_digits = "".join(
            ch for ch in recipient if ch.isdigit()
        )

        reminder = WhatsAppServiceReminder.query.filter_by(
            client_id=client.client_id,
            service_due_date=due_date
        ).first()

        if reminder and reminder.status == "SENT":
            summary["skipped"] += 1
            continue

        if reminder and reminder.status == "SENDING":
            if (
                reminder.attempt_started_at
                and datetime.utcnow() - reminder.attempt_started_at
                > timedelta(minutes=30)
            ):
                reminder.status = "REVIEW_REQUIRED"
                reminder.error = (
                    "Previous send attempt is stale. "
                    "Verify delivery with Meta before retrying."
                )
                db.session.commit()

            summary["skipped"] += 1
            continue

        if reminder and reminder.status == "REVIEW_REQUIRED":
            summary["skipped"] += 1
            continue
        if not whatsapp_outbound_enabled():
            summary["skipped"] += 1
            continue
        if not reminder:
            reminder = WhatsAppServiceReminder(
                client_id=client.client_id,
                service_due_date=due_date,
                recipient_phone=recipient,
                status="PENDING"
            )
            db.session.add(reminder)
            db.session.commit()

        reminder.recipient_phone = recipient
        reminder.status = "SENDING"
        reminder.attempt_started_at = datetime.utcnow()
        reminder.error = None
        db.session.commit()

        try:
            response = requests.post(
                (
                    f"https://graph.facebook.com/"
                    f"{api_version}/{phone_number_id}/messages"
                ),
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json"
                },
                json={
                    "messaging_product": "whatsapp",
                    "to": recipient_digits,
                    "type": "template",
                    "template": {
                        "name": template_name,
                        "language": {
                            "code": template_language
                        }
                    }
                },
                timeout=20
            )

            response_data = response.json()

            if not response.ok:
                raise RuntimeError(
                    str(response_data)[:2000]
                )

            messages = response_data.get("messages", [])
            wa_message_id = (
                messages[0].get("id")
                if messages else None
            )

            if not wa_message_id:
                raise RuntimeError(
                    "Meta did not return a WhatsApp message ID."
                )

            reminder.status = "SENT"
            reminder.wa_message_id = wa_message_id
            reminder.sent_at = datetime.utcnow()
            reminder.error = None

            db.session.commit()
            summary["sent"] += 1

        except Exception as exc:
            db.session.rollback()

            reminder = WhatsAppServiceReminder.query.filter_by(
                client_id=client.client_id,
                service_due_date=due_date
            ).first()

            if reminder:
                reminder.status = "FAILED"
                reminder.error = str(exc)[:2000]
                db.session.commit()

            app.logger.exception(
                "Service reminder failed for client_id=%s",
                client.client_id
            )
            summary["failed"] += 1

    return summary


def get_service_due_reminder_dry_run(clients=None):
    """Preview eligible service reminders without DB writes or WhatsApp sends."""
    today = date.today()

    if clients is None:
        clients = Client.query.all()

    report = {
        "eligible": 0,
        "skipped": 0,
        "already_sent": 0,
        "customers": []
    }

    for client in clients:
        interval = client.service_interval_days
        base_date = client.last_service_date or client.activation_date

        if not interval or interval <= 0 or not base_date:
            report["skipped"] += 1
            continue

        due_date = base_date + timedelta(days=interval)

        if due_date > today:
            report["skipped"] += 1
            continue

        phone_matches = extract_phone_numbers(client.mobile_no)

        if len(phone_matches) != 1:
            report["skipped"] += 1
            continue

        reminder = WhatsAppServiceReminder.query.filter_by(
            client_id=client.client_id,
            service_due_date=due_date
        ).first()

        if reminder and reminder.status == "SENT":
            report["already_sent"] += 1
            continue

        if reminder and reminder.status in (
            "SENDING",
            "REVIEW_REQUIRED"
        ):
            report["skipped"] += 1
            continue

        report["eligible"] += 1
        report["customers"].append({
            "client_id": client.client_id,
            "client_name": client.client_name,
            "due_date": due_date.isoformat(),
            "phone_valid": True
        })

    return report


if __name__ == "__main__":

    debug_mode = os.getenv("RENDER") is None

    app.run(
        host="0.0.0.0",
        port=5000,
        debug=debug_mode
    )
