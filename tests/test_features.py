import os
import re
import shutil
import tempfile
import unittest
from datetime import date, timedelta

import app as subwatch_app
import database


def extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    if not match:
        raise AssertionError("CSRF token not found in HTML")
    return match.group(1)


class SubWatchFeaturesTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.orig_db_path = database.DB_PATH
        self.orig_upload_folder = subwatch_app.app.config["UPLOAD_FOLDER"]
        database.DB_PATH = os.path.join(self.tmp_dir, "subwatch.db")
        subwatch_app.app.config["UPLOAD_FOLDER"] = os.path.join(self.tmp_dir, "logos")
        database.init_db()
        subwatch_app.app.config["TESTING"] = True
        self.client = subwatch_app.app.test_client()
        self._register_and_login()

    def tearDown(self):
        database.DB_PATH = self.orig_db_path
        subwatch_app.app.config["UPLOAD_FOLDER"] = self.orig_upload_folder
        shutil.rmtree(self.tmp_dir)

    def _register_and_login(self):
        reg_html = self.client.get("/register").get_data(as_text=True)
        self.client.post(
            "/register",
            data={"csrf_token": extract_csrf(reg_html), "name": "Test User", "email": "feat@example.com", "password": "password123"},
            follow_redirects=True,
        )
        login_html = self.client.get("/login").get_data(as_text=True)
        self.client.post(
            "/login",
            data={"csrf_token": extract_csrf(login_html), "email": "feat@example.com", "password": "password123"},
            follow_redirects=True,
        )

    def _add_sub(self, **kwargs):
        subs_html = self.client.get("/subscriptions").get_data(as_text=True)
        data = {
            "csrf_token": extract_csrf(subs_html),
            "name": "Netflix",
            "category": "Entertainment",
            "price": "500",
            "cycle": "monthly",
            "next_payment": date.today().isoformat(),
            "notes": "",
        }
        data.update(kwargs)
        return self.client.post("/subscriptions/add", data=data, follow_redirects=True)

    def test_countdown_overdue_and_mark_paid(self):
        today = date.today()
        past_due = (today - timedelta(days=3)).isoformat()
        tomorrow = (today + timedelta(days=1)).isoformat()

        self._add_sub(name="OverdueVPN", price="200", next_payment=past_due)
        self._add_sub(name="CloudPlus", price="300", next_payment=tomorrow)

        dash = self.client.get("/dashboard").get_data(as_text=True)
        self.assertIn("Overdue by 3 days", dash)
        self.assertIn("Renews tomorrow", dash)
        self.assertIn("Weekly upcoming-payment summary", dash)

        subs = self.client.get("/subscriptions").get_data(as_text=True)
        self.assertIn("OverdueVPN", subs)
        self.assertIn("Mark paid", subs)

        # Mark OverdueVPN paid -> logs payment & advances next_payment
        token = extract_csrf(subs)
        resp = self.client.post("/subscriptions/1/mark-paid", data={"csrf_token": token}, follow_redirects=True)
        self.assertIn("Recorded payment for OverdueVPN", resp.get_data(as_text=True))

        # Timeline should show the recorded payment and upcoming CloudPlus
        tl = self.client.get("/timeline").get_data(as_text=True)
        self.assertIn("OverdueVPN", tl)
        self.assertIn("Paid ₹200.00", tl)
        self.assertIn("CloudPlus", tl)

    def test_free_trial_countdown_expiring_and_custom_reminders(self):
        today = date.today()
        trial_end = (today + timedelta(days=2)).isoformat()
        exp_date = (today + timedelta(days=4)).isoformat()

        self._add_sub(
            name="FigmaPro",
            category="Productivity",
            price="1200",
            next_payment=trial_end,
            is_trial="1",
            trial_end=trial_end,
        )
        self._add_sub(
            name="AnnualPass",
            category="Education",
            price="999",
            cycle="yearly",
            next_payment=(today + timedelta(days=20)).isoformat(),
            expires_on=exp_date,
        )

        notif_html = self.client.get("/notifications").get_data(as_text=True)
        self.assertIn("Trial: 2 days left", notif_html)
        self.assertIn("FigmaPro", notif_html)
        self.assertIn("AnnualPass", notif_html)
        self.assertIn("Subscription expires", notif_html)

        # Update custom reminder settings (reduce trial_days_before to 1 -> hides 2-day warning)
        rem_html = self.client.get("/reminders").get_data(as_text=True)
        token = extract_csrf(rem_html)
        resp = self.client.post(
            "/reminders",
            data={
                "csrf_token": token,
                "renewal_days_before": "14",
                "trial_days_before": "1",
                "weekly_summary_enabled": "1",
                "overdue_alerts_enabled": "1",
            },
            follow_redirects=True,
        )
        self.assertIn("Reminder settings saved.", resp.get_data(as_text=True))

        updated_notif = self.client.get("/notifications").get_data(as_text=True)
        self.assertNotIn("Free Trial Expiry Warnings", updated_notif)

    def test_monthly_calendar_navigation(self):
        today = date.today()
        self._add_sub(name="Spotify", category="Music", price="119", next_payment=today.isoformat())

        cal_html = self.client.get("/calendar").get_data(as_text=True)
        self.assertIn(today.strftime("%B %Y"), cal_html)
        self.assertIn("Spotify", cal_html)

        # Next month should still project monthly Spotify renewal
        next_m = (today.replace(day=28) + timedelta(days=5)).strftime("%Y-%m")
        next_cal = self.client.get(f"/calendar?month={next_m}").get_data(as_text=True)
        self.assertIn("Spotify", next_cal)

    def test_spending_intelligence_api(self):
        today = date.today()
        self._add_sub(name="Netflix", category="Entertainment", price="649", cycle="monthly", next_payment=today.isoformat())
        self._add_sub(name="Spotify", category="Music", price="119", cycle="monthly", next_payment=today.isoformat())
        self._add_sub(name="PausedGym", category="Fitness", price="1000", cycle="monthly", next_payment=today.isoformat())

        # Pause PausedGym
        subs_html = self.client.get("/subscriptions").get_data(as_text=True)
        self.client.post("/subscriptions/3/status", data={"csrf_token": extract_csrf(subs_html), "status": "paused"})

        data = self.client.get("/api/analytics").get_json()
        intel = data["intelligence"]
        self.assertEqual(intel["active_count"], 2)
        self.assertEqual(intel["paused_count"], 1)
        self.assertAlmostEqual(intel["monthly_total"], 768.0)
        self.assertAlmostEqual(intel["paused_savings"], 1000.0)
        self.assertEqual(intel["top_category"]["name"], "Entertainment")
        self.assertTrue(len(intel["insights"]) >= 1)

    def test_zuno_ai_navigator(self):
        dash = self.client.get("/dashboard").get_data(as_text=True)
        self.assertIn("Ask Zuno", dash)
        m = re.search(r'<meta name="csrf-token" content="([^"]+)"', dash)
        self.assertIsNotNone(m)
        token = m.group(1)

        resp = self.client.post(
            "/api/navigator",
            json={"query": "How do I track a free trial?"},
            headers={"X-CSRFToken": token},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertIn("free trial", data["message"].lower())
        self.assertTrue(len(data["steps"]) >= 3)
        self.assertTrue(any(a["url"] == "/subscriptions" for a in data["actions"]))

        # Monthly spending & category query must route to /analytics, not /calendar
        spend_resp = self.client.post(
            "/api/navigator",
            json={"query": "i want to check my monthly spending and which category i spend more"},
            headers={"X-CSRFToken": token},
        )
        self.assertEqual(spend_resp.status_code, 200)
        spend_data = spend_resp.get_json()
        self.assertTrue(any(a["url"] == "/analytics" for a in spend_data["actions"]))
        self.assertFalse(any(a["url"] == "/calendar" for a in spend_data["actions"]))

    def test_savings_budget_simulator_and_csv_export(self):
        today = date.today().isoformat()
        self._add_sub(name="Netflix", category="Entertainment", price="649", cycle="monthly", next_payment=today)
        self._add_sub(name="Spotify", category="Music", price="119", cycle="monthly", next_payment=today)

        sav_html = self.client.get("/savings").get_data(as_text=True)
        self.assertIn("Savings Simulator &amp; Budget Guard", sav_html)
        token = extract_csrf(sav_html)

        # Set a monthly budget of 500 -> should show Over by ₹268.00
        resp = self.client.post(
            "/savings",
            data={"csrf_token": token, "monthly_budget": "500"},
            follow_redirects=True,
        )
        body = resp.get_data(as_text=True)
        self.assertIn("Monthly budget updated.", body)
        self.assertIn("Over by ₹268.00", body)

        # Apply simulator pause on Netflix (id 1)
        token = extract_csrf(body)
        apply_resp = self.client.post(
            "/savings/apply",
            data={"csrf_token": token, "sub_ids": ["1"]},
            follow_redirects=True,
        )
        apply_body = apply_resp.get_data(as_text=True)
        self.assertIn("Paused 1 subscription(s), saving ₹649.00/month.", apply_body)
        self.assertIn("Under by ₹381.00", apply_body)

        # Export CSV
        csv_resp = self.client.get("/export/subscriptions.csv")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("text/csv", csv_resp.content_type)
        csv_text = csv_resp.get_data(as_text=True)
        self.assertIn("Netflix,Entertainment,649.00", csv_text)
        self.assertIn("Spotify,Music,119.00", csv_text)

    def test_advanced_analytics_price_history_essential_budget_and_ai(self):
        today = date.today().isoformat()
        self._add_sub(name="CloudBackup", category="Cloud", price="200", cycle="monthly", next_payment=today, is_essential="1")
        self._add_sub(name="MovieStream", category="Entertainment", price="500", cycle="monthly", next_payment=today)
        self._add_sub(name="OldMag", category="News", price="150", cycle="monthly", next_payment=today)

        # Cancel OldMag -> should count in cancelled savings tracker
        subs_html = self.client.get("/subscriptions").get_data(as_text=True)
        token = extract_csrf(subs_html)
        self.client.post("/subscriptions/3/status", data={"csrf_token": token, "status": "cancelled"})

        # Increase CloudBackup price 200 -> 300 -> should log in price_history
        edit_html = self.client.get("/subscriptions/1/edit").get_data(as_text=True)
        self.client.post(
            "/subscriptions/1/edit",
            data={
                "csrf_token": extract_csrf(edit_html),
                "name": "CloudBackup",
                "category": "Cloud",
                "price": "300",
                "cycle": "monthly",
                "next_payment": today,
                "is_essential": "1",
            },
        )

        # Record a payment to test total spent since joining & monthly trends
        pay_html = self.client.get("/subscriptions/1/payments").get_data(as_text=True)
        self.client.post(
            "/subscriptions/1/payments",
            data={"csrf_token": extract_csrf(pay_html), "amount": "300", "paid_on": today},
        )

        # Set budget below current 800/mo -> triggers budget alert in notifications & dashboard
        sav_html = self.client.get("/savings").get_data(as_text=True)
        self.client.post("/savings", data={"csrf_token": extract_csrf(sav_html), "monthly_budget": "600"})

        notif_json = self.client.get("/api/notifications").get_json()
        self.assertTrue(any(it["badge"] == "Budget" for it in notif_json["items"]))

        data = self.client.get("/api/analytics").get_json()
        intel = data["intelligence"]
        self.assertAlmostEqual(intel["monthly_total"], 800.0)
        self.assertAlmostEqual(intel["yearly_total"], 9600.0)
        self.assertAlmostEqual(intel["cancelled_monthly_savings"], 150.0)
        self.assertAlmostEqual(intel["cancelled_yearly_savings"], 1800.0)
        self.assertAlmostEqual(intel["paid_all_time"], 300.0)
        self.assertEqual(intel["essential_split"]["essential_count"], 1)
        self.assertEqual(intel["essential_split"]["non_essential_count"], 1)
        self.assertEqual(len(intel["price_increases"]), 1)
        self.assertEqual(intel["price_increases"][0]["pct"], 50.0)
        self.assertTrue(0 <= intel["ai_health"]["score"] <= 100)
        self.assertIn(intel["ai_health"]["grade"], ("A", "B", "C", "D"))
        self.assertEqual(len(intel["monthly_trends"]["labels"]), 6)
        self.assertIn("this_year_paid", intel["yearly_comparison"])
