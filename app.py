"""
BIJOY VPS Hosting - isolated per-project process manager.
Each user's projects have separate files, virtualenvs, logs and processes.
"""
import os, json, time, shutil, subprocess, threading, secrets, zipfile, re, sys, hashlib
from collections import deque
from pathlib import Path
from functools import wraps
from flask import Flask, request, redirect, url_for, session, render_template, jsonify, send_from_directory, abort
from werkzeug.utils import secure_filename

APP_DIR = Path(__file__).parent
DATA_DIR = APP_DIR / "data"
USERS_FILE = DATA_DIR / "users.json"
PRICING_FILE = DATA_DIR / "pricing.json"
FILES_ROOT = APP_DIR / "user_files"
DATA_DIR.mkdir(exist_ok=True)
FILES_ROOT.mkdir(exist_ok=True)

OWNER_USER = os.environ.get("OWNER_USER", "adminbijoy")
OWNER_PASS = os.environ.get("OWNER_PASS", "bijoy2011")
DEFAULT_PRICING = {
    "currency": "৳", "contact": "Telegram: @OWNER_BIJOY",
    "plans": [
        {"name":"Starter","duration":"24 Hours","price":"49","features":"Project hosting, real-time logs"},
        {"name":"Basic","duration":"7 Days","price":"199","features":"Multiple projects, package installer"},
        {"name":"Pro","duration":"30 Days","price":"599","features":"Multiple projects, separate environments"},
    ],
}
app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", secrets.token_hex(32))
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024
_lock = threading.RLock()

def load_json(path, default):
    try: return json.loads(path.read_text())
    except Exception: return default

def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(path)

def load_users(): return load_json(USERS_FILE, {})
def save_users(data): save_json(USERS_FILE, data)
def load_pricing():
    if not PRICING_FILE.exists(): save_json(PRICING_FILE, DEFAULT_PRICING)
    return load_json(PRICING_FILE, DEFAULT_PRICING)
def save_pricing(data): save_json(PRICING_FILE, data)

def safe_name(value):
    value = secure_filename(value or "").lower().strip("._-")
    return value[:48]

def user_dir(username):
    d = FILES_ROOT / safe_name(username)
    d.mkdir(parents=True, exist_ok=True)
    return d

def projects_dir(username):
    d = user_dir(username) / "projects"
    d.mkdir(parents=True, exist_ok=True)
    return d

def project_dir(username, project):
    slug = safe_name(project)
    if not slug: abort(400, "Invalid project name")
    base = projects_dir(username)
    d = (base / slug).resolve()
    if base.resolve() not in d.parents: abort(400)
    d.mkdir(parents=True, exist_ok=True)
    return d

def list_projects(username):
    base = projects_dir(username)
    result = []
    for p in sorted(base.iterdir()):
        if p.is_dir() and not p.name.startswith("."):
            result.append({"name": p.name, "running": is_running(username, p.name),
                           "file": PROCS.get((username,p.name),{}).get("file")})
    return result

# Process identity is (username, project), never just username.
PROCS = {}
INSTALL_LOGS = {}
def process_key(username, project): return (safe_name(username), safe_name(project))

def _reader(key, proc, logs):
    try:
        for line in iter(proc.stdout.readline, b""):
            logs.append(f"[{time.strftime('%H:%M:%S')}] " + line.decode("utf-8", "replace").rstrip())
    except Exception as e: logs.append(f"[reader-error] {e}")
    finally: logs.append(f"[exit] process ended with code {proc.poll()}")


def resolve_project_file(pdir, filename):
    rel = Path((filename or "").replace("\\", "/"))
    if rel.is_absolute() or ".." in rel.parts:
        return None
    target = (pdir / rel).resolve()
    if pdir.resolve() not in target.parents or not target.is_file():
        return None
    return target

def _run_setup_command(cmd, cwd, logs, label, timeout=900):
    logs.append(f"[{label}] {' '.join(map(str, cmd))}")
    try:
        cp = subprocess.Popen(cmd, cwd=str(cwd), stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, bufsize=1)
        for line in iter(cp.stdout.readline, ""):
            logs.append(line.rstrip())
        code = cp.wait(timeout=timeout)
        logs.append(f"[{label}] finished with code {code}")
        return code == 0
    except subprocess.TimeoutExpired:
        try: cp.kill()
        except Exception: pass
        logs.append(f"[{label}-error] timed out after {timeout} seconds")
        return False
    except Exception as e:
        logs.append(f"[{label}-error] {e}")
        return False

def _manifest_install(cmd, pdir, logs, label):
    return _run_setup_command(cmd, pdir, logs, label, timeout=1800)

def prepare_project_dependencies(pdir, logs):
    """Install project-local dependencies from common ecosystem manifests."""
    # Python: each project gets its own virtual environment.
    req = pdir / "requirements.txt"
    pyproject = pdir / "pyproject.toml"
    venv = pdir / ".venv"
    py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if req.is_file() or pyproject.is_file():
        source = req if req.is_file() else pyproject
        try: digest = hashlib.sha256(source.read_bytes()).hexdigest()
        except OSError as e:
            logs.append(f"[python-error] {e}"); return False, "Cannot read Python dependency manifest"
        marker = venv / ".python-deps.sha256"
        if not py.exists():
            if not _run_setup_command([sys.executable, "-m", "venv", str(venv)], pdir, logs, "venv"):
                return False, "Could not create Python virtual environment"
        if not marker.exists() or marker.read_text(errors="ignore").strip() != digest:
            if not _run_setup_command([str(py), "-m", "pip", "install", "--upgrade", "pip"], pdir, logs, "pip-upgrade"):
                return False, "Could not update pip"
            if req.is_file(): cmd = [str(py), "-m", "pip", "install", "-r", str(req)]
            else: cmd = [str(py), "-m", "pip", "install", "."]
            if not _run_setup_command(cmd, pdir, logs, "python-install"):
                return False, "Python dependency installation failed; check logs and manifest"
            marker.write_text(digest)

    # Node.js
    package = pdir / "package.json"
    if package.is_file():
        if not shutil.which("npm"):
            logs.append("[node-error] npm is unavailable in this host image")
            return False, "Node.js/npm is unavailable; redeploy with Node.js enabled"
        digest = hashlib.sha256(package.read_bytes()).hexdigest()
        marker = pdir / "node_modules" / ".bijoy-package.sha256"
        if not marker.exists() or marker.read_text(errors="ignore").strip() != digest:
            if not _manifest_install(["npm", "install"], pdir, logs, "npm-install"):
                return False, "Node dependencies failed; check package.json and logs"
            marker.parent.mkdir(exist_ok=True)
            marker.write_text(digest)

    # PHP / Composer
    composer = pdir / "composer.json"
    if composer.is_file():
        if not shutil.which("composer"):
            logs.append("[php-error] composer is not installed in this host image")
            return False, "Composer is unavailable; redeploy with Composer enabled"
        digest = hashlib.sha256(composer.read_bytes()).hexdigest()
        marker = pdir / "vendor" / ".bijoy-composer.sha256"
        if not marker.exists() or marker.read_text(errors="ignore").strip() != digest:
            if not _manifest_install(["composer", "install", "--no-interaction", "--prefer-dist"], pdir, logs, "composer-install"):
                return False, "Composer dependencies failed; check composer.json and logs"
            marker.parent.mkdir(exist_ok=True); marker.write_text(digest)

    # Ruby / Bundler
    gemfile = pdir / "Gemfile"
    if gemfile.is_file():
        if not shutil.which("bundle"):
            logs.append("[ruby-error] Bundler is not installed in this host image")
            return False, "Bundler is unavailable; redeploy with Ruby/Bundler enabled"
        digest = hashlib.sha256(gemfile.read_bytes()).hexdigest()
        marker = pdir / "vendor" / "bundle" / ".bijoy-gemfile.sha256"
        if not marker.exists() or marker.read_text(errors="ignore").strip() != digest:
            if not _manifest_install(["bundle", "install", "--path", "vendor/bundle"], pdir, logs, "bundle-install"):
                return False, "Ruby bundle install failed; check Gemfile and logs"
            marker.parent.mkdir(parents=True, exist_ok=True); marker.write_text(digest)

    # Go modules
    gomod = pdir / "go.mod"
    if gomod.is_file():
        digest = hashlib.sha256(gomod.read_bytes()).hexdigest()
        marker = pdir / "go.sum"
        if not marker.exists() or not marker.is_file():
            if not _manifest_install(["go", "mod", "download"], pdir, logs, "go-mod-download"):
                return False, "Go module download failed; check go.mod and logs"

    # Rust / Cargo
    cargo = pdir / "Cargo.toml"
    if cargo.is_file():
        digest = hashlib.sha256(cargo.read_bytes()).hexdigest()
        marker = pdir / "target" / ".bijoy-cargo.sha256"
        if not marker.exists() or marker.read_text(errors="ignore").strip() != digest:
            if not _manifest_install(["cargo", "build"], pdir, logs, "cargo-build"):
                return False, "Cargo build failed; check Cargo.toml and logs"
            marker.parent.mkdir(exist_ok=True); marker.write_text(digest)
    return True, "Dependencies ready"

def start_process(username, project, filename):
    key = process_key(username, project)
    pdir = project_dir(username, project)
    fpath = resolve_project_file(pdir, filename)
    if not fpath: return False, "Invalid file path or file not found"
    ext = fpath.suffix.lower()
    supported = (".py", ".js", ".mjs", ".cjs", ".sh", ".php", ".rb", ".go", ".java", ".c", ".cc", ".cpp", ".rs")
    if ext not in supported: return False, f"Unsupported entry file: {ext or 'no extension'}"
    setup_logs = INSTALL_LOGS.setdefault(key, deque(maxlen=1500))
    ready, message = prepare_project_dependencies(pdir, setup_logs)
    if not ready: return False, message
    venv = pdir / ".venv"
    py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    python_bin = str(py) if py.exists() else sys.executable
    if ext == ".py": cmd = [python_bin, "-u", str(fpath)]
    elif ext in (".js", ".mjs", ".cjs"): cmd = ["node", str(fpath)]
    elif ext == ".sh": cmd = ["bash", str(fpath)]
    elif ext == ".php": cmd = ["php", str(fpath)]
    elif ext == ".rb": cmd = ["ruby", str(fpath)]
    elif ext == ".go": cmd = ["go", "run", str(fpath)]
    elif ext == ".java": cmd = ["java", str(fpath)]  # Java source-file mode (JDK 11+)
    elif ext in (".c", ".cc", ".cpp"):
        compiler = "gcc" if ext == ".c" else "g++"
        binary = pdir / (".bijoy-runner" + (".exe" if os.name == "nt" else ""))
        compile_cmd = [compiler, str(fpath), "-O2", "-o", str(binary)]
        if not _run_setup_command(compile_cmd, pdir, setup_logs, "compile", timeout=600):
            return False, "Compilation failed; check install logs"
        cmd = [str(binary)]
    else:  # Rust source: prefer Cargo project, otherwise rustc single-file compile.
        if (pdir / "Cargo.toml").is_file(): cmd = ["cargo", "run"]
        else:
            binary = pdir / (".bijoy-rust" + (".exe" if os.name == "nt" else ""))
            if not _run_setup_command(["rustc", str(fpath), "-O", "-o", str(binary)], pdir, setup_logs, "rust-compile", timeout=600):
                return False, "Rust compilation failed; check install logs"
            cmd = [str(binary)]
    stop_process(username, project)
    logs = deque(maxlen=2500)
    try:
        proc = subprocess.Popen(cmd, cwd=str(pdir), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, bufsize=0, start_new_session=True)
    except FileNotFoundError as e: return False, f"Runtime/compiler unavailable: {e}"
    except Exception as e: return False, f"Could not start: {e}"
    with _lock: PROCS[key] = {"proc":proc, "logs":logs, "file":str(Path(filename)), "started":time.time()}
    threading.Thread(target=_reader, args=(key,proc,logs), daemon=True).start()
    logs.append(f"[start] project={project} command={' '.join(cmd)}")
    return True, "Project started"

def stop_process(username, project):
    key = process_key(username, project)
    with _lock: info = PROCS.get(key)
    if not info: return False
    proc = info["proc"]
    if proc.poll() is None:
        try:
            # terminate the process group so child processes are stopped too
            if hasattr(os, "killpg") and proc.pid:
                import signal
                os.killpg(proc.pid, signal.SIGTERM)
            else: proc.terminate()
            proc.wait(timeout=4)
        except Exception:
            try: proc.kill()
            except Exception: pass
        info["logs"].append("[stop] project process stopped")
    return True

def stop_user_projects(username):
    for p in list_projects(username): stop_process(username, p["name"])

def is_running(username, project):
    info = PROCS.get(process_key(username, project))
    return bool(info and info["proc"].poll() is None)

def get_logs(username, project):
    info = PROCS.get(process_key(username, project))
    return list(info["logs"]) if info else []

def install_project(username, project, command):
    """Run a supported ecosystem package manager inside this project only."""
    try: parts = __import__("shlex").split(command)
    except ValueError: return False, "Invalid command syntax"
    if not parts: return False, "Enter a package install command"
    if any(x in command for x in (";", "&&", "||", "`", "$(", ">", "<", "\n", "\r")):
        return False, "Shell operators are not allowed"
    manager = parts[0].lower()
    pdir = project_dir(username, project)
    logs = INSTALL_LOGS.setdefault(process_key(username,project), deque(maxlen=1500))
    if manager in ("pip", "pip3") and len(parts) >= 3 and parts[1] == "install":
        venv = pdir / ".venv"; py = venv / ("Scripts/python.exe" if os.name=="nt" else "bin/python")
        cmd = [sys.executable, "-m", "venv", str(venv)] if not py.exists() else None
        final = [str(py), "-m", "pip", "install"] + parts[2:]
        commands = ([cmd] if cmd else []) + [final]
    elif manager == "npm" and len(parts) >= 3 and parts[1] == "install":
        commands = [["npm", "install"] + parts[2:]]
    elif manager == "composer" and len(parts) >= 3 and parts[1] in ("require", "install"):
        commands = [["composer"] + parts[1:]]
    elif manager == "bundle" and len(parts) >= 2 and parts[1] in ("install", "add"):
        commands = [["bundle"] + parts[1:]]
    elif manager == "go" and len(parts) >= 3 and parts[1:3] == ["get", parts[2]]:
        commands = [["go", "get"] + parts[2:]]
    elif manager == "cargo" and len(parts) >= 3 and parts[1] == "add":
        commands = [["cargo", "add"] + parts[2:]]
    else:
        return False, "Supported: pip install PACKAGE, npm install PACKAGE, composer require VENDOR/PACKAGE, bundle add GEM, go get MODULE, cargo add CRATE. OS packages must be added at build time."
    logs.append("[install] " + command)
    def worker():
        for cmd in commands:
            if not _run_setup_command(cmd, pdir, logs, "package-install", timeout=1800):
                logs.append("[install-error] Package installation failed; see logs")
                return
        logs.append("[install] finished successfully")
    threading.Thread(target=worker,daemon=True).start()
    return True,"Package installation started in this project"

def safe_extract_zip(file_storage, destination):
    # Reject path traversal, symlinks and zip bombs by enforcing expanded size.
    total = 0
    file_storage.stream.seek(0)
    with zipfile.ZipFile(file_storage.stream) as zf:
        members = zf.infolist()
        if len(members) > 5000: raise ValueError("ZIP contains too many files")
        for info in members:
            name = info.filename.replace("\\","/")
            path = Path(name)
            mode = (info.external_attr >> 16) & 0o170000
            if path.is_absolute() or ".." in path.parts or mode == 0o120000:
                raise ValueError("Unsafe path or symlink in ZIP")
            total += info.file_size
            if total > 500 * 1024 * 1024: raise ValueError("Expanded ZIP exceeds 500MB")
        zf.extractall(destination)

def is_owner(): return session.get("role") == "owner"
def current_user(): return session.get("username")
def user_valid(username):
    users=load_users(); u=users.get(username)
    if not u: return False,"User not found"
    if u.get("expires_at") and time.time()>u["expires_at"]:
        stop_user_projects(username); del users[username]; save_users(users); return False,"Account expired"
    return True,u
def require_owner(f):
    @wraps(f)
    def w(*a,**kw):
        if not is_owner(): return redirect(url_for("login"))
        return f(*a,**kw)
    return w
def require_user(f):
    @wraps(f)
    def w(*a,**kw):
        u=current_user()
        if not u or session.get("role")!="user": return redirect(url_for("login"))
        ok,_=user_valid(u)
        if not ok: session.clear(); return redirect(url_for("login"))
        return f(*a,**kw)
    return w

@app.route("/")
def home():
    if is_owner(): return redirect(url_for("owner_dashboard"))
    if current_user(): return redirect(url_for("user_dashboard"))
    return redirect(url_for("landing"))
@app.route("/home")
def landing(): return render_template("landing.html",pricing=load_pricing())
@app.route("/pricing")
def pricing_page(): return render_template("pricing.html",pricing=load_pricing())
@app.route("/login",methods=["GET","POST"])
def login():
    error=None
    if request.method=="POST":
        u=request.form.get("username","").strip(); p=request.form.get("password","")
        if u==OWNER_USER and p==OWNER_PASS:
            session.clear(); session.update(role="owner",username=u); return redirect(url_for("owner_dashboard"))
        info=load_users().get(u)
        if info and info.get("password")==p:
            ok,_=user_valid(u)
            if ok:
                session.clear(); session.update(role="user",username=u); return redirect(url_for("user_dashboard"))
            error="Account expired"
        else: error="Invalid credentials"
    return render_template("login.html",error=error)
@app.route("/logout")
def logout(): session.clear(); return redirect(url_for("landing"))
@app.route("/auto/<token>")
def auto_login(token):
    for uname,info in load_users().items():
        if info.get("token")==token:
            ok,_=user_valid(uname)
            if not ok: return "Account expired",403
            session.clear(); session.update(role="user",username=uname); return redirect(url_for("user_dashboard"))
    return "Invalid link",404

@app.route("/owner")
@require_owner
def owner_dashboard():
    users=load_users(); now=time.time(); base=request.host_url.rstrip("/")
    return render_template("owner.html",users=users,now=now,base_url=base,pricing=load_pricing())
@app.route("/owner/create",methods=["POST"])
@require_owner
def owner_create():
    u=safe_name(request.form.get("username","")); p=request.form.get("password","").strip()
    try: hours=float(request.form.get("hours","24"))
    except ValueError: hours=24
    if not u or not p or u==OWNER_USER: return redirect(url_for("owner_dashboard"))
    users=load_users()
    users[u]={"password":p,"created_at":time.time(),"expires_at":time.time()+hours*3600 if hours>0 else 0,"token":secrets.token_urlsafe(24)}
    save_users(users); projects_dir(u)
    return redirect(url_for("owner_dashboard"))
@app.route("/owner/delete/<username>",methods=["POST"])
@require_owner
def owner_delete(username):
    username=safe_name(username); users=load_users()
    if username in users:
        stop_user_projects(username); del users[username]; save_users(users)
        shutil.rmtree(user_dir(username),ignore_errors=True)
    return redirect(url_for("owner_dashboard"))
@app.route("/owner/extend/<username>",methods=["POST"])
@require_owner
def owner_extend(username):
    try: hours=float(request.form.get("hours","24"))
    except ValueError: hours=24
    users=load_users()
    if username in users:
        base=max(users[username].get("expires_at") or time.time(),time.time())
        users[username]["expires_at"]=base+hours*3600; save_users(users)
    return redirect(url_for("owner_dashboard"))
@app.route("/owner/pricing",methods=["POST"])
@require_owner
def owner_pricing():
    pricing=load_pricing(); pricing["currency"]=request.form.get("currency","৳").strip() or "৳"
    pricing["contact"]=request.form.get("contact","").strip(); plans=[]
    for i,n in enumerate(request.form.getlist("p_name")):
        if n.strip():
            d=request.form.getlist("p_duration"); pr=request.form.getlist("p_price"); ft=request.form.getlist("p_features")
            plans.append({"name":n.strip(),"duration":d[i] if i<len(d) else "","price":pr[i] if i<len(pr) else "0","features":ft[i] if i<len(ft) else ""})
    pricing["plans"]=plans; save_pricing(pricing)
    return redirect(url_for("owner_dashboard")+"#pricing")

@app.route("/dashboard")
@require_user
def user_dashboard():
    u=current_user()
    return render_template("user.html",username=u,projects=list_projects(u))
@app.route("/project/create",methods=["POST"])
@require_user
def project_create():
    name=safe_name(request.form.get("name",""))
    if not name: return "Invalid project name",400
    p=project_dir(current_user(),name)
    (p/".keep").touch(exist_ok=True)
    return redirect(url_for("project_page",project=name))
@app.route("/project/<project>")
@require_user
def project_page(project):
    u=current_user(); pdir=project_dir(u,project)
    files=[]
    for f in pdir.rglob("*"):
        if f.is_file() and ".venv" not in f.parts:
            files.append(f.relative_to(pdir).as_posix())
    key=process_key(u,project)
    info=PROCS.get(key,{})
    return render_template("project.html",username=u,project=safe_name(project),files=sorted(files),
        running=is_running(u,project),running_file=info.get("file"),logs=get_logs(u,project))
@app.route("/project/<project>/upload",methods=["POST"])
@require_user
def project_upload(project):
    pdir=project_dir(current_user(),project)
    for f in request.files.getlist("files"):
        if not f or not f.filename: continue
        raw=f.filename.replace("\\","/")
        rel=Path(raw)
        if rel.is_absolute() or ".." in rel.parts: continue
        # browser uploads commonly include just basename; preserve safe relative folders
        parts=[secure_filename(x) for x in rel.parts if x not in ("",".")]
        if not parts: continue
        dest=pdir.joinpath(*parts); dest.parent.mkdir(parents=True,exist_ok=True); f.save(dest)
    zips=[f for f in request.files.getlist("files") if f and f.filename and f.filename.lower().endswith(".zip")]
    for f in zips:
        stage = pdir/(".extract-"+secrets.token_hex(4))
        try:
            # extract into a staging folder, then flatten a single top-level directory
            stage.mkdir()
            safe_extract_zip(f,stage)
            entries=list(stage.iterdir())
            source=entries[0] if len(entries)==1 and entries[0].is_dir() else stage
            for item in list(source.iterdir()):
                target=pdir/item.name
                if target.exists():
                    if target.is_dir(): shutil.rmtree(target)
                    else: target.unlink()
                shutil.move(str(item),str(target))
        except Exception as e:
            return f"ZIP extraction failed: {e}",400
        finally:
            shutil.rmtree(stage,ignore_errors=True)
    return redirect(url_for("project_page",project=project))

@app.route("/project/<project>/edit", methods=["GET", "POST"])
@require_user
def project_edit_file(project):
    pdir = project_dir(current_user(), project)
    filename = request.args.get("file", "") if request.method == "GET" else request.form.get("file", "")
    target = resolve_project_file(pdir, filename)
    if not target or ".venv" in target.parts or "node_modules" in target.parts:
        abort(404)
    if target.stat().st_size > 5 * 1024 * 1024:
        return "This file is larger than the 5 MB browser-editor limit. Edit it locally and upload again.", 413
    try:
        content = target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return "This file is binary or not UTF-8 text and cannot be edited in the browser.", 415
    saved = False
    if request.method == "POST":
        content = request.form.get("content", "")
        if len(content.encode("utf-8")) > 5 * 1024 * 1024:
            return "File exceeds the 5 MB editor limit.", 413
        target.write_text(content, encoding="utf-8")
        saved = True
    return render_template("editor.html", project=safe_name(project),
                           filename=Path(filename).as_posix(), content=content, saved=saved)

@app.route("/project/<project>/delete-file",methods=["POST"])
@require_user
def project_delete_file(project):
    pdir=project_dir(current_user(),project); rel=Path(request.form.get("file",""))
    target=(pdir/rel).resolve()
    if pdir.resolve() in target.parents and target.is_file() and ".venv" not in target.parts: target.unlink()
    return redirect(url_for("project_page",project=project))
@app.route("/project/<project>/delete",methods=["POST"])
@require_user
def project_delete(project):
    u=current_user(); name=safe_name(project); stop_process(u,name)
    shutil.rmtree(project_dir(u,name),ignore_errors=True)
    return redirect(url_for("user_dashboard"))
@app.route("/project/<project>/start",methods=["POST"])
@require_user
def project_start(project):
    ok,msg=start_process(current_user(),project,request.form.get("file","")); return jsonify(ok=ok,msg=msg)
@app.route("/project/<project>/stop",methods=["POST"])
@require_user
def project_stop(project):
    stop_process(current_user(),project); return jsonify(ok=True)
@app.route("/project/<project>/restart",methods=["POST"])
@require_user
def project_restart(project):
    info=PROCS.get(process_key(current_user(),project)); fname=info.get("file") if info else request.form.get("file","")
    if not fname: return jsonify(ok=False,msg="Choose an entry file first")
    ok,msg=start_process(current_user(),project,fname); return jsonify(ok=ok,msg=msg)
@app.route("/project/<project>/logs")
@require_user
def project_logs(project):
    key=process_key(current_user(),project)
    return jsonify(running=is_running(current_user(),project),file=PROCS.get(key,{}).get("file"),
                   logs=get_logs(current_user(),project),install=list(INSTALL_LOGS.get(key,[])))
@app.route("/project/<project>/install",methods=["POST"])
@require_user
def project_install(project):
    ok,msg=install_project(current_user(),project,request.form.get("command","").strip())
    return jsonify(ok=ok,msg=msg)
@app.route("/healthz")
def health(): return "ok"
if __name__=="__main__": app.run(host="0.0.0.0",port=int(os.environ.get("PORT",5000)))
