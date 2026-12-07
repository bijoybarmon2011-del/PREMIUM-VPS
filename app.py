"""
Pro VPS Panel - BIJOY PRIVATE WEB HOSTING 
Owner: @OWNER_BIJOY
"""
import os, sys, json, time, uuid, shutil, subprocess, threading, signal, secrets, shlex, zipfile, stat
from collections import deque
from pathlib import Path, PurePosixPath
from functools import wraps
from flask import (
    Flask, request, redirect, url_for, session,
    render_template, jsonify, Response, send_from_directory, abort
)
from werkzeug.utils import secure_filename

APP_DIR = Path(__file__).parent
DATA_DIR = APP_DIR / "data"
USERS_FILE = DATA_DIR / "users.json"
PRICING_FILE = DATA_DIR / "pricing.json"
FILES_ROOT = APP_DIR / "user_files"
DATA_DIR.mkdir(exist_ok=True)
FILES_ROOT.mkdir(exist_ok=True)

OWNER_USER = "adminbijoy"
OWNER_PASS = "bijoy2011"

DEFAULT_PRICING = {
    "currency": "₹",
    "contact": "Telegram: @OWNER_BIJOY",
    "plans": [
        {"name": "Starter", "duration": "24 Hours",  "price": "49",  "features": "1 file run, 512MB RAM, Real-time logs"},
        {"name": "Basic",   "duration": "7 Days",    "price": "199", "features": "Multi-file upload, pip/npm install, 24/7 uptime"},
        {"name": "Pro",     "duration": "30 Days",   "price": "599", "features": "Unlimited modules, Priority support, Auto-restart"},
        {"name": "Premium", "duration": "Lifetime",  "price": "1999","features": "All features, Custom domain, Dedicated help"},
    ],
}

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", secrets.token_hex(32))
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024  # 200MB upload

# ---------- storage ----------
_lock = threading.Lock()

def load_users():
    if not USERS_FILE.exists():
        return {}
    try:
        return json.loads(USERS_FILE.read_text())
    except Exception:
        return {}

def save_users(u):
    with _lock:
        USERS_FILE.write_text(json.dumps(u, indent=2))

def load_pricing():
    if not PRICING_FILE.exists():
        save_pricing(DEFAULT_PRICING)
        return DEFAULT_PRICING
    try:
        return json.loads(PRICING_FILE.read_text())
    except Exception:
        return DEFAULT_PRICING

def save_pricing(p):
    with _lock:
        PRICING_FILE.write_text(json.dumps(p, indent=2))

def user_dir(username):
    d = FILES_ROOT / username
    d.mkdir(parents=True, exist_ok=True)
    return d

# ---------- safe paths / project files ----------
MAX_ZIP_FILES = 2000
MAX_ZIP_UNPACKED = 500 * 1024 * 1024  # 500 MB expanded size


def safe_project_path(root, raw_name):
    """Resolve a user project path without allowing traversal outside its folder."""
    raw_name = str(raw_name or "").replace("\\", "/")
    rel = PurePosixPath(raw_name)
    if not raw_name or rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts):
        raise ValueError("Invalid file path")
    if rel.parts and ":" in rel.parts[0]:
        raise ValueError("Invalid file path")
    root = Path(root).resolve()
    target = root.joinpath(*rel.parts).resolve()
    if target != root and root not in target.parents:
        raise ValueError("Invalid file path")
    return target


def list_project_files(udir):
    found = []
    for path in Path(udir).rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(udir)
        if any(part in (".venv", "node_modules", "__pycache__") for part in rel.parts):
            continue
        found.append(rel.as_posix())
    return sorted(found)


def extract_project_zip(upload, udir):
    """Extract ZIP files safely; reject traversal, symlinks and ZIP bombs."""
    count = 0
    expanded = 0
    try:
        with zipfile.ZipFile(upload.stream) as archive:
            members = archive.infolist()
            if len(members) > MAX_ZIP_FILES:
                return False, f"ZIP has too many entries (limit {MAX_ZIP_FILES})"
            for info in members:
                if info.is_dir():
                    continue
                mode = (info.external_attr >> 16) & 0xFFFF
                if stat.S_ISLNK(mode):
                    return False, "ZIP symlinks are not allowed"
                try:
                    target = safe_project_path(udir, info.filename)
                except ValueError:
                    return False, f"Unsafe ZIP path: {info.filename}"
                expanded += info.file_size
                count += 1
                if expanded > MAX_ZIP_UNPACKED:
                    return False, "ZIP expanded size exceeds 500 MB limit"
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info, "r") as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
        if count == 0:
            return False, "ZIP archive contains no files"
        return True, f"Extracted {count} files successfully"
    except zipfile.BadZipFile:
        return False, "Invalid or damaged ZIP file"
    except Exception as exc:
        return False, f"ZIP extraction failed: {exc}"


# ---------- Python environment / package installer ----------
def user_python(udir):
    """Create and return a dedicated Python environment for this user's project."""
    env_dir = Path(udir) / ".venv"
    py = env_dir / "bin" / "python"
    if not py.exists():
        uv = shutil.which("uv")
        if uv:
            result = subprocess.run([uv, "venv", "--python", sys.executable, str(env_dir)],
                                    cwd=str(udir), capture_output=True, text=True, timeout=120)
            if result.returncode != 0:
                raise RuntimeError(result.stderr or result.stdout or "Could not create Python environment")
        else:
            result = subprocess.run([sys.executable, "-m", "venv", str(env_dir)],
                                    cwd=str(udir), capture_output=True, text=True, timeout=120)
            if result.returncode != 0:
                raise RuntimeError(result.stderr or result.stdout or "Could not create Python environment")
    if not py.exists():
        raise RuntimeError("Python environment was not created")
    return str(py)


def pip_command(python, args):
    uv = shutil.which("uv")
    if uv:
        return [uv, "pip", "install", "--python", python] + list(args)
    return [python, "-m", "pip", "install"] + list(args)


def install_python_requirements(username, logs=None, project_dir=None):
    udir = user_dir(username)
    project_dir = Path(project_dir or udir)
    req = project_dir / "requirements.txt"
    if not req.is_file():
        return True, "No requirements.txt found"
    py = user_python(udir)
    output = subprocess.run(pip_command(py, ["-r", str(req)]), cwd=str(project_dir),
                            capture_output=True, text=True, timeout=600)
    if logs is not None:
        for line in (output.stdout + "\n" + output.stderr).splitlines():
            if line.strip():
                logs.append("[dependencies] " + line)
    if output.returncode:
        return False, output.stderr or output.stdout or "Python dependency installation failed"
    return True, "Python dependencies installed"


# ---------- process manager ----------
PROCS = {}


def _reader(username, proc):
    buf = PROCS[username]["logs"]
    try:
        for line in iter(proc.stdout.readline, b""):
            txt = line.decode("utf-8", errors="replace").rstrip()
            buf.append(f"[{time.strftime('%H:%M:%S')}] {txt}")
    except Exception as e:
        buf.append(f"[reader-error] {e}")
    finally:
        buf.append(f"[exit] process ended with code {proc.poll()}")


def start_process(username, filename):
    stop_process(username)
    udir = user_dir(username)
    try:
        fpath = safe_project_path(udir, filename)
    except ValueError as exc:
        return False, str(exc)
    if not fpath.is_file():
        return False, "File not found"
    ext = fpath.suffix.lower()
    logs = deque(maxlen=2000)
    if ext == ".py":
        try:
            py = user_python(udir)
            ok, msg = install_python_requirements(username, logs, fpath.parent)
            if not ok:
                INSTALL_LOGS.setdefault(username, deque(maxlen=1000)).append("[dependency-error] " + str(msg))
                return False, "Dependency installation failed: " + str(msg)[-1200:]
            cmd = [py, "-u", str(fpath)]
        except Exception as exc:
            return False, f"Python setup failed: {exc}"
    elif ext in (".js", ".mjs", ".cjs"):
        if not shutil.which("node"):
            return False, "Node.js runtime is not installed on this Railway service"
        if (udir / "package.json").is_file() and not (udir / "node_modules").exists():
            npm = shutil.which("npm")
            if npm:
                dep = subprocess.run([npm, "install"], cwd=str(udir), capture_output=True,
                                     text=True, timeout=600)
                logs.extend(("[npm] " + x for x in (dep.stdout + "\n" + dep.stderr).splitlines() if x.strip()))
                if dep.returncode:
                    return False, "npm dependency installation failed: " + (dep.stderr or dep.stdout)[-1200:]
        cmd = [shutil.which("node"), str(fpath)]
    elif ext == ".sh":
        cmd = ["bash", str(fpath)]
    else:
        return False, f"Unsupported entry file type: {ext}"
    try:
        proc = subprocess.Popen(cmd, cwd=str(fpath.parent), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, bufsize=1)
    except FileNotFoundError as e:
        return False, f"Runtime not installed: {e}"
    logs.append(f"[start] {' '.join(cmd)}")
    PROCS[username] = {"proc": proc, "logs": logs, "file": filename}
    t = threading.Thread(target=_reader, args=(username, proc), daemon=True)
    t.start()
    PROCS[username]["thread"] = t
    return True, "started"


def stop_process(username):
    info = PROCS.get(username)
    if not info:
        return False
    p = info["proc"]
    if p.poll() is None:
        try:
            p.terminate()
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
        except Exception:
            pass
        info["logs"].append("[stop] process terminated")
    return True


def is_running(username):
    info = PROCS.get(username)
    return bool(info and info["proc"].poll() is None)


def get_logs(username):
    info = PROCS.get(username)
    if not info:
        return []
    return list(info["logs"])


# ---------- install module ----------
INSTALL_LOGS = {}


def run_install(username, command):
    try:
        parts = shlex.split(command)
    except ValueError as exc:
        return False, f"Invalid command: {exc}"
    if len(parts) < 2 or parts[1] != "install" or parts[0] not in ("pip", "pip3", "npm"):
        return False, "Use: pip install <package> OR npm install <package>"
    if parts[0] in ("pip", "pip3") and len(parts) < 3:
        return False, "Python package name or -r requirements.txt is required"
    if parts[0] == "npm" and len(parts) == 2 and not (user_dir(username) / "package.json").is_file():
        return False, "No package.json found; provide a package name"
    logs = INSTALL_LOGS.setdefault(username, deque(maxlen=1000))
    logs.append(f"[install] $ {command}")
    cwd = user_dir(username)

    def worker():
        try:
            if parts[0] in ("pip", "pip3"):
                py = user_python(cwd)
                args = parts[2:]
                # Keep package installation inside this user's dedicated environment.
                argv = pip_command(py, args)
            else:
                npm = shutil.which("npm")
                if not npm:
                    logs.append("[install-error] npm is not installed on this Railway service")
                    return
                argv = [npm, "install"] + parts[2:]
            p = subprocess.Popen(argv, cwd=str(cwd), stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT)
            for line in iter(p.stdout.readline, b""):
                logs.append(line.decode("utf-8", errors="replace").rstrip())
            code = p.wait()
            logs.append(f"[install] finished with code {code}")
        except subprocess.TimeoutExpired:
            logs.append("[install-error] Installation timed out")
        except Exception as e:
            logs.append(f"[install-error] {e}")
    threading.Thread(target=worker, daemon=True).start()
    return True, "installing"

# ---------- auth ----------
def is_owner():
    return session.get("role") == "owner"

def current_user():
    return session.get("username")

def user_valid(username):
    users = load_users()
    u = users.get(username)
    if not u:
        return False, "User not found"
    if u.get("expires_at") and time.time() > u["expires_at"]:
        del users[username]
        save_users(users)
        stop_process(username)
        return False, "Account expired"
    return True, u

def require_owner(f):
    @wraps(f)
    def w(*a, **kw):
        if not is_owner():
            return redirect(url_for("login"))
        return f(*a, **kw)
    return w

def require_user(f):
    @wraps(f)
    def w(*a, **kw):
        u = current_user()
        if not u or session.get("role") != "user":
            return redirect(url_for("login"))
        ok, _ = user_valid(u)
        if not ok:
            session.clear()
            return redirect(url_for("login"))
        return f(*a, **kw)
    return w

# ---------- routes ----------
@app.route("/")
def home():
    if is_owner():
        return redirect(url_for("owner_dashboard"))
    if current_user():
        return redirect(url_for("user_dashboard"))
    return redirect(url_for("landing"))

@app.route("/home")
def landing():
    return render_template("landing.html", pricing=load_pricing())

@app.route("/pricing")
def pricing_page():
    return render_template("pricing.html", pricing=load_pricing())

@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        u = request.form.get("username", "").strip()
        p = request.form.get("password", "")
        if u == OWNER_USER and p == OWNER_PASS:
            session.clear()
            session["role"] = "owner"
            session["username"] = u
            return redirect(url_for("owner_dashboard"))
        users = load_users()
        info = users.get(u)
        if info and info["password"] == p:
            ok, _ = user_valid(u)
            if not ok:
                error = "Account expired"
            else:
                session.clear()
                session["role"] = "user"
                session["username"] = u
                return redirect(url_for("user_dashboard"))
        else:
            error = "Invalid credentials"
    return render_template("login.html", error=error)

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("landing"))

@app.route("/auto/<token>")
def auto_login(token):
    users = load_users()
    for uname, info in users.items():
        if info.get("token") == token:
            ok, _ = user_valid(uname)
            if not ok:
                return "Account expired", 403
            session.clear()
            session["role"] = "user"
            session["username"] = uname
            return redirect(url_for("user_dashboard"))
    return "Invalid link", 404

# ---------- owner ----------
@app.route("/owner")
@require_owner
def owner_dashboard():
    users = load_users()
    now = time.time()
    changed = False
    for uname in list(users.keys()):
        if users[uname].get("expires_at") and now > users[uname]["expires_at"]:
            del users[uname]
            stop_process(uname)
            changed = True
    if changed:
        save_users(users)
    base = request.host_url.rstrip("/")
    return render_template("owner.html", users=users, now=now, base_url=base, pricing=load_pricing())

@app.route("/owner/create", methods=["POST"])
@require_owner
def owner_create():
    u = request.form.get("username", "").strip()
    p = request.form.get("password", "").strip()
    try:
        hours = float(request.form.get("hours", "24"))
    except ValueError:
        hours = 24
    if not u or not p:
        return redirect(url_for("owner_dashboard"))
    if u == OWNER_USER:
        return redirect(url_for("owner_dashboard"))
    users = load_users()
    users[u] = {
        "password": p,
        "created_at": time.time(),
        "expires_at": time.time() + hours * 3600 if hours > 0 else 0,
        "token": secrets.token_urlsafe(16),
    }
    save_users(users)
    user_dir(u)
    return redirect(url_for("owner_dashboard"))

@app.route("/owner/delete/<username>", methods=["POST"])
@require_owner
def owner_delete(username):
    users = load_users()
    if username in users:
        stop_process(username)
        del users[username]
        save_users(users)
        d = FILES_ROOT / username
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
    return redirect(url_for("owner_dashboard"))

@app.route("/owner/extend/<username>", methods=["POST"])
@require_owner
def owner_extend(username):
    try:
        hours = float(request.form.get("hours", "24"))
    except ValueError:
        hours = 24
    users = load_users()
    if username in users:
        base = max(users[username].get("expires_at") or time.time(), time.time())
        users[username]["expires_at"] = base + hours * 3600
        save_users(users)
    return redirect(url_for("owner_dashboard"))

@app.route("/owner/pricing", methods=["POST"])
@require_owner
def owner_pricing():
    pricing = load_pricing()
    pricing["currency"] = request.form.get("currency", "₹").strip() or "₹"
    pricing["contact"] = request.form.get("contact", "").strip()
    plans = []
    names = request.form.getlist("p_name")
    durs = request.form.getlist("p_duration")
    prices = request.form.getlist("p_price")
    feats = request.form.getlist("p_features")
    for i in range(len(names)):
        if not names[i].strip():
            continue
        plans.append({
            "name": names[i].strip(),
            "duration": durs[i].strip() if i < len(durs) else "",
            "price": prices[i].strip() if i < len(prices) else "0",
            "features": feats[i].strip() if i < len(feats) else "",
        })
    pricing["plans"] = plans
    save_pricing(pricing)
    return redirect(url_for("owner_dashboard") + "#pricing")

# ---------- user dashboard ----------
@app.route("/dashboard")
@require_user
def user_dashboard():
    u = current_user()
    users = load_users()
    info = users.get(u, {})
    udir = user_dir(u)
    files = list_project_files(udir)
    return render_template("user.html",
        username=u, info=info, files=files,
        running=is_running(u),
        running_file=(PROCS.get(u, {}).get("file") if is_running(u) else None),
        expires_at=info.get("expires_at", 0),
        now=time.time(),
    )

@app.route("/upload", methods=["POST"])
@require_user
def upload():
    u = current_user()
    udir = user_dir(u)
    files = request.files.getlist("files")
    for f in files:
        if not f or not f.filename:
            continue
        original = f.filename
        if original.lower().endswith(".zip"):
            ok, msg = extract_project_zip(f, udir)
            INSTALL_LOGS.setdefault(u, deque(maxlen=1000)).append("[upload] " + msg)
            if not ok:
                return msg, 400
            continue
        name = secure_filename(Path(original).name)
        if name:
            f.save(udir / name)
    return redirect(url_for("user_dashboard"))

@app.route("/file/delete/<path:name>", methods=["POST"])
@require_user
def file_delete(name):
    u = current_user()
    try:
        p = safe_project_path(user_dir(u), name)
    except ValueError:
        abort(400)
    if p.exists() and p.is_file():
        p.unlink()
    return redirect(url_for("user_dashboard"))

@app.route("/file/view/<path:name>")
@require_user
def file_view(name):
    u = current_user()
    try:
        p = safe_project_path(user_dir(u), name)
    except ValueError:
        abort(400)
    if not p.is_file():
        abort(404)
    return send_from_directory(str(p.parent), p.name, as_attachment=False)

@app.route("/server/start", methods=["POST"])
@require_user
def server_start():
    u = current_user()
    fname = request.form.get("file", "").strip()
    ok, msg = start_process(u, fname)
    return jsonify({"ok": ok, "msg": msg})

@app.route("/server/stop", methods=["POST"])
@require_user
def server_stop():
    u = current_user()
    stop_process(u)
    return jsonify({"ok": True})

@app.route("/server/restart", methods=["POST"])
@require_user
def server_restart():
    u = current_user()
    info = PROCS.get(u)
    fname = info["file"] if info else request.form.get("file", "").strip()
    if not fname:
        return jsonify({"ok": False, "msg": "no file"})
    stop_process(u)
    time.sleep(0.3)
    ok, msg = start_process(u, fname)
    return jsonify({"ok": ok, "msg": msg})

@app.route("/server/delete", methods=["POST"])
@require_user
def server_delete():
    u = current_user()
    stop_process(u)
    PROCS.pop(u, None)
    return jsonify({"ok": True})

@app.route("/logs")
@require_user
def logs_api():
    u = current_user()
    return jsonify({
        "running": is_running(u),
        "file": PROCS.get(u, {}).get("file"),
        "logs": get_logs(u),
        "install": list(INSTALL_LOGS.get(u, [])),
    })

@app.route("/install", methods=["POST"])
@require_user
def install():
    u = current_user()
    cmd = request.form.get("command", "").strip()
    ok, msg = run_install(u, cmd)
    return jsonify({"ok": ok, "msg": msg})

@app.route("/healthz")
def health():
    return "ok"

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
