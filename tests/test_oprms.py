import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app import create_app
from database import get_db, calculate_product_stats


class OPRMSTestCase(unittest.TestCase):
    def setUp(self):
        self.db_fd, self.db_path = tempfile.mkstemp(suffix=".db")
        self.app = create_app(
            {
                "TESTING": True,
                "DATABASE_PATH": self.db_path,
                "SECRET_KEY": "test-secret",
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

    def test_01_home_page_and_seed_data(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Sony WH-1000XM5 Wireless Headphones", resp.data)
        self.assertIn(b"Highly Rated Products", resp.data)

    def test_02_registration_and_duplicate_prevention(self):
        resp = self.client.post(
            "/register",
            data={
                "name": "Test Student",
                "username": "student1",
                "email": "student1@oprms.local",
                "password": "Password123",
                "confirm_password": "Password123",
            },
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Registration successful", resp.data)

        dup = self.client.post(
            "/register",
            data={
                "name": "Test Student",
                "username": "student1",
                "email": "student1@oprms.local",
                "password": "Password123",
                "confirm_password": "Password123",
            },
            follow_redirects=True,
        )
        self.assertIn(b"already registered", dup.data)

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

        # Admin removes the flagged review
        self._login("admin", "Admin@123")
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

        self._login("admin", "Admin@123")
        csv_resp = self.client.get("/admin/report/csv")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn(b"Product_ID,Product_Name,Category", csv_resp.data)

        not_found = self.client.get("/product/9999")
        self.assertEqual(not_found.status_code, 404)
        self.assertIn(b"Product Not Found", not_found.data)


if __name__ == "__main__":
    unittest.main(verbosity=2)
