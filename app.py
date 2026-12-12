import base64
import os
import re
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
from functools import wraps
from io import BytesIO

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
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # 5 MB upload limit

# Database configuration: Neon PostgreSQL on Vercel, SQLite fallback locally
database_url = os.environ.get("DATABASE_URL", "").strip()
if database_url:
    if database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql+psycopg://", 1)
    elif database_url.startswith("postgresql://"):
        database_url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)
    app.config["SQLALCHEMY_DATABASE_URI"] = database_url
else:
    os.makedirs(os.path.join(BASE_DIR, "instance"), exist_ok=True)
    sqlite_path = os.path.join(BASE_DIR, "instance", "lost_found_v2.db")
    app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{sqlite_path}"

app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
    "pool_pre_ping": True,
    "pool_recycle": 280,
}

db = SQLAlchemy(app)

CATEGORIES = [
    "Mobile",
    "Electronics",
    "ID Card",
    "Watch",
    "Bag",
    "Keys",
    "Books & Stationery",
    "Clothing & Personal Items",
    "Other",
]

CAMPUS_LOCATIONS = [
    "Central Library",
    "Main Academic Building",
    "Science & Engineering Complex",
    "Student Cafeteria",
    "Auditorium & Seminar Hall",
    "Sports Complex & Field",
    "Main Gate & Parking",
    "Other Campus Area",
]

ADMIN_PASSWORD_HASH = generate_password_hash(
    os.environ.get("ADMIN_PASSWORD", "admin123")
)


class Item(db.Model):
    __tablename__ = "items"

    id = db.Column(db.Integer, primary_key=True)
    item_type = db.Column(db.String(10), nullable=False)  # 'lost' or 'found'
    title = db.Column(db.String(140), nullable=False)
    category = db.Column(db.String(80), nullable=False)
    location = db.Column(db.String(120), nullable=False)
    date_occurred = db.Column(db.String(30), nullable=False)
    description = db.Column(db.Text, nullable=False)
    reporter_name = db.Column(db.String(120), nullable=False)
    contact_info = db.Column(db.String(140), nullable=False)
    reporter_email = db.Column(db.String(140), nullable=True)
    image_data = db.Column(db.Text, nullable=True)  # Base64 Data URI
    status = db.Column(db.String(20), nullable=False, default="open")  # 'open' or 'resolved'
    created_at = db.Column(
        db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc)
    )

    @property
    def posted_by(self):
        return self.reporter_name

    def __repr__(self):
        return f"<Item {self.id}: {self.title} ({self.item_type})>"


_db_ready = False


def ensure_db_ready():
    global _db_ready
    if _db_ready:
        return True
    try:
        db.create_all()
        _db_ready = True
        return True
    except Exception as exc:
        app.logger.error("Database initialization failed: %s", exc)
        return False


@app.before_request
def before_request_setup():
    ensure_db_ready()


def is_admin():
    return bool(session.get("is_admin"))


def admin_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not is_admin():
            flash("Please log in as admin to access that page.", "warning")
            return redirect(url_for("admin_login"))
        return view_func(*args, **kwargs)

    return wrapped


def process_uploaded_image(file_storage):
    if not file_storage or not file_storage.filename:
        return None

    allowed_ext = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
    _, ext = os.path.splitext(file_storage.filename.lower())
    if ext not in allowed_ext:
        raise ValueError("Unsupported image format. Please upload PNG, JPG, or WEBP.")

    try:
        img = Image.open(file_storage.stream)
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "P"):
            img = img.convert("RGB")
        img.thumbnail((900, 900))
        buffer = BytesIO()
        img.save(buffer, format="JPEG", quality=82, optimize=True)
        encoded = base64.b64encode(buffer.getvalue()).decode("utf-8")
        return f"data:image/jpeg;base64,{encoded}"
    except Exception as exc:
        raise ValueError("Could not process the uploaded image file.") from exc


def tokenize_text(text):
    if not text:
        return set()
    stop_words = {
        "the",
        "and",
        "for",
        "with",
        "from",
        "near",
        "lost",
        "found",
        "item",
        "my",
        "a",
        "an",
        "in",
        "on",
        "at",
        "of",
        "to",
        "is",
        "was",
    }
    words = re.findall(r"[a-z0-9]{2,}", text.lower())
    return {w for w in words if w not in stop_words}


def find_matches_for_item(item, limit=5):
    opposite_type = "found" if item.item_type == "lost" else "lost"
    candidates = (
        Item.query.filter(
            Item.id != item.id,
            Item.item_type == opposite_type,
            Item.status == "open",
        )
        .order_by(Item.created_at.desc())
        .all()
    )

    source_tokens = tokenize_text(f"{item.title} {item.description}")
    scored = []

    for candidate in candidates:
        score = 0
        if candidate.category.strip().lower() == item.category.strip().lower():
            score += 3
        if candidate.location.strip().lower() == item.location.strip().lower():
            score += 2
        if candidate.title.strip().lower() == item.title.strip().lower():
            score += 2

        cand_tokens = tokenize_text(f"{candidate.title} {candidate.description}")
        overlap = source_tokens.intersection(cand_tokens)
        score += len(overlap) * 2

        if score >= 2:
            scored.append((score, candidate))

    scored.sort(key=lambda pair: (pair[0], pair[1].created_at), reverse=True)
    return [pair[1] for pair in scored[:limit]]


def get_recent_match_notifications(limit=6):
    open_items = (
        Item.query.filter_by(status="open")
        .order_by(Item.created_at.desc())
        .limit(25)
        .all()
    )
    notifications = []
    seen_pairs = set()

    for item in open_items:
        matches = find_matches_for_item(item, limit=2)
        for match in matches:
            pair_key = tuple(sorted((item.id, match.id)))
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)
            lost_item = item if item.item_type == "lost" else match
            found_item = match if item.item_type == "lost" else item
            notifications.append(
                {
                    "lost_item": lost_item,
                    "found_item": found_item,
                    "category": lost_item.category,
                    "location": found_item.location,
                }
            )
            if len(notifications) >= limit:
                return notifications

    return notifications


def send_match_email_notification(new_item, matches):
    smtp_user = (
        os.environ.get("MAIL_USERNAME")
        or os.environ.get("SMTP_EMAIL")
        or ""
    ).strip()
    smtp_pass = (
        os.environ.get("MAIL_APP_PASSWORD")
        or os.environ.get("SMTP_PASSWORD")
        or ""
    ).strip()
    if not smtp_user or not smtp_pass or not matches:
        return

    recipients = set()
    if new_item.reporter_email and "@" in new_item.reporter_email:
        recipients.add(new_item.reporter_email.strip())
    for m in matches:
        if m.reporter_email and "@" in m.reporter_email:
            recipients.add(m.reporter_email.strip())

    if not recipients:
        return

    top_match = matches[0]
    subject = f"Campus Lost & Found Match Alert: {new_item.title}"
    body = (
        f"Hello,\n\n"
        f"A potential match has been posted on Campus Lost & Found!\n\n"
        f"New Post ({new_item.item_type.upper()}): {new_item.title}\n"
        f"Category: {new_item.category} | Location: {new_item.location}\n"
        f"Contact: {new_item.reporter_name} ({new_item.contact_info})\n\n"
        f"Matched With ({top_match.item_type.upper()}): {top_match.title}\n"
        f"Location: {top_match.location}\n"
        f"Contact: {top_match.reporter_name} ({top_match.contact_info})\n\n"
        f"Please visit the Campus Lost & Found portal to coordinate."
    )

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=8) as server:
            server.login(smtp_user, smtp_pass)
            for recipient in recipients:
                msg = EmailMessage()
                msg["Subject"] = subject
                msg["From"] = smtp_user
                msg["To"] = recipient
                msg.set_content(body)
                server.send_message(msg)
    except Exception as exc:
        app.logger.warning("Email notification skipped/failed: %s", exc)


@app.context_processor
def inject_globals():
    match_notifications = []
    if ensure_db_ready():
        try:
            match_notifications = get_recent_match_notifications()
        except Exception as exc:
            app.logger.error("Match notification query failed: %s", exc)
            db.session.rollback()

    return {
        "categories": CATEGORIES,
        "locations": CAMPUS_LOCATIONS,
        "is_admin": is_admin(),
        "match_notifications": match_notifications,
        "match_notification_count": len(match_notifications),
        "active_matches": match_notifications,
        "active_matches_count": len(match_notifications),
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
    if category and category != "all":
        query = query.filter(Item.category.ilike(category))
    if location and location != "all":
        query = query.filter(Item.location.ilike(location))
    if status in {"open", "resolved"}:
        query = query.filter(Item.status == status)
    if search:
        like = f"%{search}%"
        query = query.filter(
            or_(
                Item.title.ilike(like),
                Item.description.ilike(like),
                Item.location.ilike(like),
                Item.category.ilike(like),
                Item.reporter_name.ilike(like),
            )
        )

    items = query.order_by(Item.created_at.desc()).all()

    match_notifications = get_recent_match_notifications()
    active_matches_count = len(match_notifications)

    total_count = Item.query.count()
    lost_count = Item.query.filter_by(item_type="lost", status="open").count()
    found_count = Item.query.filter_by(item_type="found", status="open").count()
    resolved_count = Item.query.filter_by(status="resolved").count()

    stats = {
        "total": total_count,
        "lost": lost_count,
        "found": found_count,
        "resolved": resolved_count,
        "active_matches": active_matches_count,
    }

    return render_template(
        "index.html",
        items=items,
        active_type=item_type if item_type in {"lost", "found"} else "all",
        active_category=category if category else "all",
        active_location=location if location else "all",
        active_status=status if status in {"open", "resolved"} else "all",
        search_query=search,
        stats=stats,
        total_count=total_count,
        lost_count=lost_count,
        found_count=found_count,
        resolved_count=resolved_count,
        active_matches=match_notifications,
        active_matches_count=active_matches_count,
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
        date_occurred = (
            request.form.get("date_occurred", "").strip()
            or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        )
        description = request.form.get("description", "").strip()
        reporter_name = (
            request.form.get("posted_by", "").strip()
            or request.form.get("reporter_name", "").strip()
        )
        contact_info = request.form.get("contact_info", "").strip()
        reporter_email = request.form.get("reporter_email", "").strip()
        if not reporter_email and "@" in contact_info:
            reporter_email = contact_info
        image_file = request.files.get("image")

        errors = []
        if item_type not in {"lost", "found"}:
            errors.append("Please select whether the item is Lost or Found.")
        if not title:
            errors.append("Item title is required.")
        if not category:
            errors.append("Category is required.")
        if not location:
            errors.append("Location is required.")
        if not description:
            errors.append("Description is required.")
        if not reporter_name:
            errors.append("Your name / Student ID is required.")
        if not contact_info:
            errors.append("Contact information (phone or email) is required.")

        image_data = None
        if image_file and image_file.filename:
            try:
                image_data = process_uploaded_image(image_file)
            except ValueError as exc:
                errors.append(str(exc))

        if errors:
            for err in errors:
                flash(err, "danger")
            return render_template(
                "post_item.html",
                form_data=request.form,
                default_type=item_type,
            )

        new_item = Item(
            item_type=item_type,
            title=title,
            category=category,
            location=location,
            date_occurred=date_occurred,
            description=description,
            reporter_name=reporter_name,
            contact_info=contact_info,
            reporter_email=reporter_email or None,
            image_data=image_data,
            status="open",
        )
        db.session.add(new_item)
        db.session.commit()

        matches = find_matches_for_item(new_item)
        if matches:
            send_match_email_notification(new_item, matches)
            flash(
                f"Your {item_type} item was posted! We found {len(matches)} potential match(es) on the board.",
                "success",
            )
        else:
            flash(f"Your {item_type} item has been posted successfully!", "success")

        return redirect(url_for("index"))

    return render_template(
        "post_item.html",
        form_data={},
        default_type=default_type,
    )


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if is_admin():
        return redirect(url_for("admin_dashboard"))

    if request.method == "POST":
        password = request.form.get("password", "")
        if check_password_hash(ADMIN_PASSWORD_HASH, password):
            session["is_admin"] = True
            flash("Welcome back, Admin!", "success")
            return redirect(url_for("admin_dashboard"))
        flash("Invalid admin password.", "danger")

    return render_template("admin_login.html")


@app.route("/admin/logout", methods=["POST"])
def admin_logout():
    session.pop("is_admin", None)
    flash("Logged out from admin panel.", "info")
    return redirect(url_for("index"))


@app.route("/admin")
@admin_required
def admin_dashboard():
    items = Item.query.order_by(Item.created_at.desc()).all()
    total_count = len(items)
    lost_count = sum(1 for i in items if i.item_type == "lost" and i.status == "open")
    found_count = sum(1 for i in items if i.item_type == "found" and i.status == "open")
    resolved_count = sum(1 for i in items if i.status == "resolved")

    stats = {
        "total": total_count,
        "lost": lost_count,
        "found": found_count,
        "resolved": resolved_count,
    }

    return render_template(
        "admin.html",
        items=items,
        stats=stats,
        total_count=total_count,
        lost_count=lost_count,
        found_count=found_count,
        resolved_count=resolved_count,
    )


@app.route("/admin/item/<int:item_id>/toggle-status", methods=["POST"])
@admin_required
def toggle_item_status(item_id):
    item = Item.query.get_or_404(item_id)
    item.status = "resolved" if item.status == "open" else "open"
    db.session.commit()
    flash(f"Updated '{item.title}' status to {item.status.upper()}.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/item/<int:item_id>/delete", methods=["POST"])
@admin_required
def delete_item(item_id):
    item = Item.query.get_or_404(item_id)
    title = item.title
    db.session.delete(item)
    db.session.commit()
    flash(f"Deleted '{title}'.", "warning")
    return redirect(url_for("admin_dashboard"))


if __name__ == "__main__":
    with app.app_context():
        db.create_all()
    app.run(debug=True)