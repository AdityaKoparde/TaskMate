import hashlib, hmac, os, re, secrets, smtplib, sqlite3, threading, time
from datetime import date
from email.message import EmailMessage
from urllib.parse import urlsplit
from flask import Flask, jsonify, make_response, request

app = Flask(__name__)

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = "/tmp/taskmate.db" if os.environ.get("VERCEL") else os.path.join(BASE, "taskmate.db")
PORT = int(os.environ.get("PORT", 8000))
APP_URL = os.environ.get("APP_URL", f"http://localhost:{PORT}").rstrip("/")
SECURE_COOKIE = os.environ.get("SECURE") == "1" or bool(os.environ.get("VERCEL"))
SESSION_SECONDS = 30 * 24 * 3600
PRIORITIES = {"Low", "Medium", "High"}
TYPES = {"Assignment", "Homework", "Exam", "Project", "Personal"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
failed_logins = {}


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def init_db():
    con = db()
    con.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT UNIQUE NOT NULL,
        salt BLOB NOT NULL, pw_hash BLOB NOT NULL, created INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY, expires INTEGER NOT NULL,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE);
    CREATE TABLE IF NOT EXISTS reset_tokens (
        token_hash TEXT PRIMARY KEY, expires INTEGER NOT NULL,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE);
    CREATE TABLE IF NOT EXISTS tasks (
        id TEXT NOT NULL, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        title TEXT NOT NULL, description TEXT, subject TEXT, due TEXT NOT NULL,
        priority TEXT, type TEXT, done INTEGER NOT NULL DEFAULT 0, created INTEGER,
        PRIMARY KEY (user_id, id));
    """)
    con.commit()
    con.close()


init_db()


def hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def too_many(key, limit=5):
    recent = [t for t in failed_logins.get(key, []) if t > time.time() - 900]
    failed_logins[key] = recent
    return len(recent) >= limit


def note_attempt(key):
    failed_logins.setdefault(key, []).append(time.time())


def client_ip():
    fwd = request.headers.get("X-Forwarded-For", "")
    return fwd.split(",")[0].strip() if fwd else (request.remote_addr or "unknown")


def send_reset_email(email, link):
    host = os.environ.get("SMTP_HOST")
    if not host:
        print(f"\n[TaskMate] Password reset link for {email} (valid 1 hour):\n  {link}\n", flush=True)
        return
    msg = EmailMessage()
    msg["Subject"] = "Reset your TaskMate password"
    msg["From"] = os.environ.get("SMTP_FROM") or os.environ.get("SMTP_USER", "")
    msg["To"] = email
    msg.set_content(f"Use this link to choose a new password (valid for 1 hour):\n\n{link}\n\n"
                    "If you didn't ask for this, you can ignore this email.")
    try:
        with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", 587)), timeout=15) as smtp:
            smtp.starttls()
            if os.environ.get("SMTP_USER"):
                smtp.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASSWORD", ""))
            smtp.send_message(msg)
    except Exception as err:
        print("[TaskMate] Could not send reset email:", err, flush=True)


def clean_task(t):
    try:
        tid = str(t["id"])
        title = str(t["title"]).strip()[:100]
        due = str(t["due"])
        date.fromisoformat(due)
        created = int(t.get("created") or 0)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if not title or not re.fullmatch(r"[\w-]{1,40}", tid) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", due):
        return None
    priority = t.get("priority") if t.get("priority") in PRIORITIES else "Medium"
    kind = t.get("type") if t.get("type") in TYPES else "Assignment"
    return (tid, title, str(t.get("description") or "")[:500], str(t.get("subject") or "Other")[:50],
            due, priority, kind, 1 if t.get("done") else 0, created)


def fail(status, message):
    resp = make_response(jsonify({"error": message}), status)
    resp.headers["Cache-Control"] = "no-store"
    return resp


def read_json():
    origin = request.headers.get("Origin")
    if origin and urlsplit(origin).netloc != request.headers.get("Host"):
        return None, fail(403, "Cross-site request blocked.")
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return None, fail(400, "Invalid JSON.")
    return data, None


def attach_session(resp, con, user_id):
    token = secrets.token_urlsafe(32)
    con.execute("DELETE FROM sessions WHERE expires < ?", (int(time.time()),))
    con.execute("INSERT INTO sessions VALUES (?, ?, ?)", (hash_token(token), int(time.time()) + SESSION_SECONDS, user_id))
    con.commit()
    resp.set_cookie("session", token, max_age=SESSION_SECONDS, httponly=True, samesite="Lax", secure=SECURE_COOKIE, path="/")
    return resp


def current_user(con):
    token = request.cookies.get("session")
    if not token:
        return None
    return con.execute(
        "SELECT u.id, u.name, u.email FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token_hash = ? AND s.expires > ?",
        (hash_token(token), int(time.time()))).fetchone()


@app.post("/api/signup")
def signup():
    d, err = read_json()
    if err:
        return err
    name = str(d.get("name", "")).strip()[:50]
    email = str(d.get("email", "")).strip().lower()[:254]
    password = str(d.get("password", ""))
    if not name:
        return fail(400, "Please enter your name.")
    if not EMAIL_RE.match(email):
        return fail(400, "Please enter a valid email address.")
    if not 8 <= len(password) <= 200:
        return fail(400, "Password must be at least 8 characters.")
    salt = os.urandom(16)
    con = db()
    try:
        cur = con.execute("INSERT INTO users (name, email, salt, pw_hash, created) VALUES (?,?,?,?,?)",
                          (name, email, salt, hash_password(password, salt), int(time.time())))
        con.commit()
        resp = make_response(jsonify({"user": {"name": name, "email": email}}), 201)
        return attach_session(resp, con, cur.lastrowid)
    except sqlite3.IntegrityError:
        return fail(409, "An account with this email already exists.")
    finally:
        con.close()


@app.post("/api/login")
def login():
    d, err = read_json()
    if err:
        return err
    email = str(d.get("email", "")).strip().lower()[:254]
    password = str(d.get("password", ""))[:200]
    key = (client_ip(), email)
    recent = [t for t in failed_logins.get(key, []) if t > time.time() - 900]
    if len(recent) >= 5:
        return fail(429, "Too many attempts. Try again in 15 minutes.")
    con = db()
    try:
        user = con.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        attempt = hash_password(password, user["salt"] if user else b"0" * 16)
        if not user or not hmac.compare_digest(attempt, user["pw_hash"]):
            failed_logins[key] = recent + [time.time()]
            return fail(401, "Incorrect email or password.")
        failed_logins.pop(key, None)
        resp = make_response(jsonify({"user": {"name": user["name"], "email": user["email"]}}), 200)
        return attach_session(resp, con, user["id"])
    finally:
        con.close()


@app.post("/api/logout")
def logout():
    token = request.cookies.get("session")
    if token:
        con = db()
        try:
            con.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))
            con.commit()
        finally:
            con.close()
    resp = make_response(jsonify({"ok": True}), 200)
    resp.set_cookie("session", "", max_age=0, httponly=True, samesite="Lax", secure=SECURE_COOKIE, path="/")
    return resp


@app.post("/api/forgot")
def forgot():
    d, err = read_json()
    if err:
        return err
    email = str(d.get("email", "")).strip().lower()[:254]
    key = ("forgot", client_ip())
    if too_many(key):
        return fail(429, "Too many requests. Try again in 15 minutes.")
    note_attempt(key)
    con = db()
    try:
        user = con.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if user:
            token = secrets.token_urlsafe(32)
            con.execute("DELETE FROM reset_tokens WHERE user_id = ? OR expires < ?", (user["id"], int(time.time())))
            con.execute("INSERT INTO reset_tokens VALUES (?, ?, ?)", (hash_token(token), int(time.time()) + 3600, user["id"]))
            con.commit()
            threading.Thread(target=send_reset_email, args=(email, f"{APP_URL}/#reset={token}"), daemon=True).start()
    finally:
        con.close()
    return jsonify({"ok": True})


@app.post("/api/reset")
def reset():
    d, err = read_json()
    if err:
        return err
    password = str(d.get("password", ""))
    if not 8 <= len(password) <= 200:
        return fail(400, "Password must be at least 8 characters.")
    con = db()
    try:
        row = con.execute("SELECT user_id FROM reset_tokens WHERE token_hash = ? AND expires > ?",
                          (hash_token(str(d.get("token", ""))), int(time.time()))).fetchone()
        if not row:
            return fail(400, "This reset link is invalid or has expired. Please request a new one.")
        salt = os.urandom(16)
        with con:
            con.execute("UPDATE users SET salt = ?, pw_hash = ? WHERE id = ?", (salt, hash_password(password, salt), row["user_id"]))
            con.execute("DELETE FROM reset_tokens WHERE user_id = ?", (row["user_id"],))
            con.execute("DELETE FROM sessions WHERE user_id = ?", (row["user_id"],))
        return jsonify({"ok": True})
    finally:
        con.close()


@app.get("/api/me")
def me():
    con = db()
    try:
        user = current_user(con)
        if not user:
            return fail(401, "Please log in.")
        return jsonify({"user": {"name": user["name"], "email": user["email"]}})
    finally:
        con.close()


@app.get("/api/tasks")
def get_tasks():
    con = db()
    try:
        user = current_user(con)
        if not user:
            return fail(401, "Please log in.")
        rows = con.execute("SELECT * FROM tasks WHERE user_id = ?", (user["id"],)).fetchall()
        tasks = [{**{k: r[k] for k in ("id", "title", "description", "subject", "due", "priority", "type", "created")},
                  "done": bool(r["done"])} for r in rows]
        return jsonify({"tasks": tasks})
    finally:
        con.close()


@app.put("/api/tasks")
def put_tasks():
    d, err = read_json()
    if err:
        return err
    items = d.get("tasks")
    if not isinstance(items, list) or len(items) > 1000:
        return fail(400, "Invalid task list.")
    rows = {}
    for item in items:
        row = clean_task(item) if isinstance(item, dict) else None
        if row is None:
            return fail(400, "One of the tasks is invalid.")
        rows[row[0]] = row
    con = db()
    try:
        user = current_user(con)
        if not user:
            return fail(401, "Please log in.")
        with con:
            con.execute("DELETE FROM tasks WHERE user_id = ?", (user["id"],))
            con.executemany("INSERT INTO tasks (id, user_id, title, description, subject, due, priority, type, done, created) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?)", [(r[0], user["id"]) + r[1:] for r in rows.values()])
        return jsonify({"ok": True, "count": len(rows)})
    finally:
        con.close()


@app.post("/api/account/delete")
def delete_account():
    d, err = read_json()
    if err:
        return err
    con = db()
    try:
        user = current_user(con)
        if not user:
            return fail(401, "Please log in.")
        key = ("delete", user["id"])
        if too_many(key):
            return fail(429, "Too many attempts. Try again in 15 minutes.")
        row = con.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
        if not hmac.compare_digest(hash_password(str(d.get("password", ""))[:200], row["salt"]), row["pw_hash"]):
            note_attempt(key)
            return fail(403, "Incorrect password.")
        con.execute("DELETE FROM users WHERE id = ?", (user["id"],))
        con.commit()
        resp = make_response(jsonify({"ok": True}), 200)
        resp.set_cookie("session", "", max_age=0, httponly=True, samesite="Lax", secure=SECURE_COOKIE, path="/")
        return resp
    finally:
        con.close()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=PORT)
