import os
import re
from datetime import datetime, timedelta
from flask import Flask, flash, jsonify, redirect, render_template, request, session, url_for
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import or_

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-secret-change-in-prod")

database_url = os.environ.get("DATABASE_URL", "sqlite:///campus_lost_found.db")
if database_url.startswith("postgres://"):
    database_url = database_url.replace("postgres://", "postgresql://", 1)

app.config["SQLALCHEMY_DATABASE_URI"] = database_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)


class Item(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    item_type = db.Column(db.String(20), nullable=False)       # lost | found
    title = db.Column(db.String(140), nullable=False)
    category = db.Column(db.String(80), nullable=False)
    location = db.Column(db.String(140), nullable=False)
    description = db.Column(db.Text, nullable=True)
    image_url = db.Column(db.String(300), nullable=True)
    reporter_name = db.Column(db.String(120), nullable=True)
    contact = db.Column(db.String(160), nullable=False)
    status = db.Column(db.String(20), default="open", nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)


def compute_matches(open_items):
    lost_items = [i for i in open_items if i.item_type.lower() == "lost"]
    found_items = [i for i in open_items if i.item_type.lower() == "found"]
    matches = []
    for lost in lost_items:
        for found in found_items:
            same_cat = (lost.category or "").strip().lower() == (found.category or "").strip().lower()
            lost_words = set(re.findall(r"\w+", (lost.title or "").lower()))
            found_words = set(re.findall(r"\w+", (found.title or "").lower()))
            if same_cat or (lost_words & found_words):
                matches.append({"lost": lost, "found": found})
    return matches


@app.route("/")
def index():
    q = (request.args.get("q") or "").strip()
    selected_category = (request.args.get("category") or "").strip()
    selected_type = (request.args.get("item_type") or "").strip().lower()
    selected_status = (request.args.get("status") or "").strip().lower()
    selected_zone = (request.args.get("zone") or "").strip()
    selected_date = (request.args.get("date") or "").strip()

    query = Item.query

    if q:
        like = f"%{q}%"
        query = query.filter(
            or_(
                Item.title.ilike(like),
                Item.description.ilike(like),
                Item.location.ilike(like),
                Item.category.ilike(like),
            )
        )
    if selected_category:
        query = query.filter(Item.category.ilike(selected_category))
    if selected_type in ("lost", "found"):
        query = query.filter(Item.item_type == selected_type)
    if selected_status in ("open", "resolved"):
        query = query.filter(Item.status == selected_status)
    if selected_zone:
        query = query.filter(Item.location.ilike(f"%{selected_zone}%"))
    if selected_date:
        try:
            day_start = datetime.strptime(selected_date, "%Y-%m-%d")
            day_end = day_start + timedelta(days=1)
            query = query.filter(Item.created_at >= day_start, Item.created_at < day_end)
        except ValueError:
            pass

    items = query.order_by(Item.created_at.desc()).all()
    open_items = Item.query.filter_by(status="open").all()
    matches = compute_matches(open_items)

    return render_template(
        "index.html",
        items=items,
        matches=matches,
        match_count=len(matches),
        q=q,
        selected_category=selected_category,
        selected_type=selected_type,
        selected_status=selected_status,
        selected_zone=selected_zone,
        selected_date=selected_date,
    )


@app.route("/post", methods=["GET", "POST"])
def post_item():
    if request.method == "POST":
        item_type = (request.form.get("item_type") or "lost").strip().lower()
        title = (request.form.get("title") or "").strip()
        category = (request.form.get("category") or "General").strip()
        location = (request.form.get("location") or "").strip()
        description = (request.form.get("description") or "").strip()
        reporter_name = (request.form.get("reporter_name") or "").strip()
        contact = (request.form.get("contact") or "").strip()
        image_url = (request.form.get("image_url") or "").strip() or None

        if not title or not location or not contact:
            flash("Title, location, and contact are required.", "error")
            return redirect(url_for("post_item"))

        now_ts = datetime.utcnow().timestamp()
        recent_posts = [t for t in session.get("post_timestamps", []) if now_ts - t < 600]
        if len(recent_posts) >= 5:
            flash("Too many submissions in a short time. Please try again later.", "warning")
            return redirect(url_for("post_item"))

        cutoff = datetime.utcnow() - timedelta(hours=24)
        duplicate = Item.query.filter(
            Item.item_type == item_type,
            Item.status == "open",
            Item.created_at >= cutoff,
            Item.title.ilike(title),
            Item.location.ilike(location),
        ).first()
        if duplicate:
            flash("A similar open report with the same title and location already exists.", "warning")
            return redirect(url_for("post_item"))

        item = Item(
            item_type=item_type,
            title=title,
            category=category,
            location=location,
            description=description,
            image_url=image_url,
            reporter_name=reporter_name,
            contact=contact,
            status="open",
        )
        db.session.add(item)
        db.session.commit()

        recent_posts.append(now_ts)
        session["post_timestamps"] = recent_posts

        flash("Item submitted successfully!", "success")
        return redirect(url_for("index"))

    return render_template("post_item.html")


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        password = request.form.get("password", "")
        expected = os.environ.get("ADMIN_PASSWORD", "admin123")
        if password == expected:
            session["is_admin"] = True
            flash("Logged in as admin.", "success")
            return redirect(url_for("admin_dashboard"))
        flash("Invalid admin password.", "error")
    return render_template("admin_login.html")


@app.route("/admin")
def admin_dashboard():
    if not session.get("is_admin"):
        return redirect(url_for("admin_login"))
    items = Item.query.order_by(Item.created_at.desc()).all()
    return render_template("admin.html", items=items)


@app.route("/admin/toggle/<int:item_id>", methods=["POST"])
def admin_toggle(item_id):
    if not session.get("is_admin"):
        return redirect(url_for("admin_login"))
    item = Item.query.get_or_404(item_id)
    item.status = "resolved" if item.status == "open" else "open"
    db.session.commit()
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/delete/<int:item_id>", methods=["POST"])
def admin_delete(item_id):
    if not session.get("is_admin"):
        return redirect(url_for("admin_login"))
    item = Item.query.get_or_404(item_id)
    db.session.delete(item)
    db.session.commit()
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/logout")
def admin_logout():
    session.pop("is_admin", None)
    return redirect(url_for("index"))


@app.route("/health")
def health():
    return jsonify({"status": "ok"}), 200


if __name__ == "__main__":
    with app.app_context():
        db.create_all()
    app.run(debug=True)