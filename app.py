import os
from datetime import datetime
from functools import wraps
from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    flash,
    session,
    send_from_directory,
)
from flask_sqlalchemy import SQLAlchemy
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.config["SECRET_KEY"] = "campus-lost-found-secret"
app.config["ADMIN_PASSWORD"] = "admin123"
app.config["ADMIN_SECRET_KEY"] = "campus-admin-2026"

if os.environ.get("VERCEL"):
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:////tmp/lost_found_public.db"
    UPLOAD_FOLDER = "/tmp/uploads"
else:
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///lost_found_public.db"
    UPLOAD_FOLDER = os.path.join("static", "uploads")

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER

ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif"}

db = SQLAlchemy(app)


class Item(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(120), nullable=False)
    item_type = db.Column(db.String(20), nullable=False)  # 'lost' or 'found'
    category = db.Column(db.String(50), nullable=False)
    location = db.Column(db.String(120), nullable=False)
    posted_by = db.Column(db.String(120), nullable=False)
    contact_info = db.Column(db.String(120), nullable=False)
    description = db.Column(db.Text, nullable=False)
    image_filename = db.Column(db.String(200), nullable=True)
    status = db.Column(db.String(20), default="open")  # 'open' or 'resolved'
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def admin_required(view_func):
    @wraps(view_func)
    def wrapped_view(*args, **kwargs):
        if not session.get("is_admin"):
            flash("Admin access required for this action.", "warning")
            return redirect(url_for("admin_login"))
        return view_func(*args, **kwargs)

    return wrapped_view


with app.app_context():
    db.create_all()


@app.route("/uploads/<filename>")
def uploaded_file(filename):
    return send_from_directory(app.config["UPLOAD_FOLDER"], filename)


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

    return render_template("admin_login.html")


@app.route("/admin/logout")
def admin_logout():
    session.pop("is_admin", None)
    flash("Logged out from Admin mode.", "info")
    return redirect(url_for("index"))


@app.route("/admin")
@admin_required
def admin_panel():
    items = Item.query.order_by(Item.created_at.desc()).all()
    total_count = len(items)
    open_count = sum(1 for item in items if item.status == "open")
    resolved_count = sum(1 for item in items if item.status == "resolved")
    return render_template(
        "admin.html",
        items=items,
        total_count=total_count,
        open_count=open_count,
        resolved_count=resolved_count,
    )


@app.route("/")
def index():
    item_type = request.args.get("type", "all")
    category = request.args.get("category", "all").strip()
    search = request.args.get("q", "").strip()

    query = Item.query
    if item_type in ("lost", "found"):
        query = query.filter_by(item_type=item_type)

    if category and category.lower() != "all":
        query = query.filter(Item.category.ilike(category))

    if search:
        like_pattern = f"%{search}%"
        query = query.filter(
            db.or_(
                Item.title.ilike(like_pattern),
                Item.description.ilike(like_pattern),
                Item.location.ilike(like_pattern),
                Item.category.ilike(like_pattern),
                Item.posted_by.ilike(like_pattern),
            )
        )

    items = query.order_by(Item.created_at.desc()).all()

    raw_categories = db.session.query(Item.category).distinct().all()
    categories = sorted(
        {c[0].strip() for c in raw_categories if c[0] and c[0].strip()},
        key=lambda x: x.lower(),
    )

    return render_template(
        "index.html",
        items=items,
        categories=categories,
        current_type=item_type,
        current_category=category,
        search=search,
        is_admin=session.get("is_admin", False),
    )


@app.route("/post", methods=["GET", "POST"])
def post_item():
    if request.method == "POST":
        title = request.form["title"].strip()
        item_type = request.form["item_type"]
        category = request.form["category"].strip()
        location = request.form["location"].strip()
        posted_by = request.form["posted_by"].strip()
        contact_info = request.form["contact_info"].strip()
        description = request.form["description"].strip()

        image_filename = None
        file = request.files.get("image")
        if file and file.filename and allowed_file(file.filename):
            safe_name = secure_filename(file.filename)
            image_filename = f"{int(datetime.utcnow().timestamp())}_{safe_name}"
            file.save(os.path.join(app.config["UPLOAD_FOLDER"], image_filename))

        new_item = Item(
            title=title,
            item_type=item_type,
            category=category,
            location=location,
            posted_by=posted_by,
            contact_info=contact_info,
            description=description,
            image_filename=image_filename,
        )
        db.session.add(new_item)
        db.session.commit()
        flash("Item report submitted successfully.", "success")
        return redirect(url_for("index"))

    return render_template("post_item.html")


@app.route("/resolve/<int:item_id>", methods=["POST"])
@admin_required
def resolve_item(item_id):
    item = Item.query.get_or_404(item_id)
    item.status = "resolved"
    db.session.commit()
    flash(f'"{item.title}" has been marked as Resolved.', "info")
    return redirect(request.referrer or url_for("index"))


@app.route("/reopen/<int:item_id>", methods=["POST"])
@admin_required
def reopen_item(item_id):
    item = Item.query.get_or_404(item_id)
    item.status = "open"
    db.session.commit()
    flash(f'"{item.title}" has been reopened.', "warning")
    return redirect(request.referrer or url_for("index"))


@app.route("/delete/<int:item_id>", methods=["POST"])
@admin_required
def delete_item(item_id):
    item = Item.query.get_or_404(item_id)
    if item.image_filename:
        image_path = os.path.join(app.config["UPLOAD_FOLDER"], item.image_filename)
        if os.path.exists(image_path):
            os.remove(image_path)
    title = item.title
    db.session.delete(item)
    db.session.commit()
    flash(f'"{title}" has been deleted.', "secondary")
    return redirect(request.referrer or url_for("index"))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)