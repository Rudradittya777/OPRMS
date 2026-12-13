import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app import create_app
from config import _load_dotenv
from database import (
    _CompatRow,
    _PostgresConnection,
    _translate_qmarks_to_pg,
    calculate_product_stats,
    get_db,
)
from email_service import BrevoEmailError, send_otp_email


class _FakeHTTPResponse:
    def __init__(self, status=201, body='{"messageId": "<test-msg-id>"}'):
        self.status = status
        self._body = body.encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class OPRMSTestCase(unittest.TestCase):
    def setUp(self):
        self.db_fd, self.db_path = tempfile.mkstemp(suffix=".db")
        self.app = create_app(
            {
                "TESTING": True,
                "DATABASE_PATH": self.db_path,
                "DATABASE_URL": "",
                "SECRET_KEY": "test-secret",
                "BREVO_API_KEY": "test-brevo-key",
                "BREVO_SENDER_EMAIL": "noreply@oprms.local",
                "BREVO_SENDER_NAME": "OPRMS Test",
                "OTP_EXPIRY_MINUTES": 10,
                "OTP_RESEND_COOLDOWN_SECONDS": 60,
                "OTP_MAX_ATTEMPTS": 5,
                "ONLY_ADMIN_EMAIL": "admin@oprms.local",
                "ONLY_ADMIN_PASSWORD": "",
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        os.close(self.db_fd)
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def _login(self, identifier, password):
        return self.client.post(
            "/login",
            data={"identifier": identifier, "password": password},
            follow_redirects=True,
        )

    def _admin_login(self, identifier, password):
        return self.client.post(
            "/admin/login",
            data={"identifier": identifier, "password": password},
            follow_redirects=True,
        )

    @staticmethod
    def _extract_otp_from_request(req):
        payload = json.loads(req.data.decode("utf-8"))
        match = re.search(r"verification code is:\s*(\d{6})", payload["textContent"])
        if not match:
            raise AssertionError(f"OTP not found in email payload: {payload}")
        return match.group(1), payload

    def test_01_home_page_and_seed_data(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Sony WH-1000XM5 Wireless Headphones", resp.data)
        self.assertIn(b"Highly Rated Products", resp.data)

    def test_02_registration_and_duplicate_prevention(self):
        captured = []

        def fake_urlopen(req, timeout=15):
            otp, payload = self._extract_otp_from_request(req)
            captured.append((otp, payload))
            return _FakeHTTPResponse()

        with patch("email_service.urllib.request.urlopen", side_effect=fake_urlopen):
            resp = self.client.post(
                "/register",
                data={
                    "name": "Test Student",
                    "username": "student1",
                    "email": "student1@oprms.local",
                    "mobile_number": "9811111111",
                    "password": "Password123",
                    "confirm_password": "Password123",
                },
                follow_redirects=True,
            )
            self.assertEqual(resp.status_code, 200)
            self.assertIn(b"Verify Your Email", resp.data)
            self.assertEqual(len(captured), 1)

            # User should NOT exist in users table until OTP is verified
            with self.app.app_context():
                db = get_db()
                unverified = db.execute(
                    "SELECT User_ID FROM users WHERE Username = 'student1'"
                ).fetchone()
                self.assertIsNone(unverified)

            # Wrong OTP fails and decrements attempts
            bad_otp = self.client.post(
                "/register/verify-otp",
                data={"otp_code": "000000" if captured[0][0] != "000000" else "999999"},
                follow_redirects=True,
            )
            self.assertIn(b"Invalid OTP code", bad_otp.data)

            # Correct OTP activates account and allows login
            ok_otp = self.client.post(
                "/register/verify-otp",
                data={"otp_code": captured[0][0]},
                follow_redirects=True,
            )
            self.assertEqual(ok_otp.status_code, 200)
            self.assertIn(b"Registration successful", ok_otp.data)

            login_resp = self._login("student1", "Password123")
            self.assertIn(b"Welcome back, Test Student", login_resp.data)
            self.client.get("/logout")

            dup = self.client.post(
                "/register",
                data={
                    "name": "Test Student",
                    "username": "student1",
                    "email": "student1@oprms.local",
                    "mobile_number": "9811111111",
                    "password": "Password123",
                    "confirm_password": "Password123",
                },
                follow_redirects=True,
            )
            self.assertIn(b"already registered", dup.data)
            self.assertEqual(len(captured), 1)

    def test_03_login_logout_and_invalid_credentials(self):
        bad = self.client.post(
            "/login",
            data={"identifier": "rudra", "password": "wrong"},
            follow_redirects=True,
        )
        self.assertIn(b"Invalid username/email or password", bad.data)

        ok = self._login("rudra", "User@123")
        self.assertIn(b"Welcome back", ok.data)

        out = self.client.get("/logout", follow_redirects=True)
        self.assertIn(b"logged out securely", out.data)

    def test_04_search_and_filter_products(self):
        resp = self.client.get("/?q=Headphones")
        self.assertIn(b"Sony WH-1000XM5", resp.data)
        self.assertNotIn(b"Air Fryer", resp.data)

        resp_cat = self.client.get("/?category=2&min_rating=4")
        self.assertIn(b"Clean Code", resp_cat.data)

    def test_05_rating_validation_and_one_user_one_rating_policy(self):
        # Unauthenticated attempt should redirect to login (SRS 3.2.12.4)
        unauth = self.client.post(
            "/product/1/feedback",
            data={"rating": "5", "review_text": "Great headphones!"},
            follow_redirects=True,
        )
        self.assertIn(b"Please log in to continue", unauth.data)

        self._login("rudra", "User@123")

        # Invalid rating > 5 (SRS 3.2.4.2)
        invalid = self.client.post(
            "/product/1/feedback",
            data={"rating": "6", "review_text": "Invalid stars test."},
            follow_redirects=True,
        )
        self.assertIn(b"Rating must be between 1 and 5 stars", invalid.data)

        # Empty review text (SRS 3.2.12.1)
        empty_rev = self.client.post(
            "/product/1/feedback",
            data={"rating": "4", "review_text": "   "},
            follow_redirects=True,
        )
        self.assertIn(b"Written review cannot be empty", empty_rev.data)

        # Update existing rating for product 1 (one-user-one-rating policy)
        update = self.client.post(
            "/product/1/feedback",
            data={"rating": "3", "review_text": "Updated my opinion after a month."},
            follow_redirects=True,
        )
        self.assertIn(b"average rating was recalculated", update.data)

        with self.app.app_context():
            db = get_db()
            count = db.execute(
                "SELECT COUNT(*) FROM ratings WHERE User_ID = 2 AND Product_ID = 1"
            ).fetchone()[0]
            self.assertEqual(count, 1)
            stats = calculate_product_stats(db, 1)
            # Ratings on product 1: rudra=3, priyanka=5, nilay=4 => avg = 4.0
            self.assertEqual(stats["average_rating"], 4.0)
            self.assertEqual(stats["total_ratings"], 3)

    def test_06_prohibited_word_flagging_and_reporting_and_admin_moderation(self):
        self._login("rudra", "User@123")
        # Submit a review containing a prohibited word ('scam') on product 2
        flagged = self.client.post(
            "/product/2/feedback",
            data={"rating": "1", "review_text": "This looks like a total scam product."},
            follow_redirects=True,
        )
        self.assertIn(b"flagged for administrator moderation", flagged.data)

        # Report another user's review (SRS 3.2.6.2)
        self.client.post(
            "/review/2/report",
            data={"reason": "Misleading statement"},
            follow_redirects=True,
        )
        self.client.get("/logout")

        # Non-admin cannot access /admin (SRS 3.2.9.1)
        self._login("priyanka", "User@123")
        denied = self.client.get("/admin/", follow_redirects=True)
        self.assertIn(b"Administrator privileges required", denied.data)
        self.client.get("/logout")

        # Admin cannot log in via standard /login panel
        wrong_panel = self._login("admin", "Admin@123")
        self.assertIn(b"Admin Login panel", wrong_panel.data)

        # Admin removes the flagged review after signing into /admin/login
        self._admin_login("admin", "Admin@123")
        with self.app.app_context():
            db = get_db()
            rv = db.execute(
                "SELECT Review_ID FROM reviews WHERE User_ID = 2 AND Product_ID = 2"
            ).fetchone()
            review_id = rv["Review_ID"]

        mod_resp = self.client.post(
            "/admin/moderation",
            data={"action": "remove_review", "review_id": str(review_id)},
            follow_redirects=True,
        )
        self.assertIn(b"Review removed", mod_resp.data)

        # Verify removed review does not count toward average rating
        with self.app.app_context():
            db = get_db()
            stats = calculate_product_stats(db, 2)
            # Only Adrita's 4-star rating remains active for product 2
            self.assertEqual(stats["average_rating"], 4.0)
            self.assertEqual(stats["total_ratings"], 1)

    def test_07_history_and_admin_csv_report_and_404(self):
        self._login("rudra", "User@123")
        hist = self.client.get("/history?product=Sony")
        self.assertEqual(hist.status_code, 200)
        self.assertIn(b"Sony WH-1000XM5", hist.data)
        self.client.get("/logout")

        self._admin_login("admin", "Admin@123")
        csv_resp = self.client.get("/admin/report/csv")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn(b"Product_ID,Product_Name,Category", csv_resp.data)

        not_found = self.client.get("/product/9999")
        self.assertEqual(not_found.status_code, 404)
        self.assertIn(b"Product Not Found", not_found.data)

    def test_08_otp_expiry_max_attempts_cooldown_and_brevo_failure(self):
        # Missing Brevo config rolls back gracefully
        self.app.config["BREVO_API_KEY"] = ""
        no_cfg = self.client.post(
            "/register",
            data={
                "name": "No Config",
                "username": "noconfig1",
                "email": "noconfig@oprms.local",
                "mobile_number": "9822222222",
                "password": "Password123",
                "confirm_password": "Password123",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Brevo email service is not configured", no_cfg.data)
        with self.app.app_context():
            db = get_db()
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM email_otps").fetchone()[0], 0
            )

        self.app.config["BREVO_API_KEY"] = "test-brevo-key"
        self.app.config["OTP_MAX_ATTEMPTS"] = 2
        captured = []

        def fake_urlopen(req, timeout=15):
            otp, payload = self._extract_otp_from_request(req)
            captured.append((otp, payload))
            return _FakeHTTPResponse()

        with patch("email_service.urllib.request.urlopen", side_effect=fake_urlopen):
            self.client.post(
                "/register",
                data={
                    "name": "OTP Security User",
                    "username": "otpsec",
                    "email": "otpsec@oprms.local",
                    "mobile_number": "9833333333",
                    "password": "Password123",
                    "confirm_password": "Password123",
                },
                follow_redirects=True,
            )
            first_otp = captured[0][0]
            wrong_otp = "111111" if first_otp != "111111" else "222222"

            # Burn 2 max attempts
            self.client.post("/register/verify-otp", data={"otp_code": wrong_otp}, follow_redirects=True)
            locked = self.client.post(
                "/register/verify-otp", data={"otp_code": wrong_otp}, follow_redirects=True
            )
            self.assertIn(b"Maximum attempts reached", locked.data)

            # Cooldown prevents immediate resend
            early_resend = self.client.post("/register/resend-otp", follow_redirects=True)
            self.assertIn(b"Please wait", early_resend.data)

            # Simulate elapsed cooldown so resend succeeds
            with self.app.app_context():
                db = get_db()
                past_ts = (datetime.now() - timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S")
                db.execute("UPDATE email_otps SET Created_At = ?", (past_ts,))
                db.commit()

            resend_resp = self.client.post("/register/resend-otp", follow_redirects=True)
            self.assertIn(b"new verification OTP has been sent", resend_resp.data)
            self.assertEqual(len(captured), 2)

            # Force expiry on latest OTP and verify rejection
            with self.app.app_context():
                db = get_db()
                expired_ts = (datetime.now() - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S")
                db.execute("UPDATE email_otps SET Expires_At = ?", (expired_ts,))
                db.commit()

            exp_resp = self.client.post(
                "/register/verify-otp", data={"otp_code": captured[1][0]}, follow_redirects=True
            )
            self.assertIn(b"expired", exp_resp.data)

    def test_09_password_recovery_with_email_otp(self):
        captured = []

        def fake_urlopen(req, timeout=15):
            otp, payload = self._extract_otp_from_request(req)
            captured.append((otp, payload))
            return _FakeHTTPResponse()

        with patch("email_service.urllib.request.urlopen", side_effect=fake_urlopen):
            # Non-existent email/username should not send OTP
            unknown = self.client.post(
                "/recover-password",
                data={"email": "nobody@oprms.local", "username": "nobody"},
                follow_redirects=True,
            )
            self.assertIn(b"No account matched", unknown.data)
            self.assertEqual(len(captured), 0)

            # Valid email + username sends OTP
            req_resp = self.client.post(
                "/recover-password",
                data={"email": "rudra@oprms.local", "username": "rudra"},
                follow_redirects=True,
            )
            self.assertEqual(req_resp.status_code, 200)
            self.assertIn(b"Verify OTP &amp; Reset Password", req_resp.data)
            self.assertEqual(len(captured), 1)
            otp_code = captured[0][0]

            # Mismatched passwords must not burn the valid OTP
            mismatch = self.client.post(
                "/recover-password/verify",
                data={
                    "otp_code": otp_code,
                    "new_password": "NewUser@123",
                    "confirm_password": "Different@123",
                },
                follow_redirects=True,
            )
            self.assertIn(b"Passwords do not match", mismatch.data)

            # Wrong OTP leaves old password intact
            wrong_otp = "000000" if otp_code != "000000" else "999999"
            bad_otp = self.client.post(
                "/recover-password/verify",
                data={
                    "otp_code": wrong_otp,
                    "new_password": "NewUser@123",
                    "confirm_password": "NewUser@123",
                },
                follow_redirects=True,
            )
            self.assertIn(b"Invalid OTP code", bad_otp.data)

            # Valid OTP + matching password updates password
            ok_reset = self.client.post(
                "/recover-password/verify",
                data={
                    "otp_code": otp_code,
                    "new_password": "NewUser@123",
                    "confirm_password": "NewUser@123",
                },
                follow_redirects=True,
            )
            self.assertIn(b"Password reset successfully", ok_reset.data)

        # Old password rejected; new password succeeds
        old_login = self._login("rudra", "User@123")
        self.assertIn(b"Invalid username/email or password", old_login.data)
        new_login = self._login("rudra", "NewUser@123")
        self.assertIn(b"Welcome back", new_login.data)

    def test_10_brevo_email_client_payload_and_errors(self):
        captured_requests = []

        def fake_urlopen(req, timeout=15):
            captured_requests.append(req)
            return _FakeHTTPResponse()

        with self.app.app_context():
            with patch("email_service.urllib.request.urlopen", side_effect=fake_urlopen):
                send_otp_email(
                    to_email="alice@example.com",
                    to_name="Alice <script>",
                    otp_code="123456",
                    purpose="register",
                    expiry_minutes=10,
                )

            self.assertEqual(len(captured_requests), 1)
            req = captured_requests[0]
            self.assertEqual(req.full_url, "https://api.brevo.com/v3/smtp/email")
            self.assertEqual(req.get_method(), "POST")
            headers = {k.lower(): v for k, v in req.header_items()}
            self.assertEqual(headers.get("api-key"), "test-brevo-key")
            self.assertEqual(headers.get("content-type"), "application/json")
            body = json.loads(req.data.decode("utf-8"))
            self.assertEqual(body["sender"]["email"], "noreply@oprms.local")
            self.assertEqual(body["to"][0]["email"], "alice@example.com")
            self.assertIn("123456", body["htmlContent"])
            self.assertIn("&lt;script&gt;", body["htmlContent"])
            self.assertNotIn("<script>", body["htmlContent"])

            http_err = urllib.error.HTTPError(
                url="https://api.brevo.com/v3/smtp/email",
                code=401,
                msg="Unauthorized",
                hdrs=None,
                fp=io.BytesIO(b'{"code":"unauthorized","message":"Key not found"}'),
            )
            with patch("email_service.urllib.request.urlopen", side_effect=http_err):
                with self.assertRaises(BrevoEmailError):
                    send_otp_email("alice@example.com", "Alice", "123456", "register", 10)

    def test_11_dotenv_loader_and_auth_pages(self):
        fd, env_path = tempfile.mkstemp(suffix=".env")
        os.close(fd)
        try:
            with open(env_path, "w", encoding="utf-8") as fh:
                fh.write('# comment\nOPRMS_TEST_A="quoted_val"\nOPRMS_TEST_B=plain_val\n')
            os.environ["OPRMS_TEST_B"] = "existing_env"
            _load_dotenv(env_path)
            self.assertEqual(os.environ.pop("OPRMS_TEST_A"), "quoted_val")
            self.assertEqual(os.environ.pop("OPRMS_TEST_B"), "existing_env")
        finally:
            if os.path.exists(env_path):
                os.remove(env_path)

        self.assertEqual(self.client.get("/register").status_code, 200)
        self.assertEqual(self.client.get("/recover-password").status_code, 200)
        self.assertEqual(self.client.get("/login").status_code, 200)
        self.assertEqual(self.client.get("/admin/login").status_code, 200)

        unauth_admin = self.client.get("/admin/", follow_redirects=True)
        self.assertIn(b"Administrator Sign In", unauth_admin.data)

        # Direct access to OTP verification without session redirects cleanly
        reg_guard = self.client.get("/register/verify-otp", follow_redirects=True)
        self.assertIn(b"No pending registration found", reg_guard.data)
        rec_guard = self.client.get("/recover-password/verify", follow_redirects=True)
        self.assertIn(b"request a password reset OTP", rec_guard.data)

    def test_12_single_admin_enforcement(self):
        fd, db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            restricted_app = create_app(
                {
                    "TESTING": True,
                    "DATABASE_PATH": db_path,
                    "DATABASE_URL": "",
                    "ONLY_ADMIN_PASSWORD": "",
                    "SECRET_KEY": "test-secret-restricted",
                    "BREVO_API_KEY": "test-brevo-key",
                    "BREVO_SENDER_EMAIL": "noreply@oprms.local",
                }
            )
            self.assertEqual(
                restricted_app.config["ONLY_ADMIN_EMAIL"],
                "rudradittyabhattacharjee777@gmail.com",
            )
            client = restricted_app.test_client()

            # Default demo admin account is deactivated and demoted
            old_admin_login = client.post(
                "/login",
                data={"identifier": "admin", "password": "Admin@123"},
                follow_redirects=True,
            )
            self.assertIn(b"deactivated", old_admin_login.data)

            # Even if someone manually sets Role='admin' and Active for another email in SQLite,
            # code enforcement blocks Admin Panel access.
            with restricted_app.app_context():
                db = get_db()
                db.execute(
                    "UPDATE users SET Role = 'admin', Account_Status = 'Active' WHERE Username = 'rudra'"
                )
                db.commit()

            rudra_admin_portal = client.post(
                "/admin/login",
                data={"identifier": "rudra", "password": "User@123"},
                follow_redirects=True,
            )
            self.assertIn(b"Only the authorized administrator can sign in here", rudra_admin_portal.data)

            rudra_login = client.post(
                "/login",
                data={"identifier": "rudra", "password": "User@123"},
                follow_redirects=True,
            )
            self.assertNotIn(b"Admin Panel", rudra_login.data)
            denied = client.get("/admin/", follow_redirects=True)
            self.assertIn(b"Administrator privileges required", denied.data)
            client.get("/logout")

            # Registering the designated ONLY_ADMIN_EMAIL grants sole admin privileges
            captured = []

            def fake_urlopen(req, timeout=15):
                otp, _ = self._extract_otp_from_request(req)
                captured.append(otp)
                return _FakeHTTPResponse()

            with patch("email_service.urllib.request.urlopen", side_effect=fake_urlopen):
                client.post(
                    "/register",
                    data={
                        "name": "Rudradittya Bhattacharjee",
                        "username": "rudradittyabhattacharjee777@gmail.com",
                        "email": "rudradittyabhattacharjee777@gmail.com",
                        "mobile_number": "9844444444",
                        "password": "MyAdminPassword123",
                        "confirm_password": "MyAdminPassword123",
                    },
                    follow_redirects=True,
                )
                client.post(
                    "/register/verify-otp",
                    data={"otp_code": captured[0]},
                    follow_redirects=True,
                )

            with restricted_app.app_context():
                db = get_db()
                admins = db.execute(
                    "SELECT Email FROM users WHERE Role = 'admin'"
                ).fetchall()
                self.assertEqual(
                    [row["Email"] for row in admins],
                    ["rudradittyabhattacharjee777@gmail.com"],
                )

            blocked_user_login = client.post(
                "/login",
                data={
                    "identifier": "rudradittyabhattacharjee777@gmail.com",
                    "password": "MyAdminPassword123",
                },
                follow_redirects=True,
            )
            self.assertIn(b"Admin Login panel", blocked_user_login.data)

            admin_login = client.post(
                "/admin/login",
                data={
                    "identifier": "rudradittyabhattacharjee777@gmail.com",
                    "password": "MyAdminPassword123",
                },
                follow_redirects=True,
            )
            self.assertIn(b"Administrator Dashboard", admin_login.data)
            self.assertIn(b"Admin Panel", admin_login.data)

            # Designated admin cannot accidentally change their email away from ONLY_ADMIN_EMAIL
            email_change = client.post(
                "/profile",
                data={
                    "action": "update_profile",
                    "name": "Rudradittya Bhattacharjee",
                    "email": "other@example.com",
                },
                follow_redirects=True,
            )
            self.assertIn(b"cannot be changed here", email_change.data)
        finally:
            if os.path.exists(db_path):
                os.remove(db_path)

    def test_13_mobile_number_registration_login_profile_and_recovery(self):
        captured = []

        def fake_urlopen(req, timeout=15):
            otp, payload = self._extract_otp_from_request(req)
            captured.append((otp, payload))
            return _FakeHTTPResponse()

        with patch("email_service.urllib.request.urlopen", side_effect=fake_urlopen):
            # Missing mobile number is rejected
            missing_mob = self.client.post(
                "/register",
                data={
                    "name": "Mobile User",
                    "username": "mobuser",
                    "email": "mobuser@oprms.local",
                    "mobile_number": "",
                    "password": "Password123",
                    "confirm_password": "Password123",
                },
                follow_redirects=True,
            )
            self.assertIn(b"All registration fields are required", missing_mob.data)

            # Invalid mobile rejected
            bad_mob = self.client.post(
                "/register",
                data={
                    "name": "Mobile User",
                    "username": "mobuser",
                    "email": "mobuser@oprms.local",
                    "mobile_number": "123",
                    "password": "Password123",
                    "confirm_password": "Password123",
                },
                follow_redirects=True,
            )
            self.assertIn(b"valid mobile number", bad_mob.data)
            self.assertEqual(len(captured), 0)

            # Valid mobile (with formatting) normalizes cleanly and registers after email OTP
            reg_ok = self.client.post(
                "/register",
                data={
                    "name": "Mobile User",
                    "username": "mobuser",
                    "email": "mobuser@oprms.local",
                    "mobile_number": "+91 98765-43210",
                    "password": "Password123",
                    "confirm_password": "Password123",
                },
                follow_redirects=True,
            )
            self.assertIn(b"Verify Your Email", reg_ok.data)
            self.client.post(
                "/register/verify-otp",
                data={"otp_code": captured[0][0]},
                follow_redirects=True,
            )

            # Duplicate mobile rejected
            dup_mob = self.client.post(
                "/register",
                data={
                    "name": "Other User",
                    "username": "otheruser",
                    "email": "other@oprms.local",
                    "mobile_number": "+919876543210",
                    "password": "Password123",
                    "confirm_password": "Password123",
                },
                follow_redirects=True,
            )
            self.assertIn(b"mobile number is already registered", dup_mob.data)

            # Standard /login accepts formatted mobile number
            mob_login = self._login("+91 98765 43210", "Password123")
            self.assertIn(b"Welcome back, Mobile User", mob_login.data)

            # Profile updates mobile number
            prof_upd = self.client.post(
                "/profile",
                data={
                    "action": "update_profile",
                    "name": "Mobile User",
                    "email": "mobuser@oprms.local",
                    "mobile_number": "9876500000",
                },
                follow_redirects=True,
            )
            self.assertIn(b"Profile updated successfully", prof_upd.data)
            self.client.get("/logout")

            # Forgot password using mobile number sends OTP to registered email
            rec_req = self.client.post(
                "/recover-password",
                data={"identifier": "98765 00000", "username": "mobuser"},
                follow_redirects=True,
            )
            self.assertIn(b"Verify OTP &amp; Reset Password", rec_req.data)
            self.assertEqual(len(captured), 2)
            self.assertEqual(captured[1][1]["to"][0]["email"], "mobuser@oprms.local")

            rec_ok = self.client.post(
                "/recover-password/verify",
                data={
                    "otp_code": captured[1][0],
                    "new_password": "NewMobilePass123",
                    "confirm_password": "NewMobilePass123",
                },
                follow_redirects=True,
            )
            self.assertIn(b"Password reset successfully", rec_ok.data)

            # Log in with updated mobile + new password
            new_mob_login = self._login("9876500000", "NewMobilePass123")
            self.assertIn(b"Welcome back, Mobile User", new_mob_login.data)
            self.client.get("/logout")

        # Admin login portal stays strictly by email/username (never mobile number)
        with self.app.app_context():
            db = get_db()
            db.execute(
                "UPDATE users SET Mobile_Number = '+919999988888' WHERE lower(Email) = 'admin@oprms.local'"
            )
            db.commit()
        admin_mob_denied = self._admin_login("+919999988888", "Admin@123")
        self.assertIn(b"Invalid username/email or password", admin_mob_denied.data)

    def test_14_admin_bootstrap_and_postgres_adapter(self):
        fd, db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            boot_app = create_app(
                {
                    "TESTING": True,
                    "DATABASE_PATH": db_path,
                    "DATABASE_URL": "",
                    "SECRET_KEY": "test-secret-boot",
                    "ONLY_ADMIN_EMAIL": "rudradittyabhattacharjee777@gmail.com",
                    "ONLY_ADMIN_NAME": "Rudradittya Bhattacharjee",
                    "ONLY_ADMIN_USERNAME": "rudradittya",
                    "ONLY_ADMIN_MOBILE": "+91 98765-43210",
                    "ONLY_ADMIN_PASSWORD": "BootAdmin@123",
                }
            )
            client = boot_app.test_client()

            # Admin exists immediately on startup without needing registration
            ok_login = client.post(
                "/admin/login",
                data={
                    "identifier": "rudradittyabhattacharjee777@gmail.com",
                    "password": "BootAdmin@123",
                },
                follow_redirects=True,
            )
            self.assertIn(b"Administrator Dashboard", ok_login.data)
            client.get("/logout")

            # Re-initializing with updated ONLY_ADMIN_PASSWORD updates password idempotently
            boot_app_v2 = create_app(
                {
                    "TESTING": True,
                    "DATABASE_PATH": db_path,
                    "DATABASE_URL": "",
                    "SECRET_KEY": "test-secret-boot",
                    "ONLY_ADMIN_EMAIL": "rudradittyabhattacharjee777@gmail.com",
                    "ONLY_ADMIN_PASSWORD": "BootAdmin@456",
                }
            )
            client_v2 = boot_app_v2.test_client()
            v2_login = client_v2.post(
                "/admin/login",
                data={"identifier": "rudradittya", "password": "BootAdmin@456"},
                follow_redirects=True,
            )
            self.assertIn(b"Administrator Dashboard", v2_login.data)
        finally:
            if os.path.exists(db_path):
                os.remove(db_path)

        # Verify SQL placeholder translation and lowercase Postgres row compatibility
        self.assertEqual(
            _translate_qmarks_to_pg("SELECT * FROM users WHERE Email = ? AND Bio LIKE '?'"),
            "SELECT * FROM users WHERE Email = %s AND Bio LIKE '?'",
        )
        self.assertEqual(
            _translate_qmarks_to_pg("SELECT 100% FROM ratings WHERE Rating_Value = ?"),
            "SELECT 100%% FROM ratings WHERE Rating_Value = %s",
        )

        pg_row = _CompatRow(
            ["product_id", "product_name", "category_name", "price"],
            [1, "Headphones", "Electronics", 29990.0],
        )
        self.assertEqual(pg_row[0], 1)
        self.assertEqual(pg_row["Product_Name"], "Headphones")
        self.assertEqual(pg_row["product_name"], "Headphones")
        self.assertEqual(dict(pg_row)["Category_Name"], "Electronics")

        # Verify _PostgresConnection executes translated SQL and extracts lastrowid from RETURNING
        recorded = {}

        class _FakeRawCursor:
            description = [("rating_id",), ("rating_value",)]

            def execute(self, sql, params):
                recorded["sql"] = sql
                recorded["params"] = params

            def fetchone(self):
                return (42, 5)

            def fetchall(self):
                return [(42, 5)]

        class _FakeRawConn:
            def cursor(self):
                return _FakeRawCursor()

            def commit(self):
                recorded["committed"] = True

            def rollback(self):
                recorded["rolled_back"] = True

            def close(self):
                recorded["closed"] = True

        pg_conn = _PostgresConnection(_FakeRawConn())
        cur = pg_conn.execute(
            "INSERT INTO ratings (User_ID, Product_ID, Rating_Value, Rating_Date) VALUES (?, ?, ?, ?)",
            (2, 1, 5, "2026-12-14 00:00:00"),
        )
        self.assertIn("%s, %s, %s, %s", recorded["sql"])
        self.assertTrue(recorded["sql"].endswith("RETURNING *"))
        self.assertEqual(cur.lastrowid, 42)


if __name__ == "__main__":
    unittest.main(verbosity=2)
