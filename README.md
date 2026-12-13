# Online Product Rating Management System (OPRMS)

A modular full-stack prototype built with **Python (Flask)**, **HTML/CSS**, and **SQLite** as per the OPRMS Software Requirements Specification (SRS v1.0) and Software Project Management Plan (SPMP v1.0).

## Implemented SRS Functionalities

1. **User Registration & Authentication (`3.2.1`)**: Account registration with email and mobile number validation plus Brevo email OTP verification, secure password hashing (`werkzeug.security`), standard user login via username, email, or mobile number (`/login`), separate administrator login (`/admin/login`), Brevo OTP-verified password recovery, and secure logout.
2. **User Profile Management (`3.2.2`)**: View/update profile details, change password, and view/mark-read in-app notifications.
3. **Product Viewing, Search & Filtering (`3.2.3`)**: Product catalog, detailed product pages, keyword search, category filtering, and minimum rating range filtering (5★, 4★+, 3★+).
4. **Product Rating Management (`3.2.4`)**: 1–5 star submission, strict range validation, one-user-one-rating policy (updates existing rating), rating deletion, automatic average recalculation, and 5-to-1 star distribution chart.
5. **Product Review Management (`3.2.5`)**: Written review submission paired with rating, editing, deleting, and sorting (most recent, highest rating, lowest rating).
6. **Review Moderation (`3.2.6`)**: Automated prohibited-word flagging, user review reporting, and administrator moderation queue to approve, dismiss, or remove violating reviews.
7. **Rating & Review History (`3.2.7`)**: Personal history table displaying Review ID, Product, Rating, Review Text, Date/Time, and Status, with filters by product, rating, and date.
8. **Product Rating Analysis (`3.2.8`)**: Overall average rating, star distribution statistics, Highly Rated Products (`>= 4.0`), and Low Rated Products (`< 3.0`).
9. **Admin Management & Reports (`3.2.9`)**: Role-protected admin panel for user activation/deactivation, adding/updating/removing products and categories, deleting invalid ratings, and exporting CSV summary reports.
10. **Notifications, Validation & Error Handling (`3.2.10`, `3.2.12`)**: In-app notifications on rating/review submission and moderation removal, flash feedback messages, duplicate prevention, and friendly 404/500 error pages.

## Brevo Email OTP Setup

Registration and password recovery send 6-digit verification OTP emails through Brevo's Transactional Email API (`v3/smtp/email`).

1. Copy `.env.example` to `.env` in the project root:
   ```bash
   copy .env.example .env
   ```
2. Add your Brevo credentials to `.env` (or set them as environment variables):
   - `BREVO_API_KEY`: Your Brevo API key from **Brevo Dashboard -> SMTP & API -> API Keys**.
   - `BREVO_SENDER_EMAIL`: A verified sender email address from **Brevo Dashboard -> Senders, Domains & Dedicated IPs -> Senders**.
   - `BREVO_SENDER_NAME` *(optional)*: Display name shown in emails (defaults to `OPRMS`).

> **Note:** Existing seeded standard user accounts (such as `rudra`) continue to log in directly with their passwords without needing OTP. Administrator access is restricted exclusively to `ONLY_ADMIN_EMAIL` (`rudradittyabhattacharjee777@gmail.com`).

## Render Deployment (Persistent Database & Auto-Created Admin)

Render's free web filesystem resets local SQLite (`oprms.db`) on redeploys or container restarts. To make both your **admin account** and **all data** permanent on Render, add these in **Render -> Service -> Environment**:

1. **Auto-create your sole Admin account on every startup:**
   - `ONLY_ADMIN_PASSWORD`: Your chosen password for `rudradittyabhattacharjee777@gmail.com`
   - `ONLY_ADMIN_USERNAME` *(optional, defaults to `rudradittya`)*
   - `ONLY_ADMIN_MOBILE` *(optional)*
2. **Persist all users, products, ratings, and reviews permanently (PostgreSQL):**
   - Create a free PostgreSQL database (on Render PostgreSQL or Neon) and set `DATABASE_URL` in Render's Environment Variables. When `DATABASE_URL` is set, OPRMS automatically uses PostgreSQL instead of local SQLite.

## How to Run Locally (Windows)

1. Install dependencies (if Flask is not already installed):
   ```bash
   pip install -r requirements.txt
   ```
2. Start the server:
   ```bash
   python app.py
   ```
   *(Or double-click `run_oprms.bat`)*
3. Open **http://127.0.0.1:5000** in your web browser.
4. Or open the live deployed site on Render: **https://oprms-i06e.onrender.com/**

## Demo Login Credentials

- **Standard User:** `rudra` / `User@123`
- **Administrator:** Restricted to `rudradittyabhattacharjee777@gmail.com` (`ONLY_ADMIN_EMAIL`)

## Running Automated Tests

```bash
python -m unittest discover -s tests -v
```
