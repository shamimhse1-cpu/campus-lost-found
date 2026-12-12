import base64
import io
import os
import smtplib
from datetime import datetime
from email.message import EmailMessage
from urllib.parse import quote
from flask import Flask, flash, redirect, render_template, request, session, url_for
from flask_sqlalchemy import SQLAlchemy
from PIL import Image

app = Flask(__name__)
app.config["SECRET_KEY"] = "campus-lost-found-secret"
app.config["ADMIN_PASSWORD"] = "admin123"
app.config["ADMIN_SECRET_KEY"] = "campus-admin-2026"

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}

if os.environ.get("VERCEL"):
    DB_PATH = "/tmp/campus_lost_found.db"
else:
    DB_PATH = os.path.join(BASE_DIR, "campus_lost_found.db")

app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{DB_PATH}"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)


class Item(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    item_type = db.Column(db.String(20), nullable=False)
    title = db.Column(db.String(120), nullable=False)
    category = db.Column(db.String(60), nullable=False)
    location = db.Column(db.String(120), nullable=False)
    description = db.Column(db.Text, nullable=False)
    posted_by = db.Column(db.String(100), nullable=False)
    contact_info = db.Column(db.String(120), nullable=False)
    image_data = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(20), nullable=False, default="Open")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


def ensure_tables():
    try:
        db.create_all()
    except Exception as e:
        print("Database initialization error:", e)


with app.app_context():
    ensure_tables()


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def encode_image_to_base64(file_storage):
    img = Image.open(file_storage.stream)
    if img.mode in ("RGBA", "P"):
        img = img.convert("RGB")
    img.thumbnail((600, 600))
    buffer = io.BytesIO()
    img.save(buffer, format="JPEG", quality=75, optimize=True)
    encoded = base64.b64encode(buffer.getvalue()).decode("utf-8")
    return f"data:image/jpeg;base64,{encoded}"


def is_email_address(text):
    value = (text or "").strip()
    return "@" in value and "." in value.split("@")[-1]


def build_mailto_link(lost_item, found_item):
    recipient = (lost_item.contact_info or "").strip()
    if not is_email_address(recipient):
        return None
    subject = quote(f"Campus Lost & Found Match: {found_item.title}")
    body = quote(
        f"Hello {lost_item.posted_by},\n\n"
        f"A found item matching your lost report ('{lost_item.title}') has been posted.\n\n"
        f"Found Item: {found_item.title}\n"
        f"Category: {found_item.category}\n"
        f"Location: {found_item.location}\n"
        f"Description: {found_item.description}\n"
        f"Found By: {found_item.posted_by}\n"
        f"Contact: {found_item.contact_info}\n"
    )
    return f"mailto:{recipient}?subject={subject}&body={body}"


def send_match_email(lost_item, found_item):
    recipient = (lost_item.contact_info or "").strip()
    sender_email = os.environ.get("MAIL_USERNAME", "").strip()
    sender_password = os.environ.get("MAIL_APP_PASSWORD", "").replace(" ", "").strip()

    if not is_email_address(recipient):
        return False, "Lost contact is not an email address."
    if not sender_email or not sender_password:
        return False, "MAIL_USERNAME or MAIL_APP_PASSWORD not set on Vercel."

    msg = EmailMessage()
    msg["Subject"] = f"Campus Lost & Found Match Alert: {found_item.title}"
    msg["From"] = sender_email
    msg["To"] = recipient
    msg.set_content(
        f"Hello {lost_item.posted_by},\n\n"
        f"Good news! A found item matching your lost report ('{lost_item.title}') has been posted on Campus Lost & Found.\n\n"
        f"--- Found Item Details ---\n"
        f"Title: {found_item.title}\n"
        f"Category: {found_item.category}\n"
        f"Found Location: {found_item.location}\n"
        f"Description: {found_item.description}\n"
        f"Found By: {found_item.posted_by}\n"
        f"Contact Info: {found_item.contact_info}\n\n"
        f"Please reach out to the finder to verify and collect your item.\n"
        f"- Campus Lost & Found Team"
    )

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=10) as smtp:
            smtp.login(sender_email, sender_password)
            smtp.send_message(msg)
        return True, f"Auto-email sent to {recipient}."
    except Exception as e:
        return False, f"SMTP Error: {e}"


def norm_type(val):
    return (val or "").strip().lower()


def items_match(lost_item, found_item):
    l_title = (lost_item.title or "").lower().strip()
    f_title = (found_item.title or "").lower().strip()
    l_loc = (lost_item.location or "").lower().strip()
    f_loc = (found_item.location or "").lower().strip()
    l_cat = (lost_item.category or "").lower().strip()
    f_cat = (found_item.category or "").lower().strip()

    title_match = bool(l_title and f_title and (l_title in f_title or f_title in l_title))
    cat_loc_match = bool(l_cat and l_cat == f_cat and l_loc and f_loc and (l_loc in f_loc or f_loc in l_loc))
    return title_match or cat_loc_match


def find_live_matches(all_items):
    lost_items = [i for i in all_items if norm_type(i.item_type) == "lost" and norm_type(i.status) == "open"]
    found_items = [i for i in all_items if norm_type(i.item_type) == "found" and norm_type(i.status) == "open"]
    matches = []
    for lost in lost_items:
        for found in found_items:
            if items_match(lost, found):
                matches.append({
                    "lost": lost,
                    "found": found,
                    "mailto_url": build_mailto_link(lost, found),
                })
    return matches


@app.context_processor
def inject_global_context():
    try:
        ensure_tables()
        all_items = Item.query.order_by(Item.created_at.desc()).all()
        live_matches = find_live_matches(all_items)
    except Exception:
        live_matches = []
    return {
        "is_admin": bool(session.get("is_admin")),
        "live_matches": live_matches,
    }


@app.route("/")
def index():
    ensure_tables()
    q = request.args.get("q", "").strip()
    item_type = request.args.get("type", "").strip().lower()
    category = request.args.get("category", "").strip()

    all_items_list = Item.query.order_by(Item.created_at.desc()).all()
    live_matches = find_live_matches(all_items_list)

    stats = {
        "total": len(all_items_list),
        "lost": sum(1 for i in all_items_list if norm_type(i.item_type) == "lost"),
        "found": sum(1 for i in all_items_list if norm_type(i.item_type) == "found"),
        "matches": len(live_matches),
    }

    query = Item.query
    if q:
        like_q = f"%{q}%"
        query = query.filter(
            db.or_(
                Item.title.ilike(like_q),
                Item.location.ilike(like_q),
                Item.category.ilike(like_q),
                Item.description.ilike(like_q),
                Item.posted_by.ilike(like_q),
            )
        )
    if item_type in {"lost", "found"}:
        query = query.filter(db.func.lower(Item.item_type) == item_type)
    if category and category != "All":
        query = query.filter(Item.category == category)

    items = query.order_by(Item.created_at.desc()).all()
    categories = ["ID Card", "Electronics", "Books & Notes", "Bag & Wallet", "Keys", "Other"]
    return render_template(
        "index.html",
        items=items,
        categories=categories,
        q=q,
        selected_type=request.args.get("type", "").strip(),
        selected_category=category,
        stats=stats,
    )


@app.route("/post", methods=["GET", "POST"])
def post_item():
    ensure_tables()
    categories = ["ID Card", "Electronics", "Books & Notes", "Bag & Wallet", "Keys", "Other"]
    if request.method == "POST":
        raw_type = request.form.get("item_type", "").strip().lower()
        item_type = "Found" if raw_type == "found" else "Lost" if raw_type == "lost" else ""
        title = request.form.get("title", "").strip()
        category = request.form.get("category", "").strip()
        location = request.form.get("location", "").strip()
        description = request.form.get("description", "").strip()
        posted_by = request.form.get("posted_by", "").strip()
        contact_info = request.form.get("contact_info", "").strip()
        image_file = request.files.get("image")

        if not all([item_type, title, category, location, description, posted_by, contact_info]):
            flash("Please fill in all required fields.", "danger")
            return render_template("post_item.html", categories=categories)

        encoded_img = None
        if image_file and image_file.filename:
            if allowed_file(image_file.filename):
                try:
                    encoded_img = encode_image_to_base64(image_file)
                except Exception:
                    flash("Could not process the uploaded image.", "danger")
                    return render_template("post_item.html", categories=categories)
            else:
                flash("Only PNG, JPG, JPEG, GIF, and WEBP images are allowed.", "danger")
                return render_template("post_item.html", categories=categories)

        new_item = Item(
            item_type=item_type,
            title=title,
            category=category,
            location=location,
            description=description,
            posted_by=posted_by,
            contact_info=contact_info,
            image_data=encoded_img,
            status="Open",
        )
        db.session.add(new_item)
        db.session.commit()

        opposite_type = "found" if item_type == "Lost" else "lost"
        open_opposites = Item.query.filter(
            db.func.lower(Item.item_type) == opposite_type,
            db.func.lower(Item.status) == "open",
        ).all()

        matched_opposites = []
        mail_notes = []
        for opp in open_opposites:
            lost_obj = new_item if new_item.item_type == "Lost" else opp
            found_obj = opp if new_item.item_type == "Lost" else new_item
            if items_match(lost_obj, found_obj):
                matched_opposites.append((lost_obj, found_obj))
                _, note = send_match_email(lost_obj, found_obj)
                mail_notes.append(note)

        if matched_opposites:
            flash(f"Match found! {mail_notes[0]}", "info")
        else:
            flash("Item posted successfully!", "success")

        return redirect(url_for("index"))

    return render_template("post_item.html", categories=categories)


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    secret_key = request.args.get("key", "") or request.form.get("key", "")
    if secret_key != app.config["ADMIN_SECRET_KEY"] and not session.get("is_admin"):
        return redirect(url_for("index"))

    if request.method == "POST":
        password = request.form.get("password", "")
        if password == app.config["ADMIN_PASSWORD"]:
            session["is_admin"] = True
            flash("Logged in as Admin.", "success")
            return redirect(url_for("admin_panel"))
        flash("Invalid admin password.", "danger")
        return redirect(url_for("admin_login", key=app.config["ADMIN_SECRET_KEY"]))

    return render_template("admin_login.html", secret_key=app.config["ADMIN_SECRET_KEY"])


@app.route("/admin/logout")
def admin_logout():
    session.pop("is_admin", None)
    flash("Logged out from Admin.", "info")
    return redirect(url_for("index"))


@app.route("/admin")
def admin_panel():
    if not session.get("is_admin"):
        return redirect(url_for("index"))
    ensure_tables()
    items = Item.query.order_by(Item.created_at.desc()).all()
    return render_template("admin.html", items=items)


@app.route("/admin/resolve/<int:item_id>", methods=["POST"])
def resolve_item(item_id):
    if not session.get("is_admin"):
        return redirect(url_for("index"))
    item = Item.query.get_or_404(item_id)
    item.status = "Resolved" if item.status == "Open" else "Open"
    db.session.commit()
    flash(f"Item marked as {item.status}.", "success")
    return redirect(request.referrer or url_for("admin_panel"))


@app.route("/admin/delete/<int:item_id>", methods=["POST"])
def delete_item(item_id):
    if not session.get("is_admin"):
        return redirect(url_for("index"))
    item = Item.query.get_or_404(item_id)
    db.session.delete(item)
    db.session.commit()
    flash("Item deleted.", "warning")
    return redirect(request.referrer or url_for("admin_panel"))


if __name__ == "__main__":
    app.run(debug=True)