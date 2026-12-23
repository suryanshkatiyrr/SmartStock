# SmartStock – Inventory & Billing Management System

SmartStock is a multi-user, full-stack web application and Progressive Web App (PWA) built with **Python 3, Flask, Flask-SQLAlchemy, PostgreSQL / SQLite, Flask-Login, Bootstrap 5, and Chart.js**. Designed for small shops, retail stores, and local businesses, it gives each registered shop owner an isolated workspace for inventory management, automatic stock tracking, POS billing, printable PDF invoicing, and exportable business analytics.

---

## Key Features

- **Multi-User Accounts & Strict Data Isolation**
  - Shop owners register separate accounts via `/register` with optional shop/business name
  - Password hashing via `Werkzeug`, session management via `Flask-Login`, and site-wide CSRF protection via `Flask-WTF`
  - Every product, category, customer, purchase, sale, sale return, invoice, stock movement, report, and store setting is scoped to `user_id` with route-level ownership checks
- **Automatic Stock Management**
  - Automatic stock deduction on sales with insufficient-stock prevention
  - Purchase Entry module (`/purchases/new`) for receiving supplier shipments
  - Sale Return processing (`/invoices/<id>/return`) that restores inventory atomically
  - Manual stock adjustments (damaged, lost, cycle-count corrections) and complete `StockMovement` audit history
  - Configurable Low-Stock and Out-of-Stock alert thresholds
- **Progressive Web App (PWA)**
  - Web App Manifest (`/manifest.webmanifest`), `192x192` and `512x512` icons, and root-scoped Service Worker (`/sw.js`)
  - Safe static app-shell caching with strict exclusion of all authenticated/private routes, invoices, and exports
  - Installable on desktop and mobile browsers (`Install App` button when supported)

---

## Local Installation & Execution

### 1. Navigate to the Project Directory

```powershell
cd "C:\Users\Windows 10\.gemini\antigravity\scratch\smartstock"
```

### 2. Create and Activate a Virtual Environment

**Windows (PowerShell):**
```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
```

**macOS / Linux:**
```bash
python3 -m venv venv
source venv/bin/activate
```

### 3. Install Dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure Environment Variables (Optional)

Copy `.env.example` to `.env` and customize `SECRET_KEY` (never commit `.env` to Git):

```bash
cp .env.example .env
```

### 5. Run Locally

```bash
python run.py
```

Open `http://127.0.0.1:5000` and click **Create Shop Account** (`/register`).

### Production Start Command (Linux / Render)

```bash
gunicorn --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 120 run:app
```

---

## Migrating Existing SQLite Data to PostgreSQL

Your local database at `instance/smartstock.db` is preserved untouched. Once you have a PostgreSQL `DATABASE_URL` (for example from Render PostgreSQL):

```bash
python scripts/migrate_sqlite_to_postgres.py --source instance/smartstock.db --target "postgresql://USER:PASSWORD@HOST:5432/DBNAME"
```

The script creates the PostgreSQL schema, copies all records in foreign-key order while preserving `user_id` isolation, and resets PostgreSQL ID sequences.

---

## Deploying to Render via GitHub

1. **Push your repository to GitHub:**
   ```bash
   git init
   git add .
   git commit -m "Prepare SmartStock for Render deployment and PWA"
   git branch -M main
   git remote add origin https://github.com/<your-username>/smartstock.git
   git push -u origin main
   ```
   *(Verify `.gitignore` excludes `.env`, `venv/`, `.venv/`, and `instance/` so no local secrets or SQLite files are pushed.)*

2. **Option A — Deploy with Render Blueprint (`render.yaml`):**
   - In the Render Dashboard, click **New +** -> **Blueprint**.
   - Connect your GitHub `smartstock` repository. Render reads `render.yaml`, provisions a free **PostgreSQL** database (`smartstock-db`) and free **Web Service** (`smartstock`), generates `SECRET_KEY`, and injects `DATABASE_URL` automatically.

3. **Option B — Manual Render Setup:**
   - Create a free **PostgreSQL** database on Render and copy its **Internal Database URL**.
   - Create a **New Web Service** connected to your GitHub repo:
     - **Runtime:** `Python 3`
     - **Build Command:** `pip install -r requirements.txt`
     - **Start Command:** `gunicorn --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 120 run:app`
     - **Health Check Path:** `/health`
   - Add Environment Variables:
     - `FLASK_ENV` = `production`
     - `FLASK_DEBUG` = `0`
     - `SESSION_COOKIE_SECURE` = `1`
     - `SECRET_KEY` = *(generate a strong random 64-char secret)*
     - `DATABASE_URL` = *(paste the Render PostgreSQL Internal Database URL)*

4. **Optional Data Migration:**
   - If migrating existing local SQLite data to Render PostgreSQL, run `scripts/migrate_sqlite_to_postgres.py` from your machine against Render's **External Database URL** before creating new accounts on the live site.

---

## Running the Automated Test Suite

```bash
pytest -v
```
