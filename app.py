import os
import uuid
from datetime import datetime
from flask import (
    Flask,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from flask_sqlalchemy import SQLAlchemy
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.config["SECRET_KEY"] = "campus-lost-found-secret"
app.config["ADMIN_PASSWORD"] = "admin123"
app.config["ADMIN_SECRET_KEY"] = "campus-admin-2026"

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}

if os.environ.get("VERCEL"):
    DB_PATH = "/tmp/campus_lost_found.db"
    UPLOAD_FOLDER = "/tmp/uploads"
else:
    DB_PATH = os.path.join(BASE_DIR, "campus_lost_found.db")
    UPLOAD_FOLDER = os.path.join(BASE_DIR, "static", "uploads")

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{DB_PATH}"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER

db = SQLAlchemy(app)


class Item(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    item_type = db.Column(db.String(20), nullable=False)  # Lost or Found
    title = db.Column(db.String(120), nullable=False)
    category = db.Column(db.String(60), nullable=False)
    location = db.Column(db.String(120), nullable=False)
    description = db.Column(db.Text, nullable=False)
    posted_by = db.Column(db.String(100), nullable=False)
    contact_info = db.Column(db.String(120), nullable=False)
    image_filename = db.Column(db.String(255), nullable=True)
    status = db.Column(db.String(20), nullable=False, default="Open")  # Open or Resolved
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


try:
    with app.app_context():
        db.create_all()
except Exception as e:
    print("Database initialization error:", e)


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


@app.context_processor
def inject_admin_status():
    return {"is_admin": bool(session.get("is_admin"))}


@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    return send_from_directory(app.config["UPLOAD_FOLDER"], filename)


@app.route("/")
def index():
    q = request.args.get("q", "").strip()
    item_type = request.args.get("type", "").strip()
    category = request.args.get("category", "").strip()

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
    if item_type in {"Lost", "Found"}:
        query = query.filter(Item.item_type == item_type)
    if category and category != "All":
        query = query.filter(Item.category == category)

    items = query.order_by(Item.created_at.desc()).all()
    categories = ["ID Card", "Electronics", "Books & Notes", "Bag & Wallet", "Keys", "Other"]
    return render_template(
        "index.html",
        items=items,
        categories=categories,
        q=q,
        selected_type=item_type,
        selected_category=category,
    )


@app.route("/post", methods=["GET", "POST"])
def post_item():
    categories = ["ID Card", "Electronics", "Books & Notes", "Bag & Wallet", "Keys", "Other"]
    if request.method == "POST":
        item_type = request.form.get("item_type", "").strip()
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

        saved_filename = None
        if image_file and image_file.filename:
            if allowed_file(image_file.filename):
                ext = image_file.filename.rsplit(".", 1)[1].lower()
                unique_name = f"{uuid.uuid4().hex}_{secure_filename(image_file.filename)}"
                if not unique_name.lower().endswith(f".{ext}"):
                    unique_name = f"{uuid.uuid4().hex}.{ext}"
                image_file.save(os.path.join(app.config["UPLOAD_FOLDER"], unique_name))
                saved_filename = unique_name
            else:
                flash("Only PNG, JPG, JPEG, GIF, and WEBP images are allowed.", "danger")
                return render_template("post_item.html", categories=categories)

        opposite_type = "Found" if item_type == "Lost" else "Lost"
        matched_items = Item.query.filter(
            Item.item_type == opposite_type,
            Item.status == "Open",
            db.or_(
                Item.title.ilike(f"%{title}%"),
                db.and_(Item.category == category, Item.location.ilike(f"%{location}%")),
            ),
        ).all()

        new_item = Item(
            item_type=item_type,
            title=title,
            category=category,
            location=location,
            description=description,
            posted_by=posted_by,
            contact_info=contact_info,
            image_filename=saved_filename,
            status="Open",
        )
        db.session.add(new_item)
        db.session.commit()

        if matched_items:
            first_match = matched_items[0]
            flash(
                f"Match Alert! '{first_match.title}' ({first_match.item_type}) was already posted at {first_match.location}. Contact: {first_match.contact_info}",
                "info",
            )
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
    if item.image_filename:
        img_path = os.path.join(app.config["UPLOAD_FOLDER"], item.image_filename)
        if os.path.exists(img_path):
            try:
                os.remove(img_path)
            except OSError:
                pass
    db.session.delete(item)
    db.session.commit()
    flash("Item deleted.", "warning")
    return redirect(request.referrer or url_for("admin_panel"))


if __name__ == "__main__":
    app.run(debug=True)