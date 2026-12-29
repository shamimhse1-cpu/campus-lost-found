import os
import smtplib
from datetime import datetime
from email.message import EmailMessage
from functools import wraps
import requests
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
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "campus-lost-found-secret-key")

database_url = os.environ.get("DATABASE_URL", "sqlite:///campus_lost_found.db")
if database_url.startswith("postgres://"):
    database_url = database_url.replace("postgres://", "postgresql://", 1)

app.config["SQLALCHEMY_DATABASE_URI"] = database_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)

ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin123")
ADMIN_PASSWORD_HASH = generate_password_hash(ADMIN_PASSWORD)

CATEGORIES = [
    "ID Cards",
    "Mobile & Tech",
    "Keys",
    "Bags & Wallets",
    "Books & Stationery",
    "Watches & Accessories",
    "Others",
]


class Item(db.Model):
    __tablename__ = "item"

    id = db.Column(db.Integer, primary_key=True)
    item_type = db.Column(db.String(20), nullable=False)
    category = db.Column(db.String(80), nullable=False)
    title = db.Column(db.String(160), nullable=False)
    location = db.Column(db.String(160), nullable=False)
    description = db.Column(db.Text, nullable=True)
    reporter_name = db.Column(db.String(120), nullable=True)
    contact = db.Column(db.String(160), nullable=True)
    contact_info = db.Column(db.String(160), nullable=False)
    image_url = db.Column(db.String(300), nullable=True)
    image_data = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(20), default="open", nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)


def init_db_safe():
    try:
        with app.app_context():
            db.create_all()
    except Exception as exc:
        app.logger.warning("DB init skipped: %s", exc)


init_db_safe()


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("is_admin"):
            flash("Please log in to access the Admin Panel.", "warning")
            return redirect(url_for("admin_login", next=request.path))
        return fn(*args, **kwargs)

    return wrapper


def compute_matches(all_items):
    open_lost = [i for i in all_items if i.item_type == "lost" and i.status == "open"]
    open_found = [i for i in all_items if i.item_type == "found" and i.status == "open"]
    matches = []
    for l_item in open_lost:
        for f_item in open_found:
            if (l_item.category or "").lower() == (f_item.category or "").lower():
                matches.append(
                    {
                        "lost_item": l_item,
                        "found_item": f_item,
                        "category": l_item.category,
                        "location": f_item.location or l_item.location,
                    }
                )
    return matches


def upload_to_cloudinary(file_storage):
    cloud_name = os.environ.get("CLOUDINARY_CLOUD_NAME")
    upload_preset = os.environ.get(
        "CLOUDINARY_UPLOAD_PRESET", "campus_lost_found_preset"
    )
    if not cloud_name or not upload_preset:
        return None, "Cloudinary environment variables are missing on Vercel."

    file_storage.stream.seek(0)
    try:
        resp = requests.post(
            f"https://api.cloudinary.com/v1_1/{cloud_name}/image/upload",
            files={
                "file": (
                    file_storage.filename,
                    file_storage.stream,
                    file_storage.mimetype or "application/octet-stream",
                )
            },
            data={"upload_preset": upload_preset},
            timeout=25,
        )
    except requests.RequestException as exc:
        return None, f"Cloudinary request failed: {exc}"

    if not resp.ok:
        return None, f"Cloudinary error ({resp.status_code}): {resp.text[:200]}"

    secure_url = resp.json().get("secure_url")
    if not secure_url:
        return None, "Cloudinary did not return a secure_url."
    return secure_url, None


def send_match_email(to_email, subject, text_body, reply_to=None):
    to_addr = (to_email or "").strip()
    if "@" not in to_addr:
        return False

    # 1. Try Resend if RESEND_API_KEY is configured
    api_key = (os.environ.get("RESEND_API_KEY") or "").strip()
    from_email = (
        os.environ.get("MAIL_FROM")
        or os.environ.get("MAIL_USERNAME")
        or "onboarding@resend.dev"
    ).strip()

    if api_key:
        payload = {
            "from": from_email,
            "to": [to_addr],
            "subject": subject,
            "text": text_body,
        }
        if reply_to and "@" in reply_to:
            payload["reply_to"] = reply_to.strip()
        try:
            resp = requests.post(
                "https://api.resend.com/emails",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=10,
            )
            if resp.ok:
                return True
            app.logger.warning(
                "Resend error for %s (%s): %s",
                to_addr,
                resp.status_code,
                resp.text[:300],
            )
        except requests.RequestException as exc:
            app.logger.warning("Resend request failed for %s: %s", to_addr, exc)

    # 2. Fallback to Gmail SMTP using MAIL_USERNAME & MAIL_APP_PASSWORD
    smtp_user = (os.environ.get("MAIL_USERNAME") or "").strip()
    smtp_pass = (os.environ.get("MAIL_APP_PASSWORD") or "").strip()
    if not smtp_user or not smtp_pass:
        app.logger.warning("Email skipped: MAIL_USERNAME or MAIL_APP_PASSWORD is missing.")
        return False

    msg = EmailMessage()
    msg["From"] = smtp_user
    msg["To"] = to_addr
    msg["Subject"] = subject
    if reply_to and "@" in reply_to:
        msg["Reply-To"] = reply_to.strip()
    msg.set_content(text_body)

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=10) as server:
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
        return True
    except Exception as exc:
        app.logger.warning("SMTP email failed for %s: %s", to_addr, exc)
        return False


@app.route("/")
def index():
    all_items = Item.query.order_by(Item.id.desc()).all()
    match_notifications = compute_matches(all_items)

    stats = {
        "total": len(all_items),
        "lost": sum(1 for i in all_items if i.item_type == "lost"),
        "found": sum(1 for i in all_items if i.item_type == "found"),
        "active_matches": len(match_notifications),
    }

    search_query = (request.args.get("q") or "").strip()
    active_type = (request.args.get("type") or "all").strip().lower()
    active_status = (request.args.get("status") or "all").strip().lower()
    active_category = (request.args.get("category") or "all").strip()

    filtered = all_items
    if active_type in ("lost", "found"):
        filtered = [i for i in filtered if i.item_type == active_type]
    if active_status in ("open", "resolved"):
        filtered = [i for i in filtered if i.status == active_status]
    if active_category and active_category.lower() != "all":
        filtered = [
            i for i in filtered if (i.category or "").lower() == active_category.lower()
        ]
    if search_query:
        q = search_query.lower()
        filtered = [
            i
            for i in filtered
            if q in (i.title or "").lower()
            or q in (i.location or "").lower()
            or q in (i.category or "").lower()
            or q in (i.reporter_name or "").lower()
            or q in (i.description or "").lower()
        ]

    return render_template(
        "index.html",
        items=filtered,
        stats=stats,
        categories=CATEGORIES,
        active_category=active_category,
        active_type=active_type,
        active_status=active_status,
        search_query=search_query,
        match_notifications=match_notifications,
        match_notification_count=len(match_notifications),
        is_admin=bool(session.get("is_admin")),
    )


@app.route("/post", methods=["GET", "POST"])
def post_item():
    if request.method == "POST":
        item_type = (request.form.get("item_type") or "lost").strip().lower()
        category = (request.form.get("category") or "Others").strip()
        title = (request.form.get("title") or "").strip()
        location = (request.form.get("location") or "").strip()
        description = (request.form.get("description") or "").strip() or None
        reporter_name = (request.form.get("reporter_name") or "").strip() or "Anonymous"
        contact_info = (
            request.form.get("contact_info") or request.form.get("contact") or ""
        ).strip()

        raw_image_data = (request.form.get("image_data") or "").strip() or None
        raw_image_url = (request.form.get("image_url") or "").strip() or None

        if item_type not in ("lost", "found"):
            item_type = "lost"

        if not title or not location or not contact_info:
            flash("Title, location, and contact are required.", "warning")
            return redirect(url_for("post_item"))

        existing = Item.query.filter(
            Item.item_type == item_type,
            Item.category == category,
            db.func.lower(Item.title) == title.lower(),
            db.func.lower(Item.location) == location.lower(),
            db.func.lower(Item.contact_info) == contact_info.lower(),
            Item.status == "open",
        ).first()
        if existing:
            flash(
                "You already have an open report with the same type, category, title, and location.",
                "warning",
            )
            return redirect(url_for("post_item"))

        image_url = raw_image_url
        image_data = (
            raw_image_data
            if raw_image_data and raw_image_data.startswith("data:image/")
            else None
        )

        photo_file = request.files.get("photo_file")
        if photo_file and photo_file.filename:
            uploaded_url, err = upload_to_cloudinary(photo_file)
            if err:
                flash(
                    f"{err} Photo could not be uploaded; check Cloudinary env vars.",
                    "warning",
                )
            else:
                image_url = uploaded_url

        new_item = Item(
            item_type=item_type,
            category=category,
            title=title,
            location=location,
            description=description,
            reporter_name=reporter_name,
            contact=contact_info,
            contact_info=contact_info,
            image_url=image_url,
            image_data=image_data,
            status="open",
        )
        db.session.add(new_item)
        db.session.commit()

        try:
            # ১. সাবমিট করার সাথে সাথেই রিপোর্টারের মেইলে কনফার্মেশন পাঠানো
            if contact_info and "@" in contact_info:
                confirm_body = (
                    f"Your {item_type.upper()} report has been received on Campus Lost & Found.\n\n"
                    f"Report ID: #{new_item.id}\n"
                    f"Category: {category}\n"
                    f"Title: {title}\n"
                    f"Location: {location}\n"
                    f"Status: {new_item.status}\n\n"
                    f"We will also notify you if a matching item is posted."
                )
                send_match_email(
                    contact_info,
                    f"Report Received (#{new_item.id}) — Campus Lost & Found",
                    confirm_body,
                )

            # ২. ম্যাচ পাওয়া গেলে ম্যাচ অ্যালার্ট মেইল পাঠানো
            all_items = Item.query.order_by(Item.id.desc()).all()
            sent_to = set()
            for m in compute_matches(all_items):
                l_item = m.get("lost_item")
                f_item = m.get("found_item")
                if not l_item or not f_item:
                    continue
                if new_item.id in (l_item.id, f_item.id):
                    l_contact = (l_item.contact_info or "").strip()
                    f_contact = (f_item.contact_info or "").strip()
                    body = (
                        f"Possible match found on Campus Lost & Found!\n"
                        f"Category: {m.get('category', category)} | Location: {m.get('location', location)}\n"
                        f"Lost: #{l_item.id} {l_item.title} ({l_contact})\n"
                        f"Found: #{f_item.id} {f_item.title} ({f_contact})"
                    )
                    for target, other in ((l_contact, f_contact), (f_contact, l_contact)):
                        key = target.lower()
                        if key and "@" in key and key not in sent_to:
                            if send_match_email(
                                target,
                                "Possible Lost & Found Match",
                                body,
                                reply_to=other if "@" in other else None,
                            ):
                                sent_to.add(key)
        except Exception as exc:
            app.logger.exception("Post-submit email notification error: %s", exc)

        flash("Report submitted successfully!", "success")
        return redirect(url_for("index"))

    return render_template("post_item.html", categories=CATEGORIES)


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        password = request.form.get("password") or ""
        if check_password_hash(ADMIN_PASSWORD_HASH, password):
            session["is_admin"] = True
            flash("Logged in to Admin Panel.", "success")
            return redirect(request.args.get("next") or url_for("admin_dashboard"))
        flash("Invalid admin password.", "danger")
    return render_template("admin_login.html")


@app.route("/admin/logout")
def admin_logout():
    session.pop("is_admin", None)
    flash("Logged out.", "info")
    return redirect(url_for("index"))


@app.route("/admin")
@admin_required
def admin_dashboard():
    items = Item.query.order_by(Item.id.desc()).all()
    open_count = sum(1 for i in items if i.status == "open")
    resolved_count = sum(1 for i in items if i.status == "resolved")
    return render_template(
        "admin.html",
        items=items,
        open_count=open_count,
        resolved_count=resolved_count,
    )


@app.route("/admin/item/<int:item_id>/toggle", methods=["POST"])
@admin_required
def admin_toggle(item_id):
    item = Item.query.get_or_404(item_id)
    item.status = "resolved" if item.status == "open" else "open"
    db.session.commit()
    flash(f"Report #{item.id} marked as {item.status}.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/item/<int:item_id>/delete", methods=["POST"])
@admin_required
def admin_delete(item_id):
    item = Item.query.get_or_404(item_id)
    db.session.delete(item)
    db.session.commit()
    flash(f"Report #{item.id} deleted.", "info")
    return redirect(url_for("admin_dashboard"))


if __name__ == "__main__":
    app.run(debug=True)