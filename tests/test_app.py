import io
import os
import re
import shutil
import sqlite3
import tempfile
import unittest
from datetime import date

import database
import app as subwatch_app


def extract_csrf(html: str) -> str:
    """Extract the first CSRF token from an HTML response."""
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    if not match:
        raise AssertionError("CSRF token not found in HTML")
    return match.group(1)


def add_months(d: date, months: int) -> date:
    """Return a date shifted by `months` months, clamping day to month length."""
    m = d.month - 1 + months
    y, mo = d.year + m // 12, m % 12 + 1
    day = d.day
    while True:
        try:
            return date(y, mo, day)
        except ValueError:
            day -= 1


class SubWatchTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.orig_db_path = database.DB_PATH
        self.orig_upload_folder = subwatch_app.app.config["UPLOAD_FOLDER"]
        database.DB_PATH = os.path.join(self.tmp_dir, "subwatch.db")
        subwatch_app.app.config["UPLOAD_FOLDER"] = os.path.join(self.tmp_dir, "logos")
        database.init_db()
        subwatch_app.app.config["TESTING"] = True
        self.client = subwatch_app.app.test_client()

    def tearDown(self):
        database.DB_PATH = self.orig_db_path
        subwatch_app.app.config["UPLOAD_FOLDER"] = self.orig_upload_folder
        # Verifies SQLite connections are closed (Windows raises PermissionError if open).
        shutil.rmtree(self.tmp_dir)

    def _register_and_login(self, email="user@example.com", password="password123"):
        reg_html = self.client.get("/register").get_data(as_text=True)
        token = extract_csrf(reg_html)
        resp = self.client.post(
            "/register",
            data={"csrf_token": token, "name": "Test User", "email": email, "password": password},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Account created.", resp.get_data(as_text=True))

        login_html = self.client.get("/login").get_data(as_text=True)
        token = extract_csrf(login_html)
        resp = self.client.post(
            "/login",
            data={"csrf_token": token, "email": email, "password": password},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Hi Test User", resp.get_data(as_text=True))

    def _add_sub(self, name="Netflix", category="Entertainment", price="649", cycle="monthly", next_payment=None, notes=""):
        if next_payment is None:
            next_payment = date.today().isoformat()
        subs_html = self.client.get("/subscriptions").get_data(as_text=True)
        token = extract_csrf(subs_html)
        return self.client.post(
            "/subscriptions/add",
            data={
                "csrf_token": token,
                "name": name,
                "category": category,
                "price": price,
                "cycle": cycle,
                "next_payment": next_payment,
                "notes": notes,
            },
            follow_redirects=True,
        )

    def test_csrf_rejects_missing_token(self):
        resp = self.client.post("/register", data={"name": "A", "email": "a@b.com", "password": "password123"})
        self.assertEqual(resp.status_code, 400)

        resp = self.client.post("/login", data={"email": "a@b.com", "password": "password123"})
        self.assertEqual(resp.status_code, 400)

        self._register_and_login()
        resp = self.client.post("/subscriptions/add", data={"name": "X", "category": "Other", "price": "10", "cycle": "monthly", "next_payment": date.today().isoformat()})
        self.assertEqual(resp.status_code, 400)

    def test_registration_duplicate_email_and_unrelated_db_error(self):
        self._register_and_login(email="dup@example.com")

        reg_html = self.client.get("/register").get_data(as_text=True)
        token = extract_csrf(reg_html)
        resp = self.client.post(
            "/register",
            data={"csrf_token": token, "name": "Other", "email": "dup@example.com", "password": "password123"},
            follow_redirects=True,
        )
        self.assertIn("That email already has an account.", resp.get_data(as_text=True))

        # Unrelated DB errors should not be masked as duplicate-email errors.
        with database.get_db() as db:
            db.execute("DROP TABLE price_history")
            db.execute("DROP TABLE payment_history")
            db.execute("DROP TABLE custom_categories")
            db.execute("DROP TABLE reminder_settings")
            db.execute("DROP TABLE subscriptions")
            db.execute("DROP TABLE users")
        with self.assertRaises(sqlite3.OperationalError):
            self.client.post(
                "/register",
                data={"csrf_token": token, "name": "Other", "email": "new@example.com", "password": "password123"},
            )

    def test_edit_subscription_validation(self):
        self._register_and_login()
        self._add_sub(name="Spotify", category="Music", price="119", cycle="monthly")

        edit_html = self.client.get("/subscriptions/1/edit").get_data(as_text=True)
        token = extract_csrf(edit_html)

        # Blank name should be rejected
        resp = self.client.post(
            "/subscriptions/1/edit",
            data={
                "csrf_token": token,
                "name": "   ",
                "category": "Music",
                "price": "119",
                "cycle": "monthly",
                "next_payment": date.today().isoformat(),
            },
            follow_redirects=True,
        )
        self.assertIn("Subscription name cannot be blank.", resp.get_data(as_text=True))

        # Negative price should be rejected
        token = extract_csrf(resp.get_data(as_text=True))
        resp = self.client.post(
            "/subscriptions/1/edit",
            data={
                "csrf_token": token,
                "name": "Spotify",
                "category": "Music",
                "price": "-50",
                "cycle": "monthly",
                "next_payment": date.today().isoformat(),
            },
            follow_redirects=True,
        )
        self.assertIn("Price must be 0 or greater.", resp.get_data(as_text=True))

        # Valid edit should succeed
        token = extract_csrf(resp.get_data(as_text=True))
        resp = self.client.post(
            "/subscriptions/1/edit",
            data={
                "csrf_token": token,
                "name": "Spotify Duo",
                "category": "Music",
                "price": "149",
                "cycle": "monthly",
                "next_payment": date.today().isoformat(),
                "notes": "Updated",
            },
            follow_redirects=True,
        )
        text = resp.get_data(as_text=True)
        self.assertIn("Changes saved.", text)
        self.assertIn("Spotify Duo", text)

    def test_delete_subscription_with_csrf(self):
        self._register_and_login()
        self._add_sub(name="iCloud", category="Cloud", price="75")
        subs_html = self.client.get("/subscriptions").get_data(as_text=True)
        token = extract_csrf(subs_html)

        # Without CSRF token -> 400
        self.assertEqual(self.client.post("/subscriptions/1/delete").status_code, 400)

        # With CSRF token -> deleted
        resp = self.client.post("/subscriptions/1/delete", data={"csrf_token": token}, follow_redirects=True)
        self.assertIn("Subscription deleted.", resp.get_data(as_text=True))
        self.assertNotIn("iCloud", resp.get_data(as_text=True))

    def test_analytics_projection_future_dates_and_empty_state(self):
        self._register_and_login()

        # Empty analytics check
        empty_data = self.client.get("/api/analytics").get_json()
        self.assertEqual(empty_data["top"], [])
        self.assertEqual(empty_data["totals"], [0.0] * 6)
        analytics_html = self.client.get("/analytics").get_data(as_text=True)
        self.assertIn('id="empty"', analytics_html)
        self.assertIn('id="charts"', analytics_html)
        self.assertIn('style.display = "none"', analytics_html)

        today = date.today()
        # Monthly sub starting 2 months from now: should be 0 in month 0 and month 1
        future_monthly = add_months(today, 2).isoformat()
        self._add_sub(name="FutureMonthly", category="Productivity", price="100", cycle="monthly", next_payment=future_monthly)

        # Yearly sub due 13 months from now (outside 6-month window, even though month+1 is in window)
        future_yearly_far = add_months(today, 13).isoformat()
        self._add_sub(name="FarYearly", category="Cloud", price="1200", cycle="yearly", next_payment=future_yearly_far)

        # Yearly sub due 3 months from now (inside 6-month window)
        future_yearly_near = add_months(today, 3).isoformat()
        self._add_sub(name="NearYearly", category="Software" if "Software" in subwatch_app.CATEGORIES else "Other", price="500", cycle="yearly", next_payment=future_yearly_near)

        data = self.client.get("/api/analytics").get_json()
        # Month 0: 0, Month 1: 0, Month 2: 100 (FutureMonthly), Month 3: 100 + 500 (NearYearly), Month 4: 100, Month 5: 100
        self.assertEqual(data["totals"], [0.0, 0.0, 100.0, 600.0, 100.0, 100.0])

    def test_forgot_and_reset_password_flow(self):
        self._register_and_login(email="resetme@example.com", password="oldpassword")
        self.client.get("/logout")

        # Login page should show Forgot password link
        login_html = self.client.get("/login").get_data(as_text=True)
        self.assertIn("/forgot-password", login_html)

        # Missing CSRF on /forgot-password -> 400
        self.assertEqual(self.client.post("/forgot-password", data={"email": "resetme@example.com"}).status_code, 400)

        # Request reset link
        forgot_html = self.client.get("/forgot-password").get_data(as_text=True)
        token = extract_csrf(forgot_html)
        resp = self.client.post("/forgot-password", data={"csrf_token": token, "email": "resetme@example.com"})
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        match = re.search(r'/reset-password/([^"<\s]+)', body)
        self.assertIsNotNone(match, "Reset URL should be generated for existing user")
        reset_path = f"/reset-password/{match.group(1)}"

        # Invalid token should redirect to /forgot-password with error
        bad_resp = self.client.get("/reset-password/invalid-token", follow_redirects=True)
        self.assertIn("invalid or has expired", bad_resp.get_data(as_text=True))

        # Mismatched passwords should be rejected
        reset_html = self.client.get(reset_path).get_data(as_text=True)
        csrf_tok = extract_csrf(reset_html)
        mismatch_resp = self.client.post(
            reset_path,
            data={"csrf_token": csrf_tok, "password": "newpassword1", "confirm_password": "newpassword2"},
        )
        self.assertIn("Passwords do not match.", mismatch_resp.get_data(as_text=True))

        # Valid password reset should succeed
        csrf_tok = extract_csrf(mismatch_resp.get_data(as_text=True))
        ok_resp = self.client.post(
            reset_path,
            data={"csrf_token": csrf_tok, "password": "newpassword1", "confirm_password": "newpassword1"},
            follow_redirects=True,
        )
        self.assertIn("Password updated.", ok_resp.get_data(as_text=True))

        # Old password fails, new password works
        csrf_tok = extract_csrf(ok_resp.get_data(as_text=True))
        old_login = self.client.post("/login", data={"csrf_token": csrf_tok, "email": "resetme@example.com", "password": "oldpassword"})
        self.assertIn("Email or password is incorrect.", old_login.get_data(as_text=True))

        csrf_tok = extract_csrf(old_login.get_data(as_text=True))
        new_login = self.client.post(
            "/login",
            data={"csrf_token": csrf_tok, "email": "resetme@example.com", "password": "newpassword1"},
            follow_redirects=True,
        )
        self.assertIn("Hi Test User", new_login.get_data(as_text=True))

    def test_pause_resume_cancel_and_dashboard_exclusion(self):
        self._register_and_login()
        self._add_sub(name="ActiveSub", category="Entertainment", price="200", cycle="monthly")

        subs_html = self.client.get("/subscriptions").get_data(as_text=True)
        token = extract_csrf(subs_html)

        # Pause
        resp = self.client.post("/subscriptions/1/status", data={"csrf_token": token, "status": "paused"}, follow_redirects=True)
        self.assertIn("Subscription paused.", resp.get_data(as_text=True))
        self.assertIn("Paused", resp.get_data(as_text=True))

        # Dashboard should show 0 active subscriptions
        dash = self.client.get("/dashboard").get_data(as_text=True)
        self.assertIn("<strong>0</strong>", dash)

        # Resume
        token = extract_csrf(resp.get_data(as_text=True))
        resp = self.client.post("/subscriptions/1/status", data={"csrf_token": token, "status": "active"}, follow_redirects=True)
        self.assertIn("Subscription resumed.", resp.get_data(as_text=True))

        # Cancel
        token = extract_csrf(resp.get_data(as_text=True))
        resp = self.client.post("/subscriptions/1/status", data={"csrf_token": token, "status": "cancelled"}, follow_redirects=True)
        self.assertIn("Subscription marked as cancelled.", resp.get_data(as_text=True))
        self.assertIn("Cancelled", resp.get_data(as_text=True))

    def test_custom_category_search_filter_sort(self):
        self._register_and_login()
        subs_html = self.client.get("/subscriptions").get_data(as_text=True)
        token = extract_csrf(subs_html)

        # Add custom category
        resp = self.client.post("/categories/add", data={"csrf_token": token, "name": "AI Tools"}, follow_redirects=True)
        self.assertIn("Category &#39;AI Tools&#39; added.", resp.get_data(as_text=True))

        # Add subscriptions across categories, cycles, prices
        self._add_sub(name="ChatGPT", category="AI Tools", price="1600", cycle="monthly", next_payment=add_months(date.today(), 1).isoformat())
        self._add_sub(name="AlphaCloud", category="Cloud", price="500", cycle="yearly", next_payment=date.today().isoformat())
        self._add_sub(name="ZetaMusic", category="Music", price="120", cycle="monthly", next_payment=add_months(date.today(), 2).isoformat())

        # Search by name
        res = self.client.get("/subscriptions?q=chat").get_data(as_text=True)
        self.assertIn("ChatGPT", res)
        self.assertNotIn("AlphaCloud", res)

        # Filter by category, price, cycle
        res = self.client.get("/subscriptions?category=AI+Tools&cycle=monthly&min_price=1000&max_price=2000").get_data(as_text=True)
        self.assertIn("ChatGPT", res)
        self.assertNotIn("ZetaMusic", res)

        # Sort by price descending -> ChatGPT appears before AlphaCloud and ZetaMusic
        res = self.client.get("/subscriptions?sort=price_desc").get_data(as_text=True)
        self.assertLess(res.index("ChatGPT"), res.index("AlphaCloud"))
        self.assertLess(res.index("AlphaCloud"), res.index("ZetaMusic"))

        # Sort by name ascending -> AlphaCloud, ChatGPT, ZetaMusic
        res = self.client.get("/subscriptions?sort=name_asc").get_data(as_text=True)
        self.assertLess(res.index("AlphaCloud"), res.index("ChatGPT"))
        self.assertLess(res.index("ChatGPT"), res.index("ZetaMusic"))

    def test_logo_upload_payment_method_nickname_and_history(self):
        self._register_and_login()
        subs_html = self.client.get("/subscriptions").get_data(as_text=True)
        token = extract_csrf(subs_html)

        # Card number in payment_method must be rejected
        bad_pm = self.client.post(
            "/subscriptions/add",
            data={
                "csrf_token": token,
                "name": "Netflix",
                "category": "Entertainment",
                "price": "649",
                "cycle": "monthly",
                "next_payment": date.today().isoformat(),
                "payment_method": "4111 1111 1111 1111",
            },
            follow_redirects=True,
        )
        self.assertIn("never store card numbers", bad_pm.get_data(as_text=True))

        # Invalid logo extension must be rejected
        token = extract_csrf(bad_pm.get_data(as_text=True))
        bad_logo = self.client.post(
            "/subscriptions/add",
            data={
                "csrf_token": token,
                "name": "Netflix",
                "category": "Entertainment",
                "price": "649",
                "cycle": "monthly",
                "next_payment": date.today().isoformat(),
                "payment_method": "HDFC Millennia",
                "logo": (io.BytesIO(b"not-an-image"), "malware.exe"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn("Logo must be a PNG, JPG, WEBP, or GIF image.", bad_logo.get_data(as_text=True))

        # Valid logo + nickname succeeds
        token = extract_csrf(bad_logo.get_data(as_text=True))
        ok_resp = self.client.post(
            "/subscriptions/add",
            data={
                "csrf_token": token,
                "name": "Netflix",
                "category": "Entertainment",
                "price": "649",
                "cycle": "monthly",
                "next_payment": date.today().isoformat(),
                "payment_method": "HDFC Millennia",
                "notes": "4K family",
                "logo": (io.BytesIO(b"\x89PNG\r\n\x1a\nfake"), "netflix.png"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        text = ok_resp.get_data(as_text=True)
        self.assertIn("Subscription added.", text)
        self.assertIn("Paid via: HDFC Millennia", text)
        self.assertIn("images/logos/", text)

        # Payment history GET & POST
        hist_html = self.client.get("/subscriptions/1/payments").get_data(as_text=True)
        self.assertIn("Payment history", hist_html)
        token = extract_csrf(hist_html)
        pay_resp = self.client.post(
            "/subscriptions/1/payments",
            data={
                "csrf_token": token,
                "amount": "649",
                "paid_on": date.today().isoformat(),
                "payment_method": "HDFC Millennia",
                "notes": "Dec invoice",
            },
            follow_redirects=True,
        )
        pay_text = pay_resp.get_data(as_text=True)
        self.assertIn("Payment recorded.", pay_text)
        self.assertIn("Dec invoice", pay_text)


if __name__ == "__main__":
    unittest.main()
