# WorkTrack — Daily Work Update

A modern team work-progress web app built with Flask, SQLite, HTML, CSS, and vanilla JavaScript. Includes role-based login, CSRF protection, interactive dashboard analytics, daily work entries (auto-calculating upward/downward count ranges), search & filters, entry detail modal, team management & password resets, user profile/password settings, filtered CSV export, and light/dark mode.

## Requirements
- Python 3.10+
- Windows, macOS, or Linux

## Run locally (Windows PowerShell)
```powershell
cd worktrack_daily
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
py app.py
```

Open http://127.0.0.1:5000

## First-login accounts
The first run creates these accounts if they do not already exist:

| Role | Username | Initial password |
|---|---|---|
| Admin | `admin` | `Admin@12345` |
| Employee | `anjikesava` | `Team@12345` |
| Employee | `balaji` | `Team@12345` |

> **Important before making public:** Change all default passwords right after logging in (via **My account** and **Team members → Reset password**) or set `ADMIN_PASSWORD`, `ANJI_PASSWORD`, and `BALAJI_PASSWORD` in environment variables before first launch.

## Public Deployment Options

### Option 1: Free Hosting on Vercel
This project includes `vercel.json` and `api/index.py`:
1. Push the `worktrack_daily` folder to a GitHub repository.
2. Go to [vercel.com/new](https://vercel.com/new), import your repository, and click **Deploy**.
3. In **Project Settings → Environment Variables**, set:
   - `SECRET_KEY` = any long random string (required so login sessions persist across serverless calls)
   - `SESSION_COOKIE_SECURE` = `1`
   - `ADMIN_PASSWORD` = your custom admin password
   - `ALLOW_SIGNUP` = `1`
4. Redeploy once after adding environment variables and open `https://<your-project>.vercel.app/dashboard`.

> **Important Vercel note:** Vercel serverless uses an ephemeral `/tmp/worktrack.db` filesystem (data resets when serverless instances recycle, and background threads sleep between requests). For **permanent SQLite storage + 24/7 background email scheduler**, use Option 2 (Render with a persistent disk or PythonAnywhere).

### Option 2: Free 24/7 Cloud Hosting (Render)
This project includes `render.yaml`, `Procfile`, `wsgi.py`, and `requirements.txt` (with `gunicorn`):
1. Push `worktrack_daily` to a GitHub repository.
2. In [Render](https://render.com), click **New → Blueprint** (or **Web Service**) and connect your repo.
3. Render automatically reads `render.yaml`, installs dependencies, runs `gunicorn wsgi:app`, and checks `/health`.
4. Set `ADMIN_PASSWORD`, `ANJI_PASSWORD`, `BALAJI_PASSWORD` (and optionally `ALLOW_SIGNUP=1` if you want open registration) in Environment Variables.

> Note: On free ephemeral cloud tiers, attach a persistent disk (or use PostgreSQL / external DB path via `WORKTRACK_DB`) so SQLite data persists across restarts.

### Option 2: Docker
```bash
docker build -t worktrack-daily .
docker run -p 5000:5000 -e SECRET_KEY=your-secret -e SESSION_COOKIE_SECURE=0 worktrack-daily
```

### Option 3: Instant Public Tunnel from Local PC
Run the server locally (`waitress-serve --listen=127.0.0.1:5000 wsgi:app` or `python app.py`) and expose port `5000` with Cloudflare Tunnel (`cloudflared tunnel --url http://127.0.0.1:5000`) or `ssh -R 80:127.0.0.1:5000 nokey@localhost.run`.
