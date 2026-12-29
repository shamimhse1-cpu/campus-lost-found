import os
import requests
from flask import Flask, flash, redirect, render_template, request, url_for
from flask_sqlalchemy import SQLAlchemy

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "campus-lost-found-secret-key")

database_url = os.environ.get("DATABASE_URL", "sqlite:///campus_lost_found.db")
if database_url.startswith("postgres://"):
    database_url = database_url.replace("postgres://", "postgresql://", 1)

app.config["SQLALCHEMY_DATABASE_URI"] = database_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)


class Item(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    item_type = db.Column(db.String(20), nullable=False)
    category = db.Column(db.String(80), nullable=False)
    title = db.Column(db.String(160), nullable=False)
    location = db.Column(db.String(160), nullable=False)
    description = db.Column(db.Text, nullable=True)
    reporter_name = db.Column(db.String(120), nullable=True)
    contact = db.Column(db.String(120), nullable=False)
    image_url = db.Column(db.String(500), nullable=True)
    status = db.Column(db.String(20), default="open", nullable=False)


with app.app_context():
    db.create_all()


def upload_to_cloudinary(file_storage):
    cloud_name = os.environ.get("CLOUDINARY_CLOUD_NAME")
    upload_preset = os.environ.get("CLOUDINARY_UPLOAD_PRESET", "campus_lost_found_preset")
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
        return None, f"Cloudinary upload failed ({resp.status_code}): {resp.text[:200]}"

    secure_url = resp.json().get("secure_url")
    if not secure_url:
        return None, "Cloudinary did not return a secure_url."
    return secure_url, None


@app.route("/")
def index():
    items = Item.query.order_by(Item.id.desc()).all()
    return render_template("index.html", items=items)


@app.route("/post", methods=["GET", "POST"])
def post_item():
    if request.method == "POST":
        item_type = (request.form.get("item_type") or "lost").strip()
        category = (request.form.get("category") or "Others").strip()
        title = (request.form.get("title") or "").strip()
        location = (request.form.get("location") or "").strip()
        description = (request.form.get("description") or "").strip() or None
        reporter_name = (request.form.get("reporter_name") or "").strip() or None
        contact = (request.form.get("contact") or "").strip()
        image_url = (request.form.get("image_url") or "").strip() or None

        if not title or not location or not contact:
            flash("Title, location, and contact are required.", "warning")
            return redirect(url_for("post_item"))

        existing = Item.query.filter(
            db.func.lower(Item.title) == title.lower(),
            db.func.lower(Item.location) == location.lower(),
            Item.status == "open",
        ).first()
        if existing:
            flash("A similar open report with the same title and location already exists.", "warning")
            return redirect