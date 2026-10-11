/* TaskMate — Student Task Manager
   Plain JavaScript, data saved in the browser's LocalStorage. */

// ===== Settings you can customize =====
const APP_NAME = "TaskMate";
const SUBJECTS = ["Math", "Science", "English", "History", "Computer Science", "Other"];

const KEY_TASKS = "taskmate.tasks";
const KEY_PREFS = "taskmate.prefs";
const PRIORITY_ORDER = { High: 0, Medium: 1, Low: 2 };
const VIEW_TITLES = { all: "All Tasks", today: "Today", upcoming: "Upcoming", completed: "Completed" };

const $ = (id) => document.getElementById(id);

// ===== Storage =====
/** Read JSON from LocalStorage; return the fallback if missing or broken. */
function loadJSON(key, fallback) {
  try {
    const value = JSON.parse(localStorage.getItem(key));
    return value === null || value === undefined ? fallback : value;
  } catch (e) {
    return fallback;
  }
}

/** A saved task is valid only if it has the fields the app relies on. */
function isValidTask(t) {
  return t && typeof t.id === "string" && typeof t.title === "string" && isValidDate(t.due);
}

let tasks = [];
let currentUser = null;
let prefs = Object.assign({ theme: "light", welcomeDismissed: false }, loadJSON(KEY_PREFS, {}));
let currentView = "dashboard";
let pendingConfirm = null;

/** Talk to the backend. Throws an Error (with .status) if the request fails. */
async function api(path, method = "GET", body) {
  const res = await fetch(path, {
    method, credentials: "same-origin",
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) { const err = new Error(data.error || "Request failed"); err.status = res.status; throw err; }
  return data;
}

/** Save preferences on this device and sync tasks to the server (one request at a time). */
let saveChain = Promise.resolve();
function save() {
  try { localStorage.setItem(KEY_PREFS, JSON.stringify(prefs)); } catch (e) { /* ignore */ }
  if (!currentUser) return;
  const snapshot = JSON.parse(JSON.stringify({ tasks }));
  saveChain = saveChain
    .then(() => api("/api/tasks", "PUT", snapshot))
    .catch((err) => { if (err.status === 401) showAuth(); else showToast("Could not save to the server. Check your connection."); });
}

// ===== Date helpers (dates are stored as "YYYY-MM-DD") =====
function pad(n) { return String(n).padStart(2, "0"); }

/** Today's date in the user's local time as YYYY-MM-DD. */
function todayString() {
  const d = new Date();
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** True if the text is a real calendar date like 2026-03-09. */
function isValidDate(str) {
  if (typeof str !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(str)) return false;
  const [y, m, d] = str.split("-").map(Number);
  const date = new Date(y, m - 1, d);
  return date.getFullYear() === y && date.getMonth() === m - 1 && date.getDate() === d;
}

/** Whole days from today until the due date (negative = overdue). */
function daysUntil(str) {
  const [y, m, d] = str.split("-").map(Number);
  const [ty, tm, td] = todayString().split("-").map(Number);
  return Math.round((new Date(y, m - 1, d) - new Date(ty, tm - 1, td)) / 86400000);
}

function dueLabel(task) {
  const n = daysUntil(task.due);
  if (task.done) return "Completed";
  if (n < 0) return `${-n} day${n === -1 ? "" : "s"} overdue`;
  if (n === 0) return "Due today";
  if (n === 1) return "Due tomorrow";
  return `${n} days left`;
}

function formatDate(str) {
  const [y, m, d] = str.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

function isOverdue(task) { return !task.done && daysUntil(task.due) < 0; }

/** Escape text so user input can never be run as HTML. */
function escapeHTML(text) {
  return String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/** Create a unique id for a new task. */
function makeId() {
  return Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
}

// ===== Filtering, searching and sorting =====
/** Return tasks for the current view after applying search, filters and sort. */
function getVisibleTasks() {
  const search = $("fSearch").value.trim().toLowerCase();
  const subject = $("fSubject").value;
  const priority = $("fPriority").value;
  const status = $("fStatus").value;
  const sort = $("fSort").value;

  const list = tasks.filter((t) => {
    if (currentView === "today" && t.due !== todayString()) return false;
    if (currentView === "upcoming" && (t.done || daysUntil(t.due) <= 0)) return false;
    if (currentView === "completed" && !t.done) return false;
    if (search && !(t.title + " " + (t.description || "")).toLowerCase().includes(search)) return false;
    if (subject && t.subject !== subject) return false;
    if (priority && t.priority !== priority) return false;
    if (status === "completed" && !t.done) return false;
    if (status === "pending" && t.done) return false;
    if (status === "overdue" && !isOverdue(t)) return false;
    return true;
  });

  list.sort((a, b) => {
    if (sort === "priority") return PRIORITY_ORDER[a.priority] - PRIORITY_ORDER[b.priority] || a.due.localeCompare(b.due);
    if (sort === "created") return (b.created || 0) - (a.created || 0);
    return a.due.localeCompare(b.due);
  });
  return list;
}

// ===== Rendering =====
function render() {
  renderStats();
  renderDeadlines();
  renderSubjectProgress();
  if (currentView !== "dashboard") renderTaskList();
  $("welcomeCard").hidden = !(tasks.length === 0 && !prefs.welcomeDismissed);
}

/** Update the statistics, progress bar and motivational message. */
function renderStats() {
  const total = tasks.length;
  const done = tasks.filter((t) => t.done).length;
  const overdue = tasks.filter(isOverdue).length;
  const today = tasks.filter((t) => t.due === todayString()).length;
  const percent = total ? Math.round((done / total) * 100) : 0;

  $("sTotal").textContent = total;
  $("sDone").textContent = done;
  $("sPending").textContent = total - done;
  $("sOverdue").textContent = overdue;
  $("sToday").textContent = today;
  $("pctText").textContent = percent + "%";
  $("pctFill").style.width = percent + "%";
  $("pctBar").setAttribute("aria-valuenow", percent);

  let message = "Add your first task and start strong.";
  if (total > 0) {
    if (percent === 100) message = "Everything is done. Enjoy the break you earned!";
    else if (percent >= 75) message = "Almost there. Finish the last few tasks!";
    else if (percent >= 40) message = "Good momentum. Keep it going!";
    else if (percent > 0) message = "Nice start. One task at a time.";
    else message = "Pick one task and begin. The first step is the hardest.";
  }
  $("motivation").textContent = message;
}

/** Show the next pending deadlines, soonest first. */
function renderDeadlines() {
  const upcoming = tasks.filter((t) => !t.done).sort((a, b) => a.due.localeCompare(b.due)).slice(0, 6);
  $("deadlines").innerHTML = upcoming.length
    ? upcoming.map((t) => `<li><span>${escapeHTML(t.title)}</span>
        <span class="tag ${isOverdue(t) ? "late" : ""}">${dueLabel(t)}</span></li>`).join("")
    : '<li class="muted">No pending deadlines.</li>';
}

/** Show a completion bar for each subject that has tasks. */
function renderSubjectProgress() {
  const subjects = [...new Set(tasks.map((t) => t.subject))];
  $("subjectProgress").innerHTML = subjects.length
    ? subjects.map((s) => {
        const group = tasks.filter((t) => t.subject === s);
        const done = group.filter((t) => t.done).length;
        const pct = Math.round((done / group.length) * 100);
        return `<div class="subj"><div class="row"><span>${escapeHTML(s)}</span><span>${done}/${group.length}</span></div>
          <div class="bar"><i style="width:${pct}%"></i></div></div>`;
      }).join("")
    : '<p class="muted">Subjects appear here once you add tasks.</p>';
}

/** Draw the task cards (or an empty state) for the current view. */
function renderTaskList() {
  const list = getVisibleTasks();
  $("taskList").innerHTML = list.map((t) => `
    <article class="task ${t.done ? "done" : ""} ${isOverdue(t) ? "overdue" : ""} ${t.priority === "High" ? "high" : ""}" data-id="${t.id}">
      <input type="checkbox" ${t.done ? "checked" : ""} data-action="toggle" aria-label="Mark ${escapeHTML(t.title)} as ${t.done ? "incomplete" : "complete"}">
      <div class="task-body">
        <h4>${escapeHTML(t.title)}</h4>
        ${t.description ? `<p>${escapeHTML(t.description)}</p>` : ""}
        <div class="tags">
          <span class="tag">${escapeHTML(t.subject)}</span>
          <span class="tag">${escapeHTML(t.type)}</span>
          <span class="tag ${t.priority}">${t.priority} priority</span>
          <span class="tag">${formatDate(t.due)}</span>
          <span class="tag ${isOverdue(t) ? "late" : ""}">${dueLabel(t)}</span>
        </div>
      </div>
      <div class="task-actions">
        <button data-action="edit" aria-label="Edit ${escapeHTML(t.title)}">Edit</button>
        <button data-action="delete" aria-label="Delete ${escapeHTML(t.title)}">Delete</button>
      </div>
    </article>`).join("");

  $("emptyState").hidden = list.length > 0;
  if (list.length === 0) {
    const filtering = tasks.length > 0;
    $("emptyTitle").textContent = filtering ? "No matching tasks" : "No tasks yet";
    $("emptyText").textContent = filtering ? "Try changing the view, search or filters." : "Press “New task” to add your first assignment.";
  }
}

// ===== Navigation =====
function showView(view) {
  currentView = view;
  document.querySelectorAll("#nav button").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  $("dashboard").hidden = view !== "dashboard";
  $("tasksView").hidden = view === "dashboard";
  if (view !== "dashboard") $("viewTitle").textContent = VIEW_TITLES[view];
  render();
}

// ===== Task form (add and edit) =====
function openTaskForm(task) {
  $("taskForm").reset();
  $("titleError").hidden = $("dueError").hidden = true;
  $("dialogTitle").textContent = task ? "Edit task" : "New task";
  $("taskId").value = task ? task.id : "";
  if (task) {
    $("fTitle").value = task.title;
    $("fDesc").value = task.description || "";
    $("fSubjectInput").value = task.subject;
    $("fDue").value = task.due;
    $("fPriorityInput").value = task.priority;
    $("fType").value = task.type;
  } else {
    $("fDue").value = todayString();
  }
  $("taskDialog").showModal();
  $("fTitle").focus();
}

/** Validate the form, then create a new task or update an existing one. */
function handleSubmit(event) {
  event.preventDefault();
  const title = $("fTitle").value.trim();
  const due = $("fDue").value;
  $("titleError").hidden = !!title;
  $("dueError").hidden = isValidDate(due);
  if (!title) { $("titleError").textContent = "Please enter a task title."; $("fTitle").focus(); return; }
  if (!isValidDate(due)) { $("dueError").textContent = "Please choose a valid due date."; $("fDue").focus(); return; }

  const fields = {
    title,
    description: $("fDesc").value.trim(),
    subject: $("fSubjectInput").value,
    due,
    priority: $("fPriorityInput").value,
    type: $("fType").value,
  };
  const id = $("taskId").value;
  if (id) {
    Object.assign(tasks.find((t) => t.id === id), fields);
    showToast("Task updated");
  } else {
    tasks.push({ id: makeId(), done: false, created: Date.now(), ...fields });
    showToast("Task added");
  }
  save();
  $("taskDialog").close();
  render();
}

// ===== Task actions =====
function toggleTask(id) {
  const task = tasks.find((t) => t.id === id);
  if (!task) return;
  task.done = !task.done;
  save(); render();
  showToast(task.done ? "Task completed" : "Task marked as pending");
}

function deleteTask(id) {
  tasks = tasks.filter((t) => t.id !== id);
  save(); render();
  showToast("Task deleted");
}

/** Open the confirmation dialog; run onYes only if the user agrees. */
function confirmAction(message, onYes) {
  $("confirmText").textContent = message;
  pendingConfirm = onYes;
  $("confirmDialog").showModal();
}

// ===== Toast message =====
let toastTimer;
function showToast(message) {
  const el = $("toast");
  el.textContent = message;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 2200);
}

// ===== Theme =====
function applyTheme() {
  document.documentElement.dataset.theme = prefs.theme;
  $("themeBtn").textContent = prefs.theme === "dark" ? "☀" : "☾";
}

// ===== Setup =====
function fillSelect(select, items, firstOption) {
  select.innerHTML = (firstOption ? `<option value="">${firstOption}</option>` : "") +
    items.map((s) => `<option>${escapeHTML(s)}</option>`).join("");
}

function init() {
  fillSelect($("fSubject"), SUBJECTS, "All");
  fillSelect($("fSubjectInput"), SUBJECTS);
  document.title = APP_NAME + " — Student Task Manager";
  applyTheme();

  $("nav").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) showView(b.dataset.view); });
  $("addBtn").addEventListener("click", () => openTaskForm());
  $("startBtn").addEventListener("click", () => openTaskForm());
  $("dismissWelcome").addEventListener("click", () => { prefs.welcomeDismissed = true; save(); render(); });
  $("cancelBtn").addEventListener("click", () => $("taskDialog").close());
  $("taskForm").addEventListener("submit", handleSubmit);
  $("themeBtn").addEventListener("click", () => { prefs.theme = prefs.theme === "dark" ? "light" : "dark"; save(); applyTheme(); });

  // Search and filters re-render the list on every change
  ["fSearch", "fSubject", "fPriority", "fStatus", "fSort"].forEach((id) => {
    $(id).addEventListener("input", renderTaskList);
  });

  // One listener handles checkbox / edit / delete clicks on every card
  $("taskList").addEventListener("click", (e) => {
    const actionEl = e.target.closest("[data-action]");
    const card = e.target.closest(".task");
    if (!actionEl || !card) return;
    const id = card.dataset.id;
    const action = actionEl.dataset.action;
    if (action === "toggle") toggleTask(id);
    if (action === "edit") openTaskForm(tasks.find((t) => t.id === id));
    if (action === "delete") confirmAction("Delete this task? This cannot be undone.", () => deleteTask(id));
  });

  $("clearBtn").addEventListener("click", () => {
    const count = tasks.filter((t) => t.done).length;
    if (!count) return showToast("No completed tasks to clear");
    confirmAction(`Remove ${count} completed task${count === 1 ? "" : "s"}?`, () => {
      tasks = tasks.filter((t) => !t.done);
      save(); render(); showToast("Completed tasks cleared");
    });
  });

  $("resetBtn").addEventListener("click", () => {
    confirmAction("Reset TaskMate? All tasks will be permanently deleted.", () => {
      tasks = [];
      prefs.welcomeDismissed = false;
      save(); render(); showToast("All data reset");
    });
  });

  $("confirmYes").addEventListener("click", () => {
    const action = pendingConfirm;
    pendingConfirm = null;
    $("confirmDialog").close();
    if (action) action();
  });
  $("confirmNo").addEventListener("click", () => { pendingConfirm = null; $("confirmDialog").close(); });

  $("authForm").addEventListener("submit", handleAuth);
  $("authSwitch").addEventListener("click", () => { if (location.hash) history.replaceState(null, "", location.pathname); setAuthMode(authMode === "login" ? "signup" : "login"); });
  $("logoutBtn").addEventListener("click", logout);
  $("forgotBtn").addEventListener("click", () => setAuthMode("forgot"));
  $("deleteBtn").addEventListener("click", () => { $("deleteForm").reset(); $("delError").hidden = true; $("deleteDialog").showModal(); $("delPass").focus(); });
  $("delCancel").addEventListener("click", () => $("deleteDialog").close());
  $("deleteForm").addEventListener("submit", handleDelete);
  boot();
}

// ===== Accounts =====
let authMode = "login";

/** Switch the auth form between "login", "signup", "forgot" and "reset". */
let resetToken = null;
function setAuthMode(mode) {
  authMode = mode;
  const text = {
    login: ["Welcome back", "Log in to pick up where you left off.", "Log in", "New here? Create an account"],
    signup: ["Create your account", "Your tasks will be saved to your account on any device.", "Sign up", "Have an account? Log in"],
    forgot: ["Reset your password", "Enter your email and we'll send you a reset link.", "Send reset link", "Back to log in"],
    reset: ["Choose a new password", "Use at least 8 characters.", "Save new password", "Back to log in"],
  }[mode];
  $("authTitle").textContent = text[0];
  $("authHint").textContent = text[1];
  $("authSubmit").textContent = text[2];
  $("authSwitch").textContent = text[3];
  $("nameRow").hidden = mode !== "signup";
  $("emailRow").hidden = mode === "reset";
  $("passRow").hidden = mode === "forgot";
  $("forgotBtn").hidden = mode !== "login";
  $("passLabel").textContent = mode === "reset" ? "New password" : "Password";
  $("aPass").autocomplete = mode === "login" ? "current-password" : "new-password";
  $("authError").hidden = $("authInfo").hidden = true;
  if (mode !== "reset") resetToken = null;
}

/** Show a green status message on the auth screen. */
function showAuthInfo(message) {
  $("authInfo").textContent = message;
  $("authInfo").hidden = false;
}

function showAuth(message) {
  currentUser = null;
  tasks = [];
  $("authScreen").hidden = false;
  $("aPass").value = "";
  if (message) { $("authError").textContent = message; $("authError").hidden = false; }
}

/** Load this user's tasks from the server and show the app. */
async function startSession(user) {
  currentUser = user;
  tasks = (await api("/api/tasks")).tasks.filter(isValidTask);
  $("userName").textContent = user.name;
  $("authScreen").hidden = true;
  showView("dashboard");
}

/** On page load: open the reset form for a reset link, else resume the session if the cookie is valid. */
async function boot() {
  const link = location.hash.match(/^#reset=([\w-]+)$/);
  if (link) {
    showAuth();
    resetToken = link[1];
    setAuthMode("reset");
    return;
  }
  try {
    await startSession((await api("/api/me")).user);
  } catch (e) {
    showAuth(e.status === 401 ? "" : "Cannot reach the server. Start it with: python server.py");
  }
}

async function handleAuth(event) {
  event.preventDefault();
  const email = $("aEmail").value;
  const password = $("aPass").value;
  $("authError").hidden = $("authInfo").hidden = true;
  try {
    if (authMode === "forgot") {
      await api("/api/forgot", "POST", { email });
      showAuthInfo("If an account exists for that email, a reset link is on its way. It works for 1 hour.");
    } else if (authMode === "reset") {
      await api("/api/reset", "POST", { token: resetToken, password });
      history.replaceState(null, "", location.pathname);
      $("authForm").reset();
      setAuthMode("login");
      showAuthInfo("Password updated. Log in with your new password.");
    } else {
      const body = { email, password };
      if (authMode === "signup") body.name = $("aName").value;
      const { user } = await api(authMode === "signup" ? "/api/signup" : "/api/login", "POST", body);
      $("authForm").reset();
      await startSession(user);
      showToast(authMode === "signup" ? "Account created" : "Logged in");
    }
  } catch (err) {
    $("authError").textContent = err.status ? err.message : "Cannot reach the server. Start it with: python server.py";
    $("authError").hidden = false;
  }
}

/** Permanently delete the account after the user re-enters their password. */
async function handleDelete(event) {
  event.preventDefault();
  $("delError").hidden = true;
  try {
    await saveChain;
    await api("/api/account/delete", "POST", { password: $("delPass").value });
    $("deleteDialog").close();
    showAuth();
    setAuthMode("login");
    showAuthInfo("Your account and all its tasks have been deleted.");
  } catch (err) {
    $("delError").textContent = err.status ? err.message : "Cannot reach the server.";
    $("delError").hidden = false;
  }
}

async function logout() {
  await saveChain;
  try { await api("/api/logout", "POST", {}); } catch (e) { /* already logged out */ }
  showAuth();
  setAuthMode("login");
}

init();
