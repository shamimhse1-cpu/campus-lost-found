import base64
import io
import os
import re
import smtplib
import urllib.parse
from datetime import datetime
from email.message import EmailMessage

from flask import (
    Flask,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_sqlalchemy import SQLAlchemy
from PIL import Image, ImageOps
from sqlalchemy import or_
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = os.path.abspath(os.path.dirname(__file__))

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get(
    "SECRET_KEY", "campus-lost-and-found-secret-key-change-in-prod"
)

database_url = os.environ.get("DATABASE_URL", "").strip()
if database_url:
    if database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql+psycopg://", 1)
    elif database_url.startswith("postgresql://"):
        database_url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)
    app.config["SQLALCHEMY_DATABASE_URI"] = database_url
else:
    app.config["SQLALCHEMY_DATABASE_URI"] = (
        f"sqlite:///{os.path.join(BASE_DIR, 'campus_lost_found.db')}"
    )

app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True}
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # 5 MB upload limit

ADMIN_PASSWORD_HASH = os.environ.get("ADMIN_PASSWORD_HASH")
ADMIN_PASSWORD_PLAIN = os.environ.get("ADMIN_PASSWORD", "admin123")
ADMIN_ACCESS_KEY = os.environ.get("ADMIN_ACCESS_KEY", "campus-admin-2026")

MAIL_SERVER = os.environ.get("MAIL_SERVER", "smtp.gmail.com")
MAIL_PORT = int(os.environ.get("MAIL_PORT", "587"))
MAIL_USE_TLS = os.environ.get("MAIL_USE_TLS", "true").lower() in {
    "1",
    "true",
    "yes",
    "on",
}
MAIL_USERNAME = os.environ.get("MAIL_USERNAME", "").strip()
MAIL_APP_PASSWORD = os.environ.get("MAIL_APP_PASSWORD", "").strip()
MAIL_SENDER = os.environ.get("MAIL_SENDER", MAIL_USERNAME).strip()

db = SQLAlchemy(app)

CATEGORIES = [
    "Electronics",
    "ID & Cards",
    "Books & Notes",
    "Keys & Wallets",
    "Clothing & Bags",
    "Accessories",
    "Other",
]

CAMPUS_LOCATIONS = [
    "Central Library",
    "Main Cafeteria",
    "Student Center",
    "Science Building",
    "Engineering Block",
    "Sports Complex",
    "Auditorium",
    "Parking Area",
    "Other Campus Spot",
]

ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}


def verify_admin_password(password: str) -> bool:
    if not password:
        return False
    if ADMIN_PASSWORD_HASH:
        return check_password_hash(ADMIN_PASSWORD_HASH, password)
    return password == ADMIN_PASSWORD_PLAIN


class Item(db.Model):
    __tablename__ = "items"

    id = db.Column(db.Integer, primary_key=True)
    item_type = db.Column(db.String(10), nullable=False, index=True)  # "lost" or "found"
    title = db.Column(db.String(120), nullable=False, index=True)
    category = db.Column(db.String(60), nullable=False, index=True)
    location = db.Column(db.String(120), nullable=False, index=True)
    description = db.Column(db.Text, nullable=False)
    reporter_name = db.Column(db.String(100), nullable=False)
    contact_info = db.Column(db.String(120), nullable=False)
    image_data = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(20), default="open", nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)

    @property
    def image_url(self):
        return self.image_data or ""

    def to_dict(self):
        return {
            "id": self.id,
            "item_type": self.item_type,
            "title": self.title,
            "category": self.category,
            "location": self.location,
            "description": self.description,
            "reporter_name": self.reporter_name,
            "contact_info": self.contact_info,
            "image_url": self.image_url,
            "status": self.status,
            "created_at": self.created_at.strftime("%b %d, %Y %I:%M %p"),
        }


def init_db():
    db.create_all()


with app.app_context():
    init_db()


def allowed_file(filename: str) -> bool:
    if not filename or "." not in filename:
        return False
    ext = filename.rsplit(".", 1)[1].lower()
    return ext in ALLOWED_EXTENSIONS


def process_uploaded_image(file_storage) -> str | None:
    if not file_storage or not file_storage.filename:
        return None
    if not allowed_file(file_storage.filename):
        raise ValueError("Unsupported image format. Please upload PNG, JPG, JPEG, WEBP, or GIF.")

    try:
        file_storage.stream.seek(0)
        with Image.open(file_storage.stream) as img:
            img = ImageOps.exif_transpose(img)
            img.thumbnail((900, 900), Image.Resampling.LANCZOS)

            if img.mode in ("RGBA", "LA", "P"):
                has_alpha = img.mode == "RGBA" or (
                    img.mode == "P" and "transparency" in img.info
                )
                if has_alpha:
                    rgba = img.convert("RGBA")
                    buf = io.BytesIO()
                    rgba.save(buf, format="PNG", optimize=True)
                    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
                    return f"data:image/png;base64,{encoded}"
                img = img.convert("RGB")
            elif img.mode != "RGB":
                img = img.convert("RGB")

            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=82, optimize=True)
            encoded = base64.b64encode(buf.getvalue()).decode("ascii")
            return f"data:image/jpeg;base64,{encoded}"
    except Exception as exc:
        raise ValueError("Could not process the uploaded image file.") from exc


def is_email_address(value: str) -> bool:
    if not value:
        return False
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", value.strip()))


def send_match_email(recipient_email: str, new_item: Item, matched_item: Item) -> tuple[bool, str]:
    if not is_email_address(recipient_email):
        return False, "Invalid recipient email"
    if not MAIL_USERNAME or not MAIL_APP_PASSWORD:
        return False, "Email credentials not configured on server"

    sender_addr = MAIL_SENDER if is_email_address(MAIL_SENDER) else MAIL_USERNAME
    opposite_label = "FOUND" if matched_item.item_type == "lost" else "LOST"
    new_label = new_item.item_type.upper()

    subject = f"Campus Lost & Found: Possible {new_label} Match for '{matched_item.title}'"

    body = (
        f"Hello {matched_item.reporter_name},\n\n"
        f"A new {new_label} item was recently posted on Campus Lost & Found that may match "
        f"your {matched_item.item_type.upper()} report.\n\n"
        f"Your Original ({matched_item.item_type.upper()}) Item:\n"
        f"  - Title: {matched_item.title}\n"
        f"  - Category: {matched_item.category}\n"
        f"  - Location: {matched_item.location}\n\n"
        f"New Matching ({opposite_label}) Item:\n"
        f"  - Title: {new_item.title}\n"
        f"  - Category: {new_item.category}\n"
        f"  - Location: {new_item.location}\n"
        f"  - Description: {new_item.description}\n"
        f"  - Posted By: {new_item.reporter_name}\n"
        f"  - Contact Info: {new_item.contact_info}\n\n"
        f"Please check the Campus Lost & Found board to coordinate safely.\n"
    )

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender_addr
    msg["To"] = recipient_email.strip()
    msg.set_content(body)

    try:
        if MAIL_PORT == 465:
            with smtplib.SMTP_SSL(MAIL_SERVER, MAIL_PORT, timeout=15) as server:
                server.login(MAIL_USERNAME, MAIL_APP_PASSWORD)
                server.send_message(msg)
        else:
            with smtplib.SMTP(MAIL_SERVER, MAIL_PORT, timeout=15) as server:
                server.ehlo()
                if MAIL_USE_TLS:
                    server.starttls()
                    server.ehlo()
                server.login(MAIL_USERNAME, MAIL_APP_PASSWORD)
                server.send_message(msg)
        return True, "Sent"
    except Exception as exc:
        return False, str(exc)


def normalize_words(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    stop_words = {
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "item",
        "lost",
        "found",
        "near",
        "in",
        "on",
        "at",
        "a",
        "an",
        "of",
        "to",
        "my",
    }
    return {w for w in words if len(w) >= 2 and w not in stop_words}


def items_match(item_a: Item, item_b: Item) -> bool:
    if item_a.item_type == item_b.item_type:
        return False

    title_a = (item_a.title or "").strip().lower()
    title_b = (item_b.title or "").strip().lower()
    words_a = normalize_words(title_a)
    words_b = normalize_words(title_b)

    title_overlap = bool(words_a & words_b) or (
        bool(title_a) and bool(title_b) and (title_a in title_b or title_b in title_a)
    )
    same_category = (item_a.category or "").strip().lower() == (
        item_b.category or ""
    ).strip().lower()
    same_location = (item_a.location or "").strip().lower() == (
        item_b.location or ""
    ).strip().lower()

    return title_overlap or (same_category and same_location)


def find_matches_for_item(target_item: Item) -> list[Item]:
    opposite_type = "found" if target_item.item_type == "lost" else "lost"
    candidates = (
        Item.query.filter(
            Item.id != target_item.id,
            Item.item_type == opposite_type,
            Item.status == "open",
        )
        .order_by(Item.created_at.desc())
        .all()
    )
    return [c for c in candidates if items_match(target_item, c)]


def get_recent_match_notifications(limit: int = 8) -> list[dict]:
    open_items = (
        Item.query.filter(Item.status == "open")
        .order_by(Item.created_at.desc())
        .limit(80)
        .all()
    )
    notifications = []
    seen_pairs = set()

    for item in open_items:
        matches = find_matches_for_item(item)
        for m in matches:
            pair_key = tuple(sorted([item.id, m.id]))
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)

            lost_item = item if item.item_type == "lost" else m
            found_item = m if item.item_type == "lost" else item
            notifications.append(
                {
                    "lost_id": lost_item.id,
                    "found_id": found_item.id,
                    "lost_title": lost_item.title,
                    "found_title": found_item.title,
                    "location": found_item.location or lost_item.location,
                    "category": found_item.category or lost_item.category,
                    "summary": f"Lost '{lost_item.title}' may match Found '{found_item.title}'",
                }
            )
            if len(notifications) >= limit:
                return notifications

    return notifications


def is_admin() -> bool:
    return bool(session.get("is_admin"))


@app.context_processor
def inject_globals():
    match_notifications = get_recent_match_notifications()
    return {
        "categories": CATEGORIES,
        "locations": CAMPUS_LOCATIONS,
        "is_admin": is_admin(),
        "match_notifications": match_notifications,
        "match_notification_count": len(match_notifications),
    }


@app.route("/")
def index():
    item_type = request.args.get("type", "all").strip().lower()
    category = request.args.get("category", "all").strip()
    location = request.args.get("location", "all").strip()
    status = request.args.get("status", "all").strip().lower()
    search = request.args.get("q", "").strip()

    query = Item.query

    if item_type in {"lost", "found"}:
        query = query.filter(Item.item_type == item_type)

    if category and category.lower() != "all":
        query = query.filter(Item.category == category)

    if location and location.lower() != "all":
        query = query.filter(Item.location == location)

    if status in {"open", "resolved"}:
        query = query.filter(Item.status == status)

    if search:
        pattern = f"%{search}%"
        query = query.filter(
            or_(
                Item.title.ilike(pattern),
                Item.description.ilike(pattern),
                Item.location.ilike(pattern),
                Item.category.ilike(pattern),
                Item.reporter_name.ilike(pattern),
            )
        )

    items = query.order_by(Item.created_at.desc()).all()

    total_count = Item.query.count()
    lost_count = Item.query.filter_by(item_type="lost", status="open").count()
    found_count = Item.query.filter_by(item_type="found", status="open").count()
    resolved_count = Item.query.filter_by(status="resolved").count()

    return render_template(
        "index.html",
        items=items,
        active_type=item_type if item_type in {"lost", "found"} else "all",
        active_category=category if category else "all",
        active_location=location if location else "all",
        active_status=status if status in {"open", "resolved"} else "all",
        search_query=search,
        total_count=total_count,
        lost_count=lost_count,
        found_count=found_count,
        resolved_count=resolved_count,
    )


@app.route("/post", methods=["GET", "POST"])
def post_item():
    default_type = request.args.get("type", "lost").strip().lower()
    if default_type not in {"lost", "found"}:
        default_type = "lost"

    if request.method == "POST":
        item_type = request.form.get("item_type", "lost").strip().lower()
        title = request.form.get("title", "").strip()
        category = request.form.get("category", "").strip()
        location = request.form.get("location", "").strip()
        description = request.form.get("description", "").strip()
        reporter_name = request.form.get("reporter_name", "").strip()
        contact_info = request.form.get("contact_info", "").strip()
        image_file = request.files.get("image")

        errors = []
        if item_type not in {"lost", "found"}:
            errors.append("Please choose whether the item was Lost or Found.")
        if not title:
            errors.append("Item title is required.")
        if not category:
            errors.append("Please select a category.")
        if not location:
            errors.append("Please select or enter a campus location.")
        if not description:
            errors.append("Please provide a short description.")
        if not reporter_name:
            errors.append("Your name is required.")
        if not contact_info:
            errors.append("Contact information (phone or email) is required.")

        image_data = None
    if image_file and image_file.filename:
        try:
            image_data = process_uploaded_image(image_file)
        except ValueError as exc:
            errors.append(str(exc))