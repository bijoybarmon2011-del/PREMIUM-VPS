# BIJOY VPS Hosting — Project Edition

Railway-ready Flask dashboard. Each account can create multiple independent projects.
Each project has its own directory, Python virtual environment, package install logs,
runtime process, and real-time logs.

## Deploy
- Build: Nixpacks
- Start: `gunicorn -w 1 --threads 8 -b 0.0.0.0:$PORT app:app`
- Keep one Gunicorn worker: the process registry is in memory and child processes
  are managed by that worker.
- Set `SECRET_KEY` to a long random value.
- Set `OWNER_USER` and `OWNER_PASS` in Railway Variables before exposing the panel.
  Defaults are for first-time development only and should be changed immediately.

## Use
1. Sign in and create a project from the dashboard.
2. Open the project and upload files or a ZIP archive.
3. ZIP files are safely checked and extracted into that project's folder.
4. Start the project's `main.py`, `bot.py`, `.js`, `.mjs`, `.cjs`, or `.sh` entry file.
5. Install Python packages with `pip install package-name`. They go into that
   project's private `.venv`. Node packages are installed in that project's folder.
6. Use that project's own Start / Stop / Restart and Logs controls.

## Important limits
- Projects are logically separated by directories and virtual environments, not
  by OS-level security sandboxes. Do not offer execution to untrusted users on a
  public instance. Uploaded code can execute with the same operating-system
  permissions as the dashboard process.
- Railway is a container platform, not a dedicated VPS. CPU, RAM, storage, network,
  build/runtime availability, and plan limits apply. Too many or resource-heavy
  bots can still exhaust the service.
- Child processes run only while the Railway service instance is alive. Deployments,
  restarts, crashes, or instance replacement stop them. Persistent storage is needed
  for files that must survive redeployments.
- Some Python packages require system libraries or OS packages not present in the
  Railway image. Those packages cannot be guaranteed to install.
- The process registry and logs are in memory; a service restart clears process
  status/log history. Use a single Gunicorn worker as configured.
