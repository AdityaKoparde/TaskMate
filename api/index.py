#!/usr/bin/env python3
"""TaskMate backend. Serves the website and a JSON API backed by SQLite.
Uses only Python's standard library, so there is nothing to install.
Run:  python server.py   then open http://localhost:8000
"""
import hashlib, hmac, json, os, re, secrets, smtplib, sqlite3, threading, time
from email.message import EmailMessage
from datetime import date
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = "/tmp/taskmate.db" if os.environ.get("VERCEL") else os.path.join(BASE, "taskmate.db")
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", 8000))
APP_URL = os.environ.get("APP_URL", f"http://localhost:{PORT}").rstrip("/")  # used in reset-email links
SECURE_COOKIE = os.environ.get("SECURE") == "1" or bool(os.environ.get("VERCEL"))
SESSION_SECONDS = 30 * 24 * 3600
# Only these files are ever served, so server.py and the database stay private
STATIC = {"/": "index.html", "/index.html": "index.html", "/style.css": "style.css", "/script.js": "script.js"}
MIME = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8"}
PRIORITIES = {"Low", "Medium", "High"}
TYPES = {"Assignment", "Homework", "Exam", "Project", "Personal"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
failed_logins = {}  # (ip, email) -> list of timestamps, used to slow down password guessing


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


def hash_password(password, salt):
    """Slow, salted hash so stolen databases can't reveal passwords."""
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def too_many(key, limit=5):
    """True if this key made `limit` attempts in the last 15 minutes."""
    recent = [t for t in failed_logins.get(key, []) if t > time.time() - 900]
    failed_logins[key] = recent
    return len(recent) >= limit


def note_attempt(key):
    failed_logins.setdefault(key, []).append(time.time())


def send_reset_email(email, link):
    """Email the reset link via SMTP. Without SMTP_HOST set, print it to the console instead."""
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
    except Exception as err:  # never crash the server because of email problems
        print("[TaskMate] Could not send reset email:", err, flush=True)


def clean_task(t):
    """Validate one task from the browser. Returns a DB row tuple or None."""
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


class Handler(BaseHTTPRequestHandler):
    server_version = "TaskMate"

    # ---------- helpers ----------
    def send_json(self, status, obj, set_cookie=None):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if set_cookie:
            self.send_header("Set-Cookie", set_cookie)
        self.end_headers()
        self.wfile.write(body)

    def fail(self, status, message):
        self.send_json(status, {"error": message})

    def read_json(self):
        """Read a JSON object body. Sends an error and returns None if invalid."""
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
            return self.fail(403, "Cross-site request blocked.")
        if "application/json" not in self.headers.get("Content-Type", ""):
            return self.fail(415, "Expected JSON.")
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length > 1_000_000:
                return self.fail(413, "Request too large.")
            data = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, UnicodeDecodeError):
            return self.fail(400, "Invalid JSON.")
        return data if isinstance(data, dict) else self.fail(400, "Invalid JSON.")

    def session_cookie(self, token, max_age):
        extra = "; Secure" if SECURE_COOKIE else ""
        return f"session={token}; HttpOnly; SameSite=Lax; Path=/; Max-Age={max_age}{extra}"

    def current_user(self, con):
        try:
            jar = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        except cookies.CookieError:
            return None
        if "session" not in jar:
            return None
        return con.execute(
            "SELECT u.id, u.name, u.email FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.token_hash = ? AND s.expires > ?",
            (hash_token(jar["session"].value), int(time.time()))).fetchone()

    def start_session(self, con, user_id):
        token = secrets.token_urlsafe(32)
        con.execute("DELETE FROM sessions WHERE expires < ?", (int(time.time()),))
        con.execute("INSERT INTO sessions VALUES (?, ?, ?)", (hash_token(token), int(time.time()) + SESSION_SECONDS, user_id))
        con.commit()
        return self.session_cookie(token, SESSION_SECONDS)

    # ---------- API ----------
    def api(self, method, path):
        con = db()
        try:
            if (method, path) == ("POST", "/api/signup"):
                return self.signup(con)
            if (method, path) == ("POST", "/api/login"):
                return self.login(con)
            if (method, path) == ("POST", "/api/logout"):
                jar = cookies.SimpleCookie(self.headers.get("Cookie", ""))
                if "session" in jar:
                    con.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(jar["session"].value),))
                    con.commit()
                return self.send_json(200, {"ok": True}, self.session_cookie("", 0))
            if (method, path) == ("POST", "/api/forgot"):
                return self.forgot(con)
            if (method, path) == ("POST", "/api/reset"):
                return self.reset(con)
            user = self.current_user(con)
            if not user:
                return self.fail(401, "Please log in.")
            if (method, path) == ("GET", "/api/me"):
                return self.send_json(200, {"user": {"name": user["name"], "email": user["email"]}})
            if (method, path) == ("GET", "/api/tasks"):
                rows = con.execute("SELECT * FROM tasks WHERE user_id = ?", (user["id"],)).fetchall()
                tasks = [{**{k: r[k] for k in ("id", "title", "description", "subject", "due", "priority", "type", "created")},
                          "done": bool(r["done"])} for r in rows]
                return self.send_json(200, {"tasks": tasks})
            if (method, path) == ("PUT", "/api/tasks"):
                return self.save_tasks(con, user)
            if (method, path) == ("POST", "/api/account/delete"):
                return self.delete_account(con, user)
            self.fail(404, "Not found.")
        finally:
            con.close()

    def signup(self, con):
        d = self.read_json()
        if d is None:
            return
        name = str(d.get("name", "")).strip()[:50]
        email = str(d.get("email", "")).strip().lower()[:254]
        password = str(d.get("password", ""))
        if not name:
            return self.fail(400, "Please enter your name.")
        if not EMAIL_RE.match(email):
            return self.fail(400, "Please enter a valid email address.")
        if not 8 <= len(password) <= 200:
            return self.fail(400, "Password must be at least 8 characters.")
        salt = os.urandom(16)
        try:
            cur = con.execute("INSERT INTO users (name, email, salt, pw_hash, created) VALUES (?,?,?,?,?)",
                              (name, email, salt, hash_password(password, salt), int(time.time())))
            con.commit()
        except sqlite3.IntegrityError:
            return self.fail(409, "An account with this email already exists.")
        self.send_json(201, {"user": {"name": name, "email": email}}, self.start_session(con, cur.lastrowid))

    def client_ip(self):
    fwd = self.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[0].strip()
    addr = getattr(self, "client_address", None)
    return addr[0] if addr else "unknown"

    def login(self, con):
        d = self.read_json()
        if d is None:
            return
        email = str(d.get("email", "")).strip().lower()[:254]
        password = str(d.get("password", ""))[:200]
        key = (self.client_ip(), email)
        recent = [t for t in failed_logins.get(key, []) if t > time.time() - 900]
        if len(recent) >= 5:
            return self.fail(429, "Too many attempts. Try again in 15 minutes.")
        user = con.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        # Always hash, even for unknown emails, so timing doesn't reveal which accounts exist
        attempt = hash_password(password, user["salt"] if user else b"0" * 16)
        if not user or not hmac.compare_digest(attempt, user["pw_hash"]):
            failed_logins[key] = recent + [time.time()]
            return self.fail(401, "Incorrect email or password.")
        failed_logins.pop(key, None)
        self.send_json(200, {"user": {"name": user["name"], "email": user["email"]}}, self.start_session(con, user["id"]))

    def save_tasks(self, con, user):
        d = self.read_json()
        if d is None:
            return
        items = d.get("tasks")
        if not isinstance(items, list) or len(items) > 1000:
            return self.fail(400, "Invalid task list.")
        rows = {}
        for item in items:
            row = clean_task(item) if isinstance(item, dict) else None
            if row is None:
                return self.fail(400, "One of the tasks is invalid.")
            rows[row[0]] = row
        with con:  # one transaction: all tasks saved or none
            con.execute("DELETE FROM tasks WHERE user_id = ?", (user["id"],))
            con.executemany("INSERT INTO tasks (id, user_id, title, description, subject, due, priority, type, done, created) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?)", [(r[0], user["id"]) + r[1:] for r in rows.values()])
        self.send_json(200, {"ok": True, "count": len(rows)})

    def forgot(self, con):
        """Create a one-hour, single-use reset token and email the link."""
        d = self.read_json()
        if d is None:
            return
        email = str(d.get("email", "")).strip().lower()[:254]
        key = ("forgot", self.client_ip())
        if too_many(key):
            return self.fail(429, "Too many requests. Try again in 15 minutes.")
        note_attempt(key)
        user = con.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if user:
            token = secrets.token_urlsafe(32)
            con.execute("DELETE FROM reset_tokens WHERE user_id = ? OR expires < ?", (user["id"], int(time.time())))
            con.execute("INSERT INTO reset_tokens VALUES (?, ?, ?)", (hash_token(token), int(time.time()) + 3600, user["id"]))
            con.commit()
            # Token goes after "#" so it never reaches server logs; sent in a thread so timing doesn't reveal accounts
            threading.Thread(target=send_reset_email, args=(email, f"{APP_URL}/#reset={token}"), daemon=True).start()
        self.send_json(200, {"ok": True})  # same answer whether or not the email exists

    def reset(self, con):
        """Set a new password using a reset token, then log the user out everywhere."""
        d = self.read_json()
        if d is None:
            return
        password = str(d.get("password", ""))
        if not 8 <= len(password) <= 200:
            return self.fail(400, "Password must be at least 8 characters.")
        row = con.execute("SELECT user_id FROM reset_tokens WHERE token_hash = ? AND expires > ?",
                          (hash_token(str(d.get("token", ""))), int(time.time()))).fetchone()
        if not row:
            return self.fail(400, "This reset link is invalid or has expired. Please request a new one.")
        salt = os.urandom(16)
        with con:
            con.execute("UPDATE users SET salt = ?, pw_hash = ? WHERE id = ?", (salt, hash_password(password, salt), row["user_id"]))
            con.execute("DELETE FROM reset_tokens WHERE user_id = ?", (row["user_id"],))
            con.execute("DELETE FROM sessions WHERE user_id = ?", (row["user_id"],))
        self.send_json(200, {"ok": True})

    def delete_account(self, con, user):
        """Permanently delete the account (and, by cascade, its tasks and sessions) after a password check."""
        d = self.read_json()
        if d is None:
            return
        key = ("delete", user["id"])
        if too_many(key):
            return self.fail(429, "Too many attempts. Try again in 15 minutes.")
        row = con.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
        if not hmac.compare_digest(hash_password(str(d.get("password", ""))[:200], row["salt"]), row["pw_hash"]):
            note_attempt(key)
            return self.fail(403, "Incorrect password.")
        con.execute("DELETE FROM users WHERE id = ?", (user["id"],))
        con.commit()
        self.send_json(200, {"ok": True}, self.session_cookie("", 0))

    # ---------- HTTP verbs ----------
    def do_GET(self):
        path = urlsplit(self.path).path
        if path.startswith("/api/"):
            return self.api("GET", path)
        name = STATIC.get(path)
        if not name:
            return self.fail(404, "Not found.")
        with open(os.path.join(BASE, name), "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", MIME[os.path.splitext(name)[1]])
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.api("POST", urlsplit(self.path).path)

    def do_PUT(self):
        self.api("PUT", urlsplit(self.path).path)


if __name__ == "__main__":
    init_db()
    print(f"TaskMate running at http://{'localhost' if HOST == '127.0.0.1' else HOST}:{PORT}  (Ctrl+C to stop)")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
    
init_db()
handler = Handler
init_db()

class handler(Handler):
    pass

