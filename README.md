# 📋 TaskMate

A lightweight, responsive student task management web application designed to organize assignments, track deadlines, and boost daily productivity. 

Built with a fast, zero-dependency Python backend and a clean, responsive native frontend, TaskMate includes secure user authentication, priority matrix tracking, and a built-in SQLite data store.

---

## ✨ Features

- **User Authentication:** Secure signup, login, and password reset handling with slow, salted password hashing (`PBKDF2-HMAC-SHA256`) and brute-force protection.
- **Task Management:** Create, update, complete, and categorize tasks by type (*Assignment, Homework, Exam, Project, Personal*).
- **Deadlines & Priorities:** Organizable time management backed by visual sorting (*Low, Medium, High* priority filters).
- **Zero Heavy Dependencies:** The backend runs entirely on Python's robust native standard library—meaning no bulky third-party backend frameworks to install.
- **Embedded Database:** Powered locally by a persistent SQLite data engine.

---

## 🛠️ Tech Stack

- **Frontend:** HTML5, CSS3 (Modern Responsive Flexbox/Grid), Vanilla JavaScript (ES6+).
- **Backend:** Python 3 (Native `http.server`, `ThreadingHTTPServer`, `sqlite3`).
- **Database:** SQLite.

---

## 🚀 Local Development

Since the backend relies entirely on the Python Standard Library, setting it up locally takes less than a minute.

### 1. Clone the Repository
```bash
git clone https://github.com/AdityaKoparde/TaskMate.git
cd TaskMate
```

### 2. Run the Server
Launch the script using Python:
```bash
python pythonserver.py
```

### 3. Open in Browser
Once the server starts up, navigate to:
```
http://localhost:8000
```

---

## 🌐 Production Deployment (Render)

This repository is optimized to deploy effortlessly as a **Web Service** on [Render](https://render.com/).

### Recommended Dashboard Settings

| Parameter | Configuration Value |
| :--- | :--- |
| **Runtime** | `Python` |
| **Build Command** | `pip install -r requirements.txt` |
| **Start Command** | `python pythonserver.py` |

### Required Environment Variables
To ensure the backend binds correctly to the open web fabric and secures state processing over HTTPS, add the following variables under the **Advanced** tab in your Render settings:

- `HOST`: `0.0.0.0`
- `SECURE`: `1`

---

## 🔒 Security Implementations

- **Password Protections:** Uses isolated, heavy-iteration salt routines to eliminate reverse database matching.
- **Session Handling:** Implements server-side stateless tracking paired with restricted `HttpOnly` and `SameSite=Lax` cookies to prevent XSS and cross-site scripting vulnerabilities.
- **Rate Limiting:** Tracks failed authentication requests globally to prevent brute-force dictionary attempts.