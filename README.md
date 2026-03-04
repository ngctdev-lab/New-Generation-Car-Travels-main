# New Generation Car Travels

Flask + MongoDB operations system for car travel booking, fleet management, trips, payments, staff access, and analytics.

## Local Setup
```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Create a local `.env` from `.env.example` and set real values before production use.

## Environment Variables
- `APP_SECRET_KEY` (required in production)
- `MONGO_URI` (required in production)
- `MONGO_DB_NAME` (default: `New_Generation_Car_Travels`)
- `ADMIN_USERNAME` (default: `admin`)
- `ADMIN_PASSWORD` (required in production)
- `FLASK_DEBUG` (default: `false`)
- `PORT` (auto-set by Render)
- `SESSION_COOKIE_SECURE` (default: `true` in production)
- `SESSION_HOURS` (default: `12`)

## GitHub Readiness Checklist
1. Ensure `.env` is not committed (already ignored by `.gitignore`).
2. Keep secrets only in Render environment variables.
3. Commit these deployment files:
   - `Procfile`
   - `render.yaml`
   - `.env.example`
   - `.gitignore`
4. Push to your GitHub repository.

## Deploy on Render
### Option 1: Blueprint (recommended)
1. Push this repository to GitHub.
2. In Render, click **New +** -> **Blueprint**.
3. Select your repository; Render reads `render.yaml`.
4. Fill required secret values:
   - `MONGO_URI`
   - `ADMIN_PASSWORD`
5. Deploy.

### Option 2: Manual Web Service
1. Create a new **Web Service** from your GitHub repository.
2. Runtime: `Python`
3. Build command: `pip install -r requirements.txt`
4. Start command: `gunicorn --bind 0.0.0.0:$PORT app:app`
5. Add env vars listed above.
6. Health Check Path: `/healthz`
7. Do not set a custom `PORT` env var unless required; use Render's default.

## Routes
- Public: `/`, `/about`, `/contact`
- Admin: `/admin/login`, `/admin/dashboard`, `/admin/bookings`, `/admin/vehicles`, `/admin/drivers`, `/admin/trips`, `/admin/payments`, `/admin/customers`, `/admin/requests`, `/admin/analytics`
- Driver: `/driver/login`, `/driver/dashboard`
