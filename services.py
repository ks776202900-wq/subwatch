import calendar
import re
from datetime import date, datetime, timedelta


def parse_date(value: str):
    """Parse a YYYY-MM-DD string into a date, or return None if invalid/blank."""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def advance_cycle(d: date, cycle: str) -> date:
    """Return `d` advanced by one billing cycle (monthly or yearly)."""
    m = d.month + (1 if cycle == "monthly" else 12)
    y, mo = d.year + (m - 1) // 12, (m - 1) % 12 + 1
    day = d.day
    while True:
        try:
            return date(y, mo, day)
        except ValueError:
            day -= 1


def monthly_cost(row) -> float:
    return row["price"] if row["cycle"] == "monthly" else row["price"] / 12


def countdown_info(days: int) -> dict:
    """Return countdown label and visual state for a renewal day offset."""
    if days < 0:
        overdue = abs(days)
        unit = "day" if overdue == 1 else "days"
        return {"days": days, "label": f"Overdue by {overdue} {unit}", "state": "overdue"}
    if days == 0:
        return {"days": 0, "label": "Renews today", "state": "today"}
    if days == 1:
        return {"days": 1, "label": "Renews tomorrow", "state": "soon"}
    if days <= 7:
        return {"days": days, "label": f"Renews in {days} days", "state": "soon"}
    return {"days": days, "label": f"Renews in {days} days", "state": "upcoming"}


def trial_countdown_info(sub, today: date):
    """Return trial countdown metadata if `sub` is a free trial with a valid end date."""
    if not sub["is_trial"]:
        return None
    trial_date = parse_date(sub["trial_end"])
    if not trial_date:
        return None
    days = (trial_date - today).days
    if days < 0:
        ago = abs(days)
        label = f"Trial expired {ago}d ago"
        state = "expired"
    elif days == 0:
        label = "Trial ends today"
        state = "warning"
    elif days == 1:
        label = "Trial ends tomorrow"
        state = "warning"
    else:
        label = f"Trial: {days} days left"
        state = "trial"
    return {"days": days, "date": sub["trial_end"], "label": label, "state": state}


def get_reminder_settings(db, uid: int) -> dict:
    """Fetch user's custom reminder settings, falling back to sensible defaults."""
    row = db.execute("SELECT * FROM reminder_settings WHERE user_id=?", (uid,)).fetchone()
    if not row:
        return {
            "renewal_days_before": 7,
            "trial_days_before": 3,
            "weekly_summary_enabled": 1,
            "overdue_alerts_enabled": 1,
        }
    return dict(row)


def build_alerts_and_summary(subs, settings: dict, today: date) -> dict:
    """Compute overdue items, renewal reminders, trial warnings, expiring notices, and weekly summary."""
    overdue_items = []
    renewal_reminders = []
    trial_warnings = []
    expiring_notifications = []
    weekly_items = []

    default_lead = int(settings.get("renewal_days_before", 7))
    trial_lead = int(settings.get("trial_days_before", 3))

    for s in subs:
        d = parse_date(s["next_payment"])
        days = (d - today).days if d else None

        if s["status"] == "active" and days is not None:
            cd = countdown_info(days)
            if days < 0:
                overdue_items.append({"sub": s, "days": days, "overdue_days": abs(days), "countdown": cd})
            else:
                lead = s["reminder_days"] if s["reminder_days"] is not None else default_lead
                if days <= lead:
                    renewal_reminders.append({"sub": s, "days": days, "lead": lead, "countdown": cd})
                if days <= 7:
                    weekly_items.append({"sub": s, "days": days, "countdown": cd})

            tinfo = trial_countdown_info(s, today)
            if tinfo and -3 <= tinfo["days"] <= trial_lead:
                trial_warnings.append({"sub": s, "trial": tinfo})

        # Expiring subscription notifications: explicit expires_on or cancelled sub with remaining access
        exp_date = parse_date(s["expires_on"]) if "expires_on" in s.keys() else None
        if exp_date:
            exp_days = (exp_date - today).days
            lead = s["reminder_days"] if s["reminder_days"] is not None else default_lead
            if 0 <= exp_days <= lead:
                expiring_notifications.append({
                    "sub": s,
                    "days": exp_days,
                    "date": exp_date.isoformat(),
                    "reason": "Subscription expires",
                })
        elif s["status"] == "cancelled" and days is not None and 0 <= days <= default_lead:
            expiring_notifications.append({
                "sub": s,
                "days": days,
                "date": s["next_payment"],
                "reason": "Cancelled access ends",
            })

    overdue_alerts = overdue_items if settings.get("overdue_alerts_enabled", 1) else []
    weekly_total = round(sum(item["sub"]["price"] for item in weekly_items), 2)
    total_alerts = len(overdue_alerts) + len(renewal_reminders) + len(trial_warnings) + len(expiring_notifications)

    return {
        "overdue_items": overdue_items,
        "overdue_alerts": overdue_alerts,
        "renewal_reminders": renewal_reminders,
        "trial_warnings": trial_warnings,
        "expiring_notifications": expiring_notifications,
        "weekly_summary": {
            "enabled": bool(settings.get("weekly_summary_enabled", 1)),
            "items": weekly_items,
            "count": len(weekly_items),
            "total": weekly_total,
        },
        "total_alerts": total_alerts,
    }


def _occurrences_in_month(start_date: date, cycle: str, year: int, month: int):
    """Yield all renewal dates for a subscription starting at `start_date` that fall in (year, month)."""
    month_start = date(year, month, 1)
    last_day = calendar.monthrange(year, month)[1]
    month_end = date(year, month, last_day)

    if start_date > month_end:
        return []

    cur = start_date
    # Fast-forward if start_date is well before month_start
    guard = 0
    while cur < month_start and guard < 600:
        cur = advance_cycle(cur, cycle)
        guard += 1

    dates = []
    while month_start <= cur <= month_end and guard < 600:
        dates.append(cur)
        cur = advance_cycle(cur, cycle)
        guard += 1
    return dates


def build_month_calendar(subs, year: int, month: int, today: date) -> dict:
    """Build a monthly calendar grid and event list for active renewals, trials, and expirations."""
    cal = calendar.Calendar(firstweekday=0)
    month_weeks = cal.monthdatescalendar(year, month)

    events_by_day = {}
    all_events = []
    month_total = 0.0

    def add_event(day_date: date, kind: str, sub, label: str, amount=None):
        iso = day_date.isoformat()
        ev = {
            "date": iso,
            "day": day_date.day,
            "kind": kind,
            "sub": sub,
            "label": label,
            "amount": amount,
        }
        events_by_day.setdefault(iso, []).append(ev)
        all_events.append(ev)

    for s in subs:
        if s["status"] == "active":
            np_date = parse_date(s["next_payment"])
            if np_date:
                if np_date < today and np_date.year == year and np_date.month == month and not s["auto_renew"]:
                    add_event(np_date, "overdue", s, f"{s['name']} (Overdue)", s["price"])
                for occ in _occurrences_in_month(np_date, s["cycle"], year, month):
                    if occ < today and not s["auto_renew"]:
                        continue
                    add_event(occ, "renewal", s, s["name"], s["price"])
                    month_total += s["price"]

            if s["is_trial"]:
                td = parse_date(s["trial_end"])
                if td and td.year == year and td.month == month:
                    add_event(td, "trial", s, f"{s['name']} trial ends", 0.0)

        exp_d = parse_date(s["expires_on"]) if "expires_on" in s.keys() else None
        if exp_d and exp_d.year == year and exp_d.month == month:
            add_event(exp_d, "expiring", s, f"{s['name']} expires", None)

    weeks = []
    for week in month_weeks:
        row = []
        for d in week:
            iso = d.isoformat()
            row.append({
                "date": iso,
                "day": d.day,
                "in_month": d.month == month,
                "is_today": d == today,
                "events": events_by_day.get(iso, []),
            })
        weeks.append(row)

    all_events.sort(key=lambda e: (e["date"], e["sub"]["name"].lower()))

    prev_m = date(year, month, 1) - timedelta(days=1)
    next_m = date(year, month, calendar.monthrange(year, month)[1]) + timedelta(days=1)

    return {
        "year": year,
        "month": month,
        "month_name": date(year, month, 1).strftime("%B %Y"),
        "prev_month": prev_m.strftime("%Y-%m"),
        "next_month": next_m.strftime("%Y-%m"),
        "weeks": weeks,
        "events": all_events,
        "month_total": round(month_total, 2),
    }


def build_timeline(subs, payments, today: date, horizon_days: int = 60) -> dict:
    """Build a renewal timeline combining past payments, overdue items, and upcoming renewals."""
    horizon = today + timedelta(days=horizon_days)
    past = []
    upcoming = []

    for p in payments:
        past.append({
            "date": p["paid_on"],
            "kind": "paid",
            "title": p["sub_name"],
            "subtitle": f"Paid ₹{p['amount']:.2f}" + (f" · {p['payment_method']}" if p["payment_method"] else ""),
            "amount": p["amount"],
            "sub_id": p["subscription_id"],
        })

    for s in subs:
        if s["status"] != "active":
            continue
        np_date = parse_date(s["next_payment"])
        if np_date:
            if np_date < today and not s["auto_renew"]:
                days = (np_date - today).days
                upcoming.append({
                    "date": np_date.isoformat(),
                    "kind": "overdue",
                    "title": s["name"],
                    "subtitle": f"Overdue by {abs(days)}d · ₹{s['price']:.2f}",
                    "amount": s["price"],
                    "sub_id": s["id"],
                })
            cur = np_date
            guard = 0
            while cur <= horizon and guard < 24:
                if cur >= today:
                    days = (cur - today).days
                    when = "Today" if days == 0 else ("Tomorrow" if days == 1 else f"In {days} days")
                    upcoming.append({
                        "date": cur.isoformat(),
                        "kind": "upcoming",
                        "title": s["name"],
                        "subtitle": f"{when} · ₹{s['price']:.2f} ({s['cycle']})",
                        "amount": s["price"],
                        "sub_id": s["id"],
                    })
                cur = advance_cycle(cur, s["cycle"])
                guard += 1

        if s["is_trial"]:
            td = parse_date(s["trial_end"])
            if td and today <= td <= horizon:
                days = (td - today).days
                when = "Today" if days == 0 else f"In {days}d"
                upcoming.append({
                    "date": td.isoformat(),
                    "kind": "trial",
                    "title": f"{s['name']} (Free Trial)",
                    "subtitle": f"Trial ends {when} · converts to ₹{s['price']:.2f}/{s['cycle']}",
                    "amount": 0.0,
                    "sub_id": s["id"],
                })

    past.sort(key=lambda x: x["date"], reverse=True)
    upcoming.sort(key=lambda x: (x["date"], x["title"].lower()))
    return {"upcoming": upcoming, "past": past}


def build_spending_intelligence(all_subs, payments, today: date) -> dict:
    """Compute spending intelligence metrics and actionable insights."""
    active = [s for s in all_subs if s["status"] == "active"]
    inactive = [s for s in all_subs if s["status"] in ("paused", "cancelled")]

    monthly_total = sum(monthly_cost(s) for s in active)
    yearly_total = monthly_total * 12
    avg_monthly = (monthly_total / len(active)) if active else 0.0
    paused_savings = sum(monthly_cost(s) for s in inactive)

    monthly_subs = [s for s in active if s["cycle"] == "monthly"]
    yearly_subs = [s for s in active if s["cycle"] == "yearly"]
    cycle_split = {
        "monthly_count": len(monthly_subs),
        "monthly_spend": round(sum(s["price"] for s in monthly_subs), 2),
        "yearly_count": len(yearly_subs),
        "yearly_spend": round(sum(s["price"] / 12 for s in yearly_subs), 2),
    }

    cats = {}
    for s in active:
        cats[s["category"]] = cats.get(s["category"], 0.0) + monthly_cost(s)

    top_category = None
    if cats and monthly_total > 0:
        top_cat_name = max(cats, key=cats.get)
        top_cat_amt = cats[top_cat_name]
        top_category = {
            "name": top_cat_name,
            "amount": round(top_cat_amt, 2),
            "pct": round((top_cat_amt / monthly_total) * 100, 1),
        }

    most_expensive = None
    if active:
        top_sub = max(active, key=monthly_cost)
        most_expensive = {
            "name": top_sub["name"],
            "monthly": round(monthly_cost(top_sub), 2),
            "price": round(top_sub["price"], 2),
            "cycle": top_sub["cycle"],
        }

    cutoff_30 = (today - timedelta(days=30)).isoformat()
    paid_last_30 = round(sum(p["amount"] for p in payments if p["paid_on"] >= cutoff_30), 2)
    paid_all_time = round(sum(p["amount"] for p in payments), 2)

    insights = []
    if top_category and top_category["pct"] >= 45:
        insights.append(
            f"{top_category['name']} accounts for {top_category['pct']}% of your monthly spend (₹{top_category['amount']:.2f}/mo)."
        )
    if cycle_split["monthly_count"] >= 2:
        insights.append(
            f"{cycle_split['monthly_count']} monthly plans cost ₹{cycle_split['monthly_spend']:.2f}/mo (₹{cycle_split['monthly_spend']*12:.2f}/yr). Switching eligible plans to annual billing often saves 15–20%."
        )
    active_trials = [s for s in active if s["is_trial"]]
    if active_trials:
        trial_conv = sum(monthly_cost(s) for s in active_trials)
        insights.append(
            f"You have {len(active_trials)} active free trial(s) that will add ₹{trial_conv:.2f}/mo if kept."
        )
    overdue = [s for s in active if not s["auto_renew"] and (parse_date(s["next_payment"]) or today) < today]
    if overdue:
        insights.append(
            f"{len(overdue)} active subscription(s) are overdue — mark them paid or pause unused ones."
        )
    if paused_savings > 0:
        insights.append(
            f"You are saving ₹{paused_savings:.2f}/mo from {len(inactive)} paused/cancelled subscription(s)."
        )
    if not insights and active:
        insights.append("Your spending is well balanced across categories with no overdue renewals.")

    return {
        "active_count": len(active),
        "paused_count": len([s for s in all_subs if s["status"] == "paused"]),
        "cancelled_count": len([s for s in all_subs if s["status"] == "cancelled"]),
        "monthly_total": round(monthly_total, 2),
        "yearly_total": round(yearly_total, 2),
        "avg_monthly": round(avg_monthly, 2),
        "paused_savings": round(paused_savings, 2),
        "cycle_split": cycle_split,
        "top_category": top_category,
        "most_expensive": most_expensive,
        "paid_last_30": paid_last_30,
        "paid_all_time": paid_all_time,
        "insights": insights,
    }


def _has_any(text: str, patterns) -> bool:
    """Return True if any whole-word or phrase regex pattern matches `text`."""
    return any(re.search(rf"\b{p}\b", text) for p in patterns)


def navigator_reply(query: str, logged_in: bool = False, summary: dict = None) -> dict:
    """Return a friendly, step-by-step guidance response from Zuno, the SubWatch AI Navigator."""
    q = (query or "").strip().lower()
    summary = summary or {}

    if not logged_in:
        if _has_any(q, ("sign up", "register", "account", "create", "start")):
            return {
                "message": "Yay, welcome to SubWatch! I'm Zuno, and I'd love to help you get started.",
                "steps": [
                    "Click 'Sign up' at the top right (or 'Start tracking free' on the home page).",
                    "Enter your name, email, and a password of at least 6 characters.",
                    "Log in and add your first subscription in under 30 seconds!",
                ],
                "actions": [{"label": "Create account", "url": "/register"}],
            }
        return {
            "message": "Hey friend! I'm Zuno, your SubWatch buddy. Log in or create a free account and I can guide you through tracking renewals, trials, and spending!",
            "steps": [
                "Click 'Log in' if you already have an account.",
                "Or click 'Sign up' to create one in seconds.",
            ],
            "actions": [{"label": "Log in", "url": "/login"}, {"label": "Sign up", "url": "/register"}],
        }

    if _has_any(q, ("trial", "trials", "free trial")):
        return {
            "message": "Smart move watching those free trials! Here's how we'll make sure you never get surprise-charged:",
            "steps": [
                "Open the Subscriptions page.",
                "Fill in the plan name, price after trial, and next payment date.",
                "Click 'Optional: Free trial, reminders...' and check 'Free trial', then set your 'Trial end date'.",
                "I'll show a live trial countdown and warn you before it converts!",
            ],
            "actions": [
                {"label": "Add a trial", "url": "/subscriptions"},
                {"label": "Trial warning settings", "url": "/reminders"},
            ],
        }

    if _has_any(q, ("overdue", "mark paid", "missed", "late")):
        overdue_n = summary.get("overdue_count", 0)
        note = f" You currently have {overdue_n} overdue item(s) waiting." if overdue_n else ""
        return {
            "message": f"No worries—let's get your payments caught up!{note}",
            "steps": [
                "Look for red 'Overdue' indicators on your Home Dashboard or Subscriptions table.",
                "Click 'Mark paid' next to the subscription once you've paid it.",
                "SubWatch will log it in your Payment History and automatically advance the next renewal date!",
            ],
            "actions": [
                {"label": "Check Reminders", "url": "/reminders"},
                {"label": "Go to Home", "url": "/dashboard"},
            ],
        }

    if _has_any(q, ("remind", "reminder", "reminders", "alert", "alerts", "notification", "notifications", "warn", "warning", "weekly", "setting", "settings")):
        return {
            "message": "Let's tune your reminders so I only nudge you when it matters to you:",
            "steps": [
                "Open the Reminders page from the three-line menu (top right).",
                "Set how many days before renewal or trial expiry you want to be warned.",
                "Toggle the Weekly Upcoming-Payment Summary or Overdue Alerts on or off, then hit 'Save reminder settings'.",
            ],
            "actions": [{"label": "Open Reminders", "url": "/reminders"}],
        }

    if _has_any(q, ("spend", "spending", "spent", "monthly spend", "yearly spend", "cost", "analytic", "analytics", "intelligence", "chart", "charts", "breakdown", "save", "saving", "cut", "budget", "expensive", "total", "which category", "top category")):
        monthly = summary.get("monthly_total", 0)
        top_cat = summary.get("top_category")
        parts = []
        if monthly:
            parts.append(f"Right now you're spending ₹{monthly:.2f}/month.")
        if top_cat:
            parts.append(f"Your top category is {top_cat['name']} ({top_cat['pct']}% at ₹{top_cat['amount']:.2f}/mo).")
        extra = (" " + " ".join(parts)) if parts else ""
        return {
            "message": f"Let's check your spending and category breakdown!{extra}",
            "steps": [
                "Open Analytics (Intelligence) from the top bar to see your 'Monthly cost by category' doughnut chart and 'Most expensive per month' bar chart.",
                "Review the 'Spending Intelligence Insights' card for category concentration and savings tips.",
                "You can also check the Spending Snapshot right on your Home Dashboard!",
            ],
            "actions": [
                {"label": "Open Analytics", "url": "/analytics"},
                {"label": "Go to Home", "url": "/dashboard"},
            ],
        }

    if _has_any(q, ("calendar", "schedule", "month view", "monthly calendar", "when", "date", "dates", "upcoming")):
        return {
            "message": "Want to see all your renewals laid out by date? The Calendar makes it super easy:",
            "steps": [
                "Open the Calendar page from the center navigation bar.",
                "Use ← Prev, Next →, or the month picker to jump to any month.",
                "Click any day cell to inspect what renews or expires on that exact date!",
            ],
            "actions": [{"label": "Open Calendar", "url": "/calendar"}],
        }

    if _has_any(q, ("timeline", "history", "past", "paid")):
        return {
            "message": "You can view both your past payments and your next 60 days of renewals in one place:",
            "steps": [
                "Open the three-line menu at the top right and click 'Timeline'.",
                "Check the left column for upcoming & overdue renewals, and the right column for past recorded payments.",
                "To log a custom past payment, click 'History' on any subscription.",
            ],
            "actions": [
                {"label": "Open Timeline", "url": "/timeline"},
                {"label": "Manage Subscriptions", "url": "/subscriptions"},
            ],
        }

    if _has_any(q, ("pause", "cancel", "delete", "edit", "remove", "change", "add category", "custom category", "logo")):
        return {
            "message": "Managing your existing plans takes just two clicks:",
            "steps": [
                "Go to the Subscriptions page.",
                "Use 'Edit' to update price, date, notes, or logo, or use 'Pause' / 'Cancel' / 'Delete' on any row.",
                "You can also add custom categories right above the filter bar!",
            ],
            "actions": [{"label": "Open Subscriptions", "url": "/subscriptions"}],
        }

    if _has_any(q, ("add", "new", "track", "create", "netflix", "spotify", "prime", "subscription", "subscriptions")):
        return {
            "message": "Awesome! Adding a subscription is super quick—let's do it together:",
            "steps": [
                "Go to the Subscriptions page.",
                "Enter the Name, Category, Price (₹), Billing cycle (Monthly/Yearly), and Next payment date.",
                "Optional: expand 'Optional: Free trial, reminders...' to add a trial end date, custom reminder, or logo.",
                "Click 'Add subscription' and it'll appear on your Dashboard and Calendar!",
            ],
            "actions": [{"label": "Add a subscription", "url": "/subscriptions"}],
        }

    return {
        "message": "Hey friend! I'm Zuno, your SubWatch buddy. Tell me what you'd like to do—for example, check your monthly spending, add a subscription, track a free trial, or set reminders!",
        "steps": [
            "Type what you want to do below (like 'Check my monthly spending by category').",
            "Or tap one of the quick suggestions above to jump right in!",
        ],
        "actions": [
            {"label": "Home", "url": "/dashboard"},
            {"label": "Subscriptions", "url": "/subscriptions"},
            {"label": "Analytics", "url": "/analytics"},
        ],
    }
