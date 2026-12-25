"""
Database models for the Office Document Numbering System.
"""

from flask_sqlalchemy import SQLAlchemy
from datetime import datetime

db = SQLAlchemy()


class User(db.Model):
    """
    Represents an authorized user of the system.
    Stores their TOTP secret for Authenticator App login.
    """
    __tablename__ = "users"

    email       = db.Column(db.String(100), primary_key=True)
    name        = db.Column(db.String(100), nullable=False)
    totp_secret = db.Column(db.String(32), nullable=True)
    is_setup    = db.Column(db.Boolean, default=False)
    role        = db.Column(db.String(20), default='user')
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)
    # Encrypted AI provider API keys (stored via cryptography.fernet)
    gemini_api_key   = db.Column(db.Text, nullable=True)
    groq_api_key     = db.Column(db.Text, nullable=True)
    deepseek_api_key = db.Column(db.Text, nullable=True)
    allowed_offices  = db.Column(db.String(255), default='ALL', nullable=True) # e.g. 'ALL', 'ESSIC', 'HUEED', 'AIE', or 'ESSIC,AIE'

    def get_allowed_offices_list(self):
        """Returns list of office codes this user is permitted to access."""
        from offices import OFFICE_CONFIGS
        import os
        admin_emails = {e.strip().lower() for e in os.environ.get("ADMIN_EMAILS", "mkhassan@horus.edu.eg,aelshafee@horus.edu.eg").split(",") if e.strip()}
        if self.email and self.email.lower() in admin_emails:
            return list(OFFICE_CONFIGS.keys())
        raw = (self.allowed_offices or 'ALL').strip().upper()
        if raw == 'ALL' or not raw:
            return list(OFFICE_CONFIGS.keys())
        offices = [o.strip() for o in raw.split(',') if o.strip()]
        # Map any legacy HUEED to CSED
        offices = ['CSED' if o == 'HUEED' else o for o in offices]
        seen = set()
        valid = []
        for o in offices:
            if o in OFFICE_CONFIGS and o not in seen:
                seen.add(o)
                valid.append(o)
        return valid if valid else ['ESSIC']

    def can_access_office(self, office_code):
        """Check if user can access a specific office code."""
        if not office_code:
            return False
        import os
        admin_emails = {e.strip().lower() for e in os.environ.get("ADMIN_EMAILS", "mkhassan@horus.edu.eg,aelshafee@horus.edu.eg").split(",") if e.strip()}
        if self.email and self.email.lower() in admin_emails:
            return True
        req = office_code.upper()
        if req == 'HUEED':
            req = 'CSED'
        return req in self.get_allowed_offices_list()

    def is_super_admin(self):
        """Returns True if user is a super admin with system-wide access across all departments."""
        import os
        admin_emails = {e.strip().lower() for e in os.environ.get("ADMIN_EMAILS", "mkhassan@horus.edu.eg,aelshafee@horus.edu.eg").split(",") if e.strip()}
        if self.email and self.email.lower() in admin_emails:
            return True
        if self.role != 'admin':
            return False
        raw = (self.allowed_offices or 'ALL').strip().upper()
        return raw == 'ALL'

    def is_office_admin(self, office_code=None):
        """Returns True if user has admin privileges for the given office."""
        if self.role != 'admin':
            return False
        if not office_code or office_code.upper() == 'ALL':
            return True
        return self.can_access_office(office_code)

    def __repr__(self):
        return f"<User {self.email}>"


class Document(db.Model):
    """
    Represents a processed office document record.
    Stores the generated code number and file references.
    """
    __tablename__ = "documents"

    id               = db.Column(db.Integer, primary_key=True)
    serial_number    = db.Column(db.Integer, nullable=False)          # e.g. 31
    full_code        = db.Column(db.String(100), nullable=False)      # e.g. 0031 ESSIC 05-2026
    office_code      = db.Column(db.String(20), nullable=False, default='ESSIC', index=True) # e.g. ESSIC, HUEED, AIE
    month            = db.Column(db.Integer, nullable=False)
    year             = db.Column(db.Integer, nullable=False)
    filename         = db.Column(db.String(255), nullable=False)      # original uploaded filename
    file_title       = db.Column(db.String(255), nullable=True)       # user provided title
    generated_filename = db.Column(db.String(255), nullable=True)     # filename of modified doc
    generated_pdf_filename = db.Column(db.String(255), nullable=True) # filename of generated PDF
    username         = db.Column(db.String(100), nullable=True)       # person who generated
    email            = db.Column(db.String(100), nullable=True)       # person who generated
    status           = db.Column(db.String(50), default='pending')    # pending, approved
    doc_type         = db.Column(db.String(20), nullable=True)        # "letter" or "request"
    sender           = db.Column(db.Text, nullable=True)
    sender_position  = db.Column(db.Text, nullable=True)
    recipient        = db.Column(db.Text, nullable=True)
    subject          = db.Column(db.Text, nullable=True)
    holder_name      = db.Column(db.Text, nullable=True)
    position         = db.Column(db.Text, nullable=True)
    is_internal      = db.Column(db.Boolean, default=False)
    manager_is_sender = db.Column(db.Boolean, default=False)
    raw_draft        = db.Column(db.Text, nullable=True)
    generated_body   = db.Column(db.Text, nullable=True)
    render_options   = db.Column(db.Text, nullable=True)              # JSON: layout choices needed to rebuild the letter
    ai_model         = db.Column(db.String(100), nullable=True)
    sharepoint_url   = db.Column(db.Text, nullable=True)              # direct link to file on OneDrive/SharePoint
    created_at       = db.Column(db.DateTime, default=datetime.utcnow)

    # Tracking & Response fields (Internal correspondence tracking)
    is_sent               = db.Column(db.Boolean, default=False)
    sent_date             = db.Column(db.DateTime, nullable=True)
    sent_method           = db.Column(db.String(50), nullable=True)          # e.g. internal_hand, internal_messenger, internal_email, internal_portal
    sent_by               = db.Column(db.String(100), nullable=True)         # person who dispatched/delivered
    received_by           = db.Column(db.String(100), nullable=True)         # person who received the sent document internally
    sent_notes            = db.Column(db.Text, nullable=True)                # notes/delivery details
    requires_response     = db.Column(db.Boolean, default=False)
    response_deadline     = db.Column(db.Date, nullable=True)
    response_status       = db.Column(db.String(50), default='not_sent')     # not_sent, awaiting_response, no_response_needed, received
    response_date         = db.Column(db.DateTime, nullable=True)
    response_ref          = db.Column(db.String(100), nullable=True)         # incoming letter/reply reference number
    response_summary      = db.Column(db.Text, nullable=True)                # summary of reply
    response_file         = db.Column(db.String(255), nullable=True)         # uploaded response file (PDF, docx, img)
    response_received_by  = db.Column(db.String(100), nullable=True)         # who logged the incoming response
    followup_notes        = db.Column(db.Text, nullable=True)

    @property
    def is_overdue(self):
        if self.requires_response and self.response_status == 'awaiting_response' and self.response_deadline:
            from datetime import date
            return self.response_deadline < date.today()
        return False

    @property
    def days_until_deadline(self):
        if self.response_deadline:
            from datetime import date
            delta = self.response_deadline - date.today()
            return delta.days
        return None

    def __repr__(self):
        return f"<Document id={self.id} code={self.full_code}>"


class Contact(db.Model):
    """
    Represents a contact (sender or recipient) to be used for auto-completing fields.
    """
    __tablename__ = "contacts"

    id          = db.Column(db.Integer, primary_key=True)
    name        = db.Column(db.String(255), nullable=False)
    type        = db.Column(db.String(50), nullable=True) # e.g. 'sender', 'recipient'
    office_code = db.Column(db.String(20), nullable=True, default='ESSIC')
    holder_name = db.Column(db.String(255), nullable=True)
    position    = db.Column(db.String(255), nullable=True)
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"<Contact id={self.id} name={self.name}>"


class KeepAlive(db.Model):
    """
    Heartbeat table to register regular write activity and prevent database pausing.
    """
    __tablename__ = "keep_alive"

    id         = db.Column(db.Integer, primary_key=True)
    pinged_at  = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    note       = db.Column(db.String(100), default="automated heartbeat ping")

    def __repr__(self):
        return f"<KeepAlive pinged_at={self.pinged_at}>"


class SignIn(db.Model):
    """One browser where somebody is signed in (see sign_in.py). Only a hash of its key is kept."""
    __tablename__ = "sign_ins"

    key        = db.Column(db.String(64), primary_key=True)
    email      = db.Column(db.String(100), nullable=False, index=True)
    device     = db.Column(db.String(60), default="")
    trusted    = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False)
    last_used  = db.Column(db.DateTime, nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)


class Setting(db.Model):
    """Small key/value settings, e.g. who receives the late-reply reminder of an office."""
    __tablename__ = "app_settings"

    key   = db.Column(db.String(100), primary_key=True)
    value = db.Column(db.Text, nullable=True)

    @staticmethod
    def read(key, default=""):
        row = db.session.get(Setting, key)
        return row.value if row and row.value is not None else default

    @staticmethod
    def write(key, value):
        row = db.session.get(Setting, key)
        if not row:
            row = Setting(key=key)
            db.session.add(row)
        row.value = value


class TrashItem(db.Model):
    """A deleted document, kept with its files (and its number) until it is restored or purged."""
    __tablename__ = "trash_items"

    id            = db.Column(db.Integer, primary_key=True)
    doc_id        = db.Column(db.Integer, nullable=False)
    office_code   = db.Column(db.String(20), nullable=False, index=True)
    serial_number = db.Column(db.Integer, nullable=False)
    month         = db.Column(db.Integer, nullable=False)
    year          = db.Column(db.Integer, nullable=False)
    full_code     = db.Column(db.String(100), nullable=False)
    title         = db.Column(db.Text, nullable=True)
    data          = db.Column(db.Text, nullable=False)       # JSON copy of the documents row
    deleted_at    = db.Column(db.DateTime, default=datetime.utcnow)
    deleted_by    = db.Column(db.String(100), nullable=True)


class Activity(db.Model):
    """Who did what, and when."""
    __tablename__ = "activity_log"

    id          = db.Column(db.Integer, primary_key=True)
    at          = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    user_name   = db.Column(db.String(100), nullable=True)
    user_email  = db.Column(db.String(100), nullable=True)
    office_code = db.Column(db.String(20), nullable=True, index=True)
    kind        = db.Column(db.String(20), nullable=False, default='document')   # document, incoming, council
    item_id     = db.Column(db.Integer, nullable=True, index=True)
    item_code   = db.Column(db.String(100), nullable=True)
    action      = db.Column(db.String(30), nullable=False)
    detail      = db.Column(db.Text, nullable=True)


class LetterTemplate(db.Model):
    """Ready text for a letter the office writes often."""
    __tablename__ = "letter_templates"

    id          = db.Column(db.Integer, primary_key=True)
    office_code = db.Column(db.String(20), nullable=False, index=True)
    name        = db.Column(db.String(200), nullable=False)
    fields      = db.Column(db.Text, nullable=False)         # JSON: recipient, subject, body, ...
    created_by  = db.Column(db.String(100), nullable=True)
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)


class IncomingLetter(db.Model):
    """A letter the office received (الوارد)."""
    __tablename__ = "incoming_letters"

    id            = db.Column(db.Integer, primary_key=True)
    office_code   = db.Column(db.String(20), nullable=False, index=True)
    serial_number = db.Column(db.Integer, nullable=False)
    month         = db.Column(db.Integer, nullable=False)
    year          = db.Column(db.Integer, nullable=False)
    full_code     = db.Column(db.String(100), nullable=False)
    received_date = db.Column(db.Date, nullable=False)
    sender        = db.Column(db.Text, nullable=False)       # who sent it
    sender_ref    = db.Column(db.String(150), nullable=True) # the number printed on their letter
    letter_date   = db.Column(db.Date, nullable=True)
    subject       = db.Column(db.Text, nullable=False)
    assigned_to   = db.Column(db.String(200), nullable=True)
    due_date      = db.Column(db.Date, nullable=True)
    status        = db.Column(db.String(20), nullable=False, default='new')      # new, working, done
    notes         = db.Column(db.Text, nullable=True)
    file_name     = db.Column(db.String(255), nullable=True)
    file_label    = db.Column(db.String(255), nullable=True)
    reply_doc_id  = db.Column(db.Integer, nullable=True)
    created_by    = db.Column(db.String(100), nullable=True)
    created_at    = db.Column(db.DateTime, default=datetime.utcnow)
    deleted_at    = db.Column(db.DateTime, nullable=True)

    @property
    def is_overdue(self):
        from datetime import date
        return bool(self.due_date and self.status != 'done' and self.due_date < date.today())


class VerifyToken(db.Model):
    """The secret part of the address behind the QR code of a letter."""
    __tablename__ = "verify_tokens"

    token  = db.Column(db.String(40), primary_key=True)
    doc_id = db.Column(db.Integer, nullable=False, index=True)


# ─── Council meetings ─────────────────────────────────────────────────────────

class CouncilMeeting(db.Model):
    __tablename__ = "council_meetings"

    id            = db.Column(db.Integer, primary_key=True)
    office_code   = db.Column(db.String(20), nullable=False, index=True)
    number        = db.Column(db.Integer, nullable=False, default=1)       # رقم المجلس
    council_name  = db.Column(db.Text, nullable=False)
    academic_year = db.Column(db.String(20), nullable=True)
    meeting_date  = db.Column(db.Date, nullable=False)
    meeting_time  = db.Column(db.String(100), nullable=True)               # as written in the minutes
    opening       = db.Column(db.Text, nullable=True)                      # opening paragraph, when edited by hand
    dean          = db.Column(db.Text, nullable=True)
    chair         = db.Column(db.Text, nullable=True)
    options       = db.Column(db.Text, nullable=True)                      # JSON: signers, with_skipped, show_votes
    status        = db.Column(db.String(20), nullable=False, default='draft')    # draft, live, closed
    token         = db.Column(db.String(40), nullable=False, unique=True)        # address for the members
    state         = db.Column(db.Text, nullable=True)                      # JSON: what the room is seeing
    document_id   = db.Column(db.Integer, nullable=True)                   # the issued minutes
    created_by    = db.Column(db.String(100), nullable=True)
    created_at    = db.Column(db.DateTime, default=datetime.utcnow)
    deleted_at    = db.Column(db.DateTime, nullable=True)

    members = db.relationship("CouncilMember", order_by="CouncilMember.position", cascade="all, delete-orphan")
    topics  = db.relationship("CouncilTopic", order_by="CouncilTopic.position", cascade="all, delete-orphan")


class CouncilMember(db.Model):
    __tablename__ = "council_members"

    id         = db.Column(db.Integer, primary_key=True)
    meeting_id = db.Column(db.Integer, db.ForeignKey("council_meetings.id"), nullable=False, index=True)
    position   = db.Column(db.Integer, nullable=False, default=0)
    name       = db.Column(db.String(200), nullable=False)
    role       = db.Column(db.String(100), nullable=True, default='عضواً')
    can_vote   = db.Column(db.Boolean, nullable=False, default=True)
    attendance = db.Column(db.String(20), nullable=False, default='')      # '', present, absent, excused
    device_key = db.Column(db.String(40), nullable=True)                   # the phone or laptop that took this name
    seen_at    = db.Column(db.DateTime, nullable=True)                     # when that device last asked for the session

    invitation = db.relationship("CouncilInvitation", uselist=False, cascade="all, delete-orphan")


class CouncilInvitation(db.Model):
    """A member's e-mail address, personal link and answer to the invitation."""
    __tablename__ = "council_invitations"

    id          = db.Column(db.Integer, primary_key=True)
    member_id   = db.Column(db.Integer, db.ForeignKey("council_members.id"), nullable=False, unique=True)
    email       = db.Column(db.String(200), nullable=False, default='')
    token       = db.Column(db.String(40), nullable=False, unique=True)
    sent_at     = db.Column(db.DateTime, nullable=True)
    sent_for    = db.Column(db.Text, nullable=True)                        # date, time and place as last sent
    reminded_at = db.Column(db.DateTime, nullable=True)
    minutes_at  = db.Column(db.DateTime, nullable=True)
    error       = db.Column(db.Text, nullable=True)
    reply       = db.Column(db.String(10), nullable=False, default='')     # '', yes, no
    note        = db.Column(db.Text, nullable=True)
    replied_at  = db.Column(db.DateTime, nullable=True)


class CouncilTopic(db.Model):
    __tablename__ = "council_topics"

    id         = db.Column(db.Integer, primary_key=True)
    meeting_id = db.Column(db.Integer, db.ForeignKey("council_meetings.id"), nullable=False, index=True)
    position   = db.Column(db.Integer, nullable=False, default=0)
    section    = db.Column(db.Text, nullable=False, default='')
    title      = db.Column(db.Text, nullable=False)
    decision   = db.Column(db.Text, nullable=False, default='')
    skipped    = db.Column(db.Boolean, nullable=False, default=False)
    voting     = db.Column(db.String(10), nullable=False, default='')      # '', open, closed
    outcome    = db.Column(db.String(20), nullable=False, default='')      # '', accepted, rejected, deferred

    files = db.relationship("CouncilFile", order_by="CouncilFile.id", cascade="all, delete-orphan")
    votes = db.relationship("CouncilVote", cascade="all, delete-orphan")


class CouncilFile(db.Model):
    """An attachment of a topic: a document of the system, or a file uploaded for it."""
    __tablename__ = "council_files"

    id        = db.Column(db.Integer, primary_key=True)
    topic_id  = db.Column(db.Integer, db.ForeignKey("council_topics.id"), nullable=False, index=True)
    label     = db.Column(db.String(255), nullable=False)
    doc_id    = db.Column(db.Integer, nullable=True)
    file_name = db.Column(db.String(255), nullable=True)


class CouncilVote(db.Model):
    __tablename__ = "council_votes"
    __table_args__ = (db.UniqueConstraint("topic_id", "member_id"),)

    id        = db.Column(db.Integer, primary_key=True)
    topic_id  = db.Column(db.Integer, db.ForeignKey("council_topics.id"), nullable=False, index=True)
    member_id = db.Column(db.Integer, db.ForeignKey("council_members.id"), nullable=False)
    choice    = db.Column(db.String(10), nullable=False)                   # yes, no, abstain
