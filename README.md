
Subscription tracker built with Flask + SQLite + Chart.js.

## Run locally (Windows)
```
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python app.py
```
Open http://127.0.0.1:5000, create an account, and add subscriptions.
(macOS/Linux: `source venv/bin/activate`)

## Deploy to GitHub + Render
1. `git init`, `git add .`, `git commit -m "SubWatch"`, push to a new GitHub repo.
2. On render.com: New > Web Service > connect the repo.
3. Build command: `pip install -r requirements.txt`  Start command: `gunicorn app:app`
4. Add environment variable `SECRET_KEY` (any long random string).
5. Note: Render's free disk is temporary, so SQLite data resets on redeploy. Add a persistent disk and set `DATA_DIR` to its mount path to keep data.
