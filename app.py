import csv
import io
import math
import os
import re
import sqlite3
import uuid
from datetime import date, datetime, timedelta
from functools import wraps
from flask import Flask, Response, render_template, request, redirect, url_for, session, flash, jsonify
from flask_wtf.csrf import CSRFProtect
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from database import get_db, init_db
from services import (
    advance_cycle,
    build_alerts_and_summary,
    build_month_calendar,
    build_spending_intelligence,
    build_timeline,
    countdown_info,
    get_reminder_settings,
    monthly_cost,
    navigator_reply,
    parse_date,
    trial_countdown_info,
)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-me-in-production")
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
default_upload = "/tmp/subwatch_logos" if os.environ.get("VERCEL") else os.path.join(app.root_path, "static", "images", "logos")
app.config["UPLOAD_FOLDER"] = os.environ.get("UPLOAD_DIR", default_upload)
csrf = CSRFProtect(app)
CATEGORIES = ["Entertainment", "Music", "Productivity", "Cloud", "Education", "Fitness", "Gaming", "News", "Other"]
ALLOWED_LOGO_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
VALID_STATUSES = ("active", "paused", "cancelled")
SORT_OPTIONS = {
    "next_payment": "next_payment ASC",
    "price_asc": "price ASC",
    "price_desc": "price DESC",
    "name_asc": "LOWER(name) ASC",
    "name_desc": "LOWER(name) DESC",
}
init_db()

def login_required(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if "user_id" not in session:
            flash("Log in to continue.", "error")
            return redirect(url_for("login"))
        return f(*a, **kw)
    return wrapper

def roll_forward(db, uid):
    """Move past renewal dates for auto-renewing active subscriptions to the next upcoming one."""
    today = date.today()
    for s in db.execute(
        "SELECT * FROM subscriptions WHERE user_id=? AND status='active' AND auto_renew=1", (uid,)
    ).fetchall():
        d = datetime.strptime(s["next_payment"], "%Y-%m-%d").date()
        if d >= today:
            continue
        while d < today:
            d = advance_cycle(d, s["cycle"])
        db.execute("UPDATE subscriptions SET next_payment=? WHERE id=?", (d.isoformat(), s["id"]))


@app.context_processor
def inject_alert_count():
    if "user_id" not in session:
        return {"nav_alert_count": 0}
    uid = session["user_id"]
    with get_db() as db:
        roll_forward(db, uid)
        subs = db.execute("SELECT * FROM subscriptions WHERE user_id=?", (uid,)).fetchall()
        settings = get_reminder_settings(db, uid)
    alerts = build_alerts_and_summary(subs, settings, date.today())
    return {"nav_alert_count": alerts["total_alerts"]}

def user_categories(uid):
    """Return default categories merged with the user's custom categories."""
    with get_db() as db:
        rows = db.execute("SELECT name FROM custom_categories WHERE user_id=? ORDER BY LOWER(name)", (uid,)).fetchall()
    merged = list(CATEGORIES)
    seen = {c.lower() for c in merged}
    for r in rows:
        if r["name"].lower() not in seen:
            merged.append(r["name"])
            seen.add(r["name"].lower())
    return merged

def user_subs(uid, active_only=False):
    with get_db() as db:
        roll_forward(db, uid)
        sql = "SELECT * FROM subscriptions WHERE user_id=?"
        if active_only:
            sql += " AND status='active'"
        sql += " ORDER BY next_payment"
        return db.execute(sql, (uid,)).fetchall()

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name, email = request.form["name"].strip(), request.form["email"].strip().lower()
        pw = request.form["password"]
        if not name or not email or len(pw) < 6:
            flash("Enter your name, an email, and a password of at least 6 characters.", "error")
        else:
            try:
                with get_db() as db:
                    db.execute("INSERT INTO users(name,email,password_hash) VALUES(?,?,?)",
                               (name, email, generate_password_hash(pw)))
                flash("Account created. Log in to start tracking.", "ok")
                return redirect(url_for("login"))
            except sqlite3.IntegrityError:
                flash("That email already has an account.", "error")
    return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        with get_db() as db:
            u = db.execute("SELECT * FROM users WHERE email=?", (request.form["email"].strip().lower(),)).fetchone()
        if u and check_password_hash(u["password_hash"], request.form["password"]):
            session.clear()
            session["user_id"], session["name"] = u["id"], u["name"]
            return redirect(url_for("dashboard"))
        flash("Email or password is incorrect.", "error")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))

def _reset_serializer():
    return URLSafeTimedSerializer(app.secret_key, salt="password-reset")

@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    reset_url = None
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        if not email:
            flash("Enter your account email address.", "error")
        else:
            with get_db() as db:
                u = db.execute("SELECT id, email FROM users WHERE email=?", (email,)).fetchone()
            if u:
                token = _reset_serializer().dumps(u["email"])
                reset_url = url_for("reset_password", token=token, _external=True)
            flash("If an account with that email exists, a password reset link is ready below.", "ok")
    return render_template("forgot_password.html", reset_url=reset_url)

@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    try:
        email = _reset_serializer().loads(token, max_age=900)
    except (SignatureExpired, BadSignature):
        flash("That password reset link is invalid or has expired.", "error")
        return redirect(url_for("forgot_password"))

    if request.method == "POST":
        pw = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        if len(pw) < 6:
            flash("Password must be at least 6 characters.", "error")
        elif pw != confirm:
            flash("Passwords do not match.", "error")
        else:
            with get_db() as db:
                cur = db.execute("UPDATE users SET password_hash=? WHERE email=?",
                                 (generate_password_hash(pw), email))
            if cur.rowcount == 0:
                flash("Account not found.", "error")
                return redirect(url_for("forgot_password"))
            flash("Password updated. Log in with your new password.", "ok")
            return redirect(url_for("login"))
    return render_template("reset_password.html")

@app.route("/dashboard")
@login_required
def dashboard():
    uid = session["user_id"]
    today = date.today()
    with get_db() as db:
        roll_forward(db, uid)
        all_subs = db.execute("SELECT * FROM subscriptions WHERE user_id=? ORDER BY next_payment", (uid,)).fetchall()
        recent_subs = db.execute("SELECT * FROM subscriptions WHERE user_id=? ORDER BY id DESC LIMIT 4", (uid,)).fetchall()
        payments = db.execute("SELECT * FROM payment_history WHERE user_id=?", (uid,)).fetchall()
        settings = get_reminder_settings(db, uid)
    active_subs = [s for s in all_subs if s["status"] == "active"]
    monthly = sum(monthly_cost(s) for s in active_subs)
    alerts = build_alerts_and_summary(all_subs, settings, today)
    intel = build_spending_intelligence(all_subs, payments, today, budget=settings.get("monthly_budget"))
    upcoming = []
    for s in active_subs:
        d = datetime.strptime(s["next_payment"], "%Y-%m-%d").date()
        days = (d - today).days
        if days <= 30:
            upcoming.append({
                "sub": s,
                "days": days,
                "countdown": countdown_info(days),
                "trial": trial_countdown_info(s, today),
            })
    return render_template(
        "dashboard.html",
        count=len(active_subs),
        monthly=monthly,
        yearly=monthly * 12,
        upcoming=upcoming,
        recent_subs=recent_subs,
        alerts=alerts,
        settings=settings,
        intel=intel,
        next_renewal=upcoming[0] if upcoming else None,
    )

@app.route("/categories/add", methods=["POST"])
@login_required
def add_category():
    name = request.form.get("name", "").strip()
    if not name or len(name) > 40:
        flash("Enter a category name (1–40 characters).", "error")
    elif name.lower() in {c.lower() for c in CATEGORIES}:
        flash("That category already exists.", "error")
    else:
        try:
            with get_db() as db:
                db.execute("INSERT INTO custom_categories(user_id, name) VALUES(?,?)",
                           (session["user_id"], name))
            flash(f"Category '{name}' added.", "ok")
        except sqlite3.IntegrityError:
            flash("That custom category already exists.", "error")
    return redirect(url_for("subscriptions"))

@app.route("/subscriptions")
@login_required
def subscriptions():
    uid = session["user_id"]
    cats = user_categories(uid)
    q = request.args.get("q", "").strip()
    cat = request.args.get("category", "").strip()
    cycle = request.args.get("cycle", "").strip()
    status = request.args.get("status", "").strip()
    min_p = request.args.get("min_price", "").strip()
    max_p = request.args.get("max_price", "").strip()
    sort = request.args.get("sort", "next_payment").strip()
    order_by = SORT_OPTIONS.get(sort, SORT_OPTIONS["next_payment"])

    clauses = ["user_id=?"]
    params = [uid]
    if q:
        clauses.append("LOWER(name) LIKE ?")
        params.append(f"%{q.lower()}%")
    if cat:
        clauses.append("category=?")
        params.append(cat)
    if cycle in ("monthly", "yearly"):
        clauses.append("cycle=?")
        params.append(cycle)
    if status in VALID_STATUSES:
        clauses.append("status=?")
        params.append(status)
    for raw, op in ((min_p, ">="), (max_p, "<=")):
        if raw:
            try:
                clauses.append(f"price {op} ?")
                params.append(float(raw))
            except ValueError:
                pass

    with get_db() as db:
        roll_forward(db, uid)
        subs = db.execute(
            f"SELECT * FROM subscriptions WHERE {' AND '.join(clauses)} ORDER BY {order_by}",
            params,
        ).fetchall()

    today = date.today()
    rows = []
    for s in subs:
        days = (datetime.strptime(s["next_payment"], "%Y-%m-%d").date() - today).days
        rows.append({
            "s": s,
            "days": days,
            "countdown": countdown_info(days),
            "trial": trial_countdown_info(s, today),
            "monthly": monthly_cost(s),
        })
    filters = {"q": q, "category": cat, "cycle": cycle, "status": status,
               "min_price": min_p, "max_price": max_p, "sort": sort}
    return render_template("subscriptions.html", rows=rows, categories=cats, edit=None, filters=filters)

def _looks_like_card_number(text):
    """Return True if text appears to contain a 13-19 digit payment card number."""
    digits = re.sub(r"[\s-]", "", text)
    return bool(re.fullmatch(r"\d{13,19}", digits))

def _save_logo(file_storage):
    """Validate and save an uploaded logo image; return (filename, error)."""
    if not file_storage or not file_storage.filename:
        return "", None
    safe_name = secure_filename(file_storage.filename)
    _, ext = os.path.splitext(safe_name.lower())
    if ext not in ALLOWED_LOGO_EXTS:
        return None, "Logo must be a PNG, JPG, WEBP, or GIF image."
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    filename = f"{uuid.uuid4().hex}{ext}"
    file_storage.save(os.path.join(app.config["UPLOAD_FOLDER"], filename))
    return filename, None

def _parse_sub_form(form, categories):
    """Validate and normalize subscription form fields; return (data, error)."""
    name = form.get("name", "").strip()
    if not name:
        return None, "Subscription name cannot be blank."
    category = form.get("category", "")
    if category not in categories:
        return None, "Choose a valid category."
    cycle = form.get("cycle", "")
    if cycle not in ("monthly", "yearly"):
        return None, "Choose a valid billing cycle."
    try:
        price = float(form["price"])
        if not math.isfinite(price) or price < 0:
            return None, "Price must be 0 or greater."
    except (ValueError, KeyError, TypeError):
        return None, "Enter a valid price."
    next_payment = form.get("next_payment", "")
    try:
        datetime.strptime(next_payment, "%Y-%m-%d")
    except ValueError:
        return None, "Enter a valid next payment date."
    payment_method = form.get("payment_method", "").strip()
    if payment_method and _looks_like_card_number(payment_method):
        return None, "Enter a payment method nickname only — never store card numbers."
    is_trial = 1 if form.get("is_trial") in ("1", "on", "true", "yes") else 0
    trial_end = form.get("trial_end", "").strip()
    if trial_end:
        if not parse_date(trial_end):
            return None, "Enter a valid free trial end date."
    elif is_trial:
        trial_end = next_payment
    auto_renew = 1 if form.get("auto_renew") in ("1", "on", "true", "yes") else 0
    raw_rem = form.get("reminder_days", "").strip()
    reminder_days = None
    if raw_rem:
        try:
            reminder_days = int(raw_rem)
            if reminder_days < 0 or reminder_days > 365:
                return None, "Reminder lead days must be between 0 and 365."
        except ValueError:
            return None, "Enter a valid number of reminder days."
    expires_on = form.get("expires_on", "").strip()
    if expires_on and not parse_date(expires_on):
        return None, "Enter a valid expiration date."
    is_essential = 1 if form.get("is_essential") in ("1", "on", "true", "yes") else 0
    return {
        "name": name,
        "category": category,
        "price": price,
        "cycle": cycle,
        "next_payment": next_payment,
        "payment_method": payment_method,
        "notes": form.get("notes", "").strip(),
        "is_trial": is_trial,
        "trial_end": trial_end,
        "auto_renew": auto_renew,
        "reminder_days": reminder_days,
        "expires_on": expires_on,
        "is_essential": is_essential,
    }, None

@app.route("/subscriptions/add", methods=["POST"])
@login_required
def add_sub():
    uid = session["user_id"]
    data, err = _parse_sub_form(request.form, user_categories(uid))
    if err:
        flash(err, "error")
        return redirect(url_for("subscriptions"))
    logo, logo_err = _save_logo(request.files.get("logo"))
    if logo_err:
        flash(logo_err, "error")
        return redirect(url_for("subscriptions"))
    with get_db() as db:
        db.execute(
            """INSERT INTO subscriptions(
                user_id,name,category,price,cycle,next_payment,notes,status,logo,payment_method,
                is_trial,trial_end,auto_renew,reminder_days,expires_on,is_essential
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (uid, data["name"], data["category"], data["price"], data["cycle"],
             data["next_payment"], data["notes"], "active", logo, data["payment_method"],
             data["is_trial"], data["trial_end"], data["auto_renew"], data["reminder_days"],
             data["expires_on"], data["is_essential"]),
        )
    flash("Subscription added.", "ok")
    return redirect(url_for("subscriptions"))

@app.route("/subscriptions/<int:sid>/edit", methods=["GET", "POST"])
@login_required
def edit_sub(sid):
    uid = session["user_id"]
    cats = user_categories(uid)
    with get_db() as db:
        s = db.execute("SELECT * FROM subscriptions WHERE id=? AND user_id=?", (sid, uid)).fetchone()
        if not s:
            flash("Subscription not found.", "error")
            return redirect(url_for("subscriptions"))
        if request.method == "POST":
            data, err = _parse_sub_form(request.form, cats)
            if err:
                flash(err, "error")
                return redirect(url_for("edit_sub", sid=sid))
            new_logo, logo_err = _save_logo(request.files.get("logo"))
            if logo_err:
                flash(logo_err, "error")
                return redirect(url_for("edit_sub", sid=sid))
            logo_to_save = new_logo or s["logo"]
            if data["price"] != s["price"]:
                db.execute(
                    "INSERT INTO price_history(subscription_id,user_id,old_price,new_price,changed_on) VALUES(?,?,?,?,?)",
                    (sid, uid, s["price"], data["price"], date.today().isoformat()),
                )
            db.execute(
                """UPDATE subscriptions SET name=?,category=?,price=?,cycle=?,next_payment=?,
                notes=?,logo=?,payment_method=?,is_trial=?,trial_end=?,auto_renew=?,
                reminder_days=?,expires_on=?,is_essential=? WHERE id=?""",
                (data["name"], data["category"], data["price"], data["cycle"],
                 data["next_payment"], data["notes"], logo_to_save, data["payment_method"],
                 data["is_trial"], data["trial_end"], data["auto_renew"],
                 data["reminder_days"], data["expires_on"], data["is_essential"], sid),
            )
            flash("Changes saved.", "ok")
            return redirect(url_for("subscriptions"))
    return render_template("subscriptions.html", rows=None, categories=cats, edit=s, filters={})

@app.route("/subscriptions/<int:sid>/status", methods=["POST"])
@login_required
def set_sub_status(sid):
    new_status = request.form.get("status", "").strip()
    if new_status not in VALID_STATUSES:
        flash("Invalid subscription status.", "error")
        return redirect(url_for("subscriptions"))
    with get_db() as db:
        cur = db.execute("UPDATE subscriptions SET status=? WHERE id=? AND user_id=?",
                         (new_status, sid, session["user_id"]))
    if cur.rowcount == 0:
        flash("Subscription not found.", "error")
    else:
        labels = {"active": "Subscription resumed.", "paused": "Subscription paused.", "cancelled": "Subscription marked as cancelled."}
        flash(labels[new_status], "ok")
    return redirect(url_for("subscriptions"))

@app.route("/subscriptions/<int:sid>/payments", methods=["GET", "POST"])
@login_required
def sub_payments(sid):
    uid = session["user_id"]
    with get_db() as db:
        s = db.execute("SELECT * FROM subscriptions WHERE id=? AND user_id=?", (sid, uid)).fetchone()
        if not s:
            flash("Subscription not found.", "error")
            return redirect(url_for("subscriptions"))
        if request.method == "POST":
            try:
                amount = float(request.form["amount"])
                if not math.isfinite(amount) or amount < 0:
                    raise ValueError
                paid_on = request.form.get("paid_on", "")
                datetime.strptime(paid_on, "%Y-%m-%d")
            except (ValueError, KeyError, TypeError):
                flash("Enter a valid payment amount and date.", "error")
                return redirect(url_for("sub_payments", sid=sid))
            method = request.form.get("payment_method", "").strip()
            if method and _looks_like_card_number(method):
                flash("Enter a payment method nickname only — never store card numbers.", "error")
                return redirect(url_for("sub_payments", sid=sid))
            notes = request.form.get("notes", "").strip()
            db.execute(
                "INSERT INTO payment_history(subscription_id,user_id,amount,paid_on,payment_method,notes) VALUES(?,?,?,?,?,?)",
                (sid, uid, amount, paid_on, method, notes),
            )
            flash("Payment recorded.", "ok")
            return redirect(url_for("sub_payments", sid=sid))
        payments = db.execute(
            "SELECT * FROM payment_history WHERE subscription_id=? AND user_id=? ORDER BY paid_on DESC, id DESC",
            (sid, uid),
        ).fetchall()
    return render_template("payments.html", sub=s, payments=payments, today=date.today().isoformat())

@app.route("/subscriptions/<int:sid>/delete", methods=["POST"])
@login_required
def delete_sub(sid):
    with get_db() as db:
        db.execute("DELETE FROM subscriptions WHERE id=? AND user_id=?", (sid, session["user_id"]))
    flash("Subscription deleted.", "ok")
    return redirect(url_for("subscriptions"))

@app.route("/subscriptions/<int:sid>/mark-paid", methods=["POST"])
@login_required
def mark_sub_paid(sid):
    uid = session["user_id"]
    today = date.today()
    with get_db() as db:
        s = db.execute("SELECT * FROM subscriptions WHERE id=? AND user_id=?", (sid, uid)).fetchone()
        if not s:
            flash("Subscription not found.", "error")
            return redirect(url_for("subscriptions"))
        db.execute(
            "INSERT INTO payment_history(subscription_id,user_id,amount,paid_on,payment_method,notes) VALUES(?,?,?,?,?,?)",
            (sid, uid, s["price"], today.isoformat(), s["payment_method"], "Renewal paid"),
        )
        d = parse_date(s["next_payment"]) or today
        d = advance_cycle(d, s["cycle"])
        while d < today:
            d = advance_cycle(d, s["cycle"])
        db.execute(
            "UPDATE subscriptions SET next_payment=?, is_trial=0 WHERE id=?",
            (d.isoformat(), sid),
        )
    flash(f"Recorded payment for {s['name']}. Next renewal: {d.isoformat()}.", "ok")
    return redirect(request.referrer or url_for("subscriptions"))

@app.route("/calendar")
@login_required
def calendar_view():
    uid = session["user_id"]
    today = date.today()
    raw_month = request.args.get("month", "").strip()
    year, month = today.year, today.month
    if re.fullmatch(r"\d{4}-\d{2}", raw_month):
        try:
            y, m = map(int, raw_month.split("-"))
            if 1 <= m <= 12:
                year, month = y, m
        except ValueError:
            pass
    with get_db() as db:
        roll_forward(db, uid)
        subs = db.execute("SELECT * FROM subscriptions WHERE user_id=? ORDER BY next_payment", (uid,)).fetchall()
    cal = build_month_calendar(subs, year, month, today)
    return render_template("calendar.html", cal=cal)

@app.route("/timeline")
@login_required
def timeline_view():
    uid = session["user_id"]
    today = date.today()
    with get_db() as db:
        roll_forward(db, uid)
        subs = db.execute("SELECT * FROM subscriptions WHERE user_id=? ORDER BY next_payment", (uid,)).fetchall()
        payments = db.execute(
            """SELECT p.*, s.name AS sub_name FROM payment_history p
               JOIN subscriptions s ON s.id = p.subscription_id
               WHERE p.user_id=? ORDER BY p.paid_on DESC, p.id DESC LIMIT 50""",
            (uid,),
        ).fetchall()
    tl = build_timeline(subs, payments, today, horizon_days=60)
    return render_template("timeline.html", timeline=tl, today=today.isoformat())

@app.route("/notifications")
@login_required
def notifications():
    uid = session["user_id"]
    today = date.today()
    with get_db() as db:
        roll_forward(db, uid)
        subs = db.execute("SELECT * FROM subscriptions WHERE user_id=? ORDER BY next_payment", (uid,)).fetchall()
        settings = get_reminder_settings(db, uid)
    alerts = build_alerts_and_summary(subs, settings, today)
    return render_template("notifications.html", alerts=alerts, settings=settings)


@app.route("/reminders", methods=["GET", "POST"])
@login_required
def reminders():
    uid = session["user_id"]
    if request.method == "POST":
        try:
            renewal_days = int(request.form.get("renewal_days_before", 7))
            trial_days = int(request.form.get("trial_days_before", 3))
            if not (0 <= renewal_days <= 365 and 0 <= trial_days <= 90):
                raise ValueError
        except ValueError:
            flash("Enter valid reminder lead days (0–365 for renewals, 0–90 for trials).", "error")
            return redirect(url_for("reminders"))
        weekly_enabled = 1 if request.form.get("weekly_summary_enabled") in ("1", "on", "true") else 0
        overdue_enabled = 1 if request.form.get("overdue_alerts_enabled") in ("1", "on", "true") else 0
        with get_db() as db:
            db.execute(
                """INSERT INTO reminder_settings(user_id, renewal_days_before, trial_days_before, weekly_summary_enabled, overdue_alerts_enabled)
                   VALUES(?,?,?,?,?)
                   ON CONFLICT(user_id) DO UPDATE SET
                     renewal_days_before=excluded.renewal_days_before,
                     trial_days_before=excluded.trial_days_before,
                     weekly_summary_enabled=excluded.weekly_summary_enabled,
                     overdue_alerts_enabled=excluded.overdue_alerts_enabled""",
                (uid, renewal_days, trial_days, weekly_enabled, overdue_enabled),
            )
        flash("Reminder settings saved.", "ok")
        return redirect(url_for("reminders"))

    with get_db() as db:
        settings = get_reminder_settings(db, uid)
    return render_template("reminders.html", settings=settings)

@app.route("/analytics")
@login_required
def analytics():
    return render_template("analytics.html")

@app.route("/api/analytics")
@login_required
def api_analytics():
    uid = session["user_id"]
    with get_db() as db:
        roll_forward(db, uid)
        all_subs = db.execute("SELECT * FROM subscriptions WHERE user_id=? ORDER BY next_payment", (uid,)).fetchall()
        payments = db.execute("SELECT * FROM payment_history WHERE user_id=?", (uid,)).fetchall()
        price_changes = db.execute(
            """SELECT ph.*, s.name AS sub_name FROM price_history ph
               JOIN subscriptions s ON s.id = ph.subscription_id
               WHERE ph.user_id=? ORDER BY ph.changed_on DESC, ph.id DESC""",
            (uid,),
        ).fetchall()
        settings = get_reminder_settings(db, uid)
    subs = [s for s in all_subs if s["status"] == "active"]
    cats, top = {}, []
    for s in subs:
        m = monthly_cost(s)
        cats[s["category"]] = cats.get(s["category"], 0) + m
        top.append({"name": s["name"], "monthly": round(m, 2)})
    top.sort(key=lambda x: -x["monthly"])
    # 6-month projection of spend by payment month
    today = date.today().replace(day=1)
    months = []
    for i in range(6):
        m = today.month - 1 + i
        months.append((today.year + m // 12, m % 12 + 1))
    totals = [0.0] * 6
    for s in subs:
        d = datetime.strptime(s["next_payment"], "%Y-%m-%d").date()
        for i, (y, mo) in enumerate(months):
            if (s["cycle"] == "monthly" and (y, mo) >= (d.year, d.month)) or (s["cycle"] == "yearly" and (d.year, d.month) == (y, mo)):
                totals[i] += s["price"]
    intelligence = build_spending_intelligence(
        all_subs, payments, date.today(), price_changes=price_changes, budget=settings.get("monthly_budget")
    )
    return jsonify(categories={k: round(v, 2) for k, v in cats.items()}, top=top[:8],
                   months=[date(y, m, 1).strftime("%b %Y") for y, m in months],
                   totals=[round(t, 2) for t in totals],
                   intelligence=intelligence)


@app.route("/api/navigator", methods=["POST"])
def api_navigator():
    payload = request.get_json(silent=True) or {}
    query = payload.get("query", "")
    logged_in = "user_id" in session
    summary = {}
    if logged_in:
        uid = session["user_id"]
        today = date.today()
        with get_db() as db:
            subs = db.execute("SELECT * FROM subscriptions WHERE user_id=?", (uid,)).fetchall()
            payments = db.execute("SELECT * FROM payment_history WHERE user_id=?", (uid,)).fetchall()
            settings = get_reminder_settings(db, uid)
        alerts = build_alerts_and_summary(subs, settings, today)
        intel = build_spending_intelligence(subs, payments, today)
        summary = {
            "monthly_total": intel["monthly_total"],
            "top_category": intel["top_category"],
            "overdue_count": len(alerts["overdue_items"]),
        }
    return jsonify(navigator_reply(query, logged_in=logged_in, summary=summary))


@app.route("/api/notifications")
@login_required
def api_notifications():
    uid = session["user_id"]
    today = date.today()
    with get_db() as db:
        roll_forward(db, uid)
        subs = db.execute("SELECT * FROM subscriptions WHERE user_id=?", (uid,)).fetchall()
        settings = get_reminder_settings(db, uid)
    alerts = build_alerts_and_summary(subs, settings, today)
    items = []
    if alerts.get("budget_alert"):
        ba = alerts["budget_alert"]
        items.append({"kind": "overdue", "badge": "Budget", "name": "Monthly Budget Exceeded", "detail": f"₹{ba['monthly']:.2f} / ₹{ba['budget']:.2f} (over by ₹{ba['over']:.2f})"})
    for x in alerts["overdue_alerts"]:
        items.append({"kind": "overdue", "badge": "Overdue", "name": x["sub"]["name"], "detail": f"{x['countdown']['label']} · ₹{x['sub']['price']:.2f}"})
    for x in alerts["trial_warnings"]:
        items.append({"kind": "trial", "badge": "Trial", "name": x["sub"]["name"], "detail": f"{x['trial']['label']} · ends {x['trial']['date']}"})
    for x in alerts["expiring_notifications"]:
        items.append({"kind": "expiring", "badge": "Expiring", "name": x["sub"]["name"], "detail": f"{x['reason']} ({x['date']})"})
    for x in alerts["renewal_reminders"]:
        items.append({"kind": "upcoming", "badge": "Renewal", "name": x["sub"]["name"], "detail": f"{x['countdown']['label']} · ₹{x['sub']['price']:.2f}"})
    return jsonify(count=len(items), items=items)


@app.route("/savings", methods=["GET", "POST"])
@login_required
def savings():
    uid = session["user_id"]
    if request.method == "POST":
        raw_budget = request.form.get("monthly_budget", "").strip()
        budget_val = None
        if raw_budget:
            try:
                budget_val = float(raw_budget)
                if not math.isfinite(budget_val) or budget_val <= 0:
                    raise ValueError
            except ValueError:
                flash("Enter a valid monthly budget greater than 0, or leave blank to clear.", "error")
                return redirect(url_for("savings"))
        with get_db() as db:
            db.execute(
                """INSERT INTO reminder_settings(user_id, monthly_budget) VALUES(?,?)
                   ON CONFLICT(user_id) DO UPDATE SET monthly_budget=excluded.monthly_budget""",
                (uid, budget_val),
            )
        flash("Monthly budget updated." if budget_val else "Monthly budget cleared.", "ok")
        return redirect(url_for("savings"))

    with get_db() as db:
        roll_forward(db, uid)
        all_subs = db.execute("SELECT * FROM subscriptions WHERE user_id=? ORDER BY price DESC", (uid,)).fetchall()
        settings = get_reminder_settings(db, uid)
    active_subs = [
        {"sub": s, "monthly": round(monthly_cost(s), 2)}
        for s in all_subs if s["status"] == "active"
    ]
    active_subs.sort(key=lambda x: -x["monthly"])
    monthly_total = round(sum(x["monthly"] for x in active_subs), 2)
    paused_savings = round(sum(monthly_cost(s) for s in all_subs if s["status"] in ("paused", "cancelled")), 2)
    budget = settings.get("monthly_budget")
    return render_template(
        "savings.html",
        active_subs=active_subs,
        monthly_total=monthly_total,
        yearly_total=round(monthly_total * 12, 2),
        paused_savings=paused_savings,
        budget=budget,
    )


@app.route("/savings/apply", methods=["POST"])
@login_required
def apply_savings():
    uid = session["user_id"]
    raw_ids = request.form.getlist("sub_ids")
    ids = []
    for x in raw_ids:
        try:
            ids.append(int(x))
        except ValueError:
            pass
    if not ids:
        flash("Select at least one subscription to pause.", "error")
        return redirect(url_for("savings"))
    placeholders = ",".join("?" for _ in ids)
    with get_db() as db:
        rows = db.execute(
            f"SELECT id, price, cycle FROM subscriptions WHERE user_id=? AND status='active' AND id IN ({placeholders})",
            [uid, *ids],
        ).fetchall()
        if rows:
            db.execute(
                f"UPDATE subscriptions SET status='paused' WHERE user_id=? AND id IN ({placeholders})",
                [uid, *ids],
            )
    saved = sum(monthly_cost(r) for r in rows)
    flash(f"Paused {len(rows)} subscription(s), saving ₹{saved:.2f}/month.", "ok")
    return redirect(url_for("savings"))


@app.route("/help")
@login_required
def help_page():
    return render_template("help.html")


@app.route("/export/subscriptions.csv")
@login_required
def export_subscriptions_csv():
    uid = session["user_id"]
    with get_db() as db:
        subs = db.execute("SELECT * FROM subscriptions WHERE user_id=? ORDER BY next_payment", (uid,)).fetchall()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Name", "Category", "Price", "Cycle", "Monthly Cost", "Next Payment", "Status", "Payment Method", "Free Trial", "Trial End", "Notes"])
    for s in subs:
        writer.writerow([
            s["name"], s["category"], f"{s['price']:.2f}", s["cycle"], f"{monthly_cost(s):.2f}",
            s["next_payment"], s["status"], s["payment_method"], "Yes" if s["is_trial"] else "No",
            s["trial_end"], s["notes"],
        ])
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=subwatch-subscriptions.csv"},
    )

if __name__ == "__main__":
    app.run(debug=True)
