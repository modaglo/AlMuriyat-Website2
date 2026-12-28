# Al-Muriyat Equestrian Stable — Free-Tier Deployment Guide

This project separates the static **HTML5 / CSS3 / Vanilla JavaScript** frontend from the **Python / FastAPI / PostgreSQL** backend while preserving all original videos, photography, security protections, and booking rules.

> **Important:** Cloudflare Pages Free serves static files only and **cannot** run FastAPI or Argon2id. Deploy the frontend statically on **Cloudflare Pages Free** (or serve it directly from FastAPI via `public/`) while keeping FastAPI on **Render Hobby Free** and PostgreSQL on **Neon Free**. Never add a payment card or upgrade to a paid plan automatically.

## 1. Architecture Overview
- **Frontend (`frontend/`):** HTML5, CSS3, Vanilla JS (`config.js`, `common.js`, `intro.js`), original byte-for-byte videos & images. Deployable to **Cloudflare Pages Free** (`*.pages.dev`).
- **Same-origin fallback (`public/`):** Preserved untouched so **Render Free** can also serve both the frontend and API from one URL (`*.onrender.com`) without cross-origin cookies.
- **Backend (`backend/`):** Python 3.11+, FastAPI, SQLAlchemy, Alembic, Argon2id (`time_cost=2, memory_cost=65536 KiB, parallelism=2`).
- **Database:** **Neon Free PostgreSQL** (via `DATABASE_URL` + `psycopg` v3).

## 2. Backend Environment Variables (Render Dashboard)

**Required in Production:**
- `APP_ENV` = `production`
- `DATABASE_URL` = Your Neon Free PostgreSQL connection URL (`postgresql://...?sslmode=require`)
- `APP_SECRET_KEY` = Strong random secret (`>= 32` chars; `render.yaml` supports `generateValue: true`)
- `OWNER_PIN` = 6-digit numeric PIN for initial `OWNER_ADMIN` bootstrap (never committed to GitHub; never overwrites an existing owner's PIN on restart)

**Optional (safe defaults applied when missing or blank):**
- `CORS_ORIGINS` = Comma-separated allowed origins when hosting `frontend/` on Cloudflare Pages Free (e.g. `https://al-muriyat.pages.dev`). Leave blank for same-origin serving.
- `OWNER_PHONE` = Default `97822377`
- `COOKIE_SECURE` = Default `true` in production
- `SESSION_TTL_HOURS` = Default `72`
- `LOGIN_MAX_ATTEMPTS` = Default `5`
- `LOGIN_WINDOW_SECONDS` = Default `300`
- `LOGIN_LOCKOUT_SECONDS` = Default `600`
- `VIDEO_VERSION` = Default `1`
- `WHATSAPP_ENABLED` = Default `false` (official Meta WhatsApp Cloud API only; disabled by default)

**Start Command on Render:**
```bash
alembic upgrade head && uvicorn backend.main:app --host 0.0.0.0 --port $PORT
```

## 3. Static Frontend Deployment (Cloudflare Pages Free)
1. Set your Render backend URL in `frontend/assets/js/config.js`:
   ```js
   window.AM_CONFIG = { apiBaseUrl: "https://YOUR-SERVICE.onrender.com" };
   ```
2. On Render, set `CORS_ORIGINS=https://YOUR-PROJECT.pages.dev`.
3. In Cloudflare Pages, deploy the `frontend/` folder directly (no build command needed; `_redirects` handles `/about`, `/services`, `/login`, `/member`, and `/admin`).
   - *Cross-origin note:* Because modern browsers may block third-party cookies between `*.pages.dev` and `*.onrender.com` (especially on iOS Safari), **same-origin hosting via `public/` on Render Free** is the most reliable option for cookie-based authentication unless both services share a custom domain.

## 4. Free-Tier Limitations
- **Render Hobby Free:** Services spin down after inactivity; the first request after sleep may take 30–60 seconds to wake up. Ephemeral filesystem resets on deploy (all persistent data MUST live in Neon PostgreSQL).
- **Neon Free:** Subject to monthly compute-hour and storage limits; service pauses cleanly if free limits are reached (no automatic billing when no payment card is attached).
- **Cloudflare Pages Free:** Static asset bandwidth is generous, but the backend API remains on Render.

## 5. Preserved Business Rule Note (Booking Horizon)
The existing backend sets `DEFAULT_BOOKING_HORIZON_DAYS = 60` (configurable by the owner from the Admin Dashboard under Schedule Settings). This was preserved intentionally to avoid altering live backend rules without explicit approval.
