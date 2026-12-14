# BIJOY VPS Hosting — Universal Runtime Edition

Railway/Nixpacks Flask dashboard for project uploads, browser code editing, per-project process controls, logs and ecosystem package installation.

## Deploy
1. Push the complete project folder to GitHub and deploy it on Railway using Nixpacks.
2. Set `OWNER_USER`, `OWNER_PASS` and a long random `SECRET_KEY` in Railway Variables before making the panel public. Do not use the development defaults.
3. Attach a Railway persistent volume if uploaded projects and generated data must survive container replacement. Mount it at the app data path only after configuring the app to use that mount.
4. Keep one Gunicorn worker because process tracking and logs are held in memory.

## Languages / entry files
- Python: `.py` — private `.venv`; `requirements.txt` or installable `pyproject.toml`.
- JavaScript: `.js`, `.mjs`, `.cjs` — Node.js / npm; `package.json`.
- PHP: `.php` — PHP CLI; `composer.json` / Composer.
- Ruby: `.rb` — Ruby; `Gemfile` / Bundler.
- Go: `.go` — `go run`; `go.mod` modules.
- Java: `.java` — JDK source-file mode (Java 11+).
- Rust: `.rs` — `rustc` for a single file, or Cargo when `Cargo.toml` exists.
- C / C++: `.c`, `.cc`, `.cpp` — compiled with GCC/G++.
- Shell: `.sh` — Bash.

## Automatic dependency installation
When Start is pressed, the panel checks these manifests and installs their dependencies before launching the selected entry file: `requirements.txt` / `pyproject.toml`, `package.json`, `composer.json`, `Gemfile`, `go.mod`, and `Cargo.toml`. The project page also offers a package installer for `pip install`, `npm install`, `composer require`, `bundle add`, `go get`, and `cargo add`.

## OS-level packages
`apt install`, `sudo`, kernel modules, system services, Docker-in-Docker and privileged operations are not supported by a normal Railway app container. Add supported Nix packages to `nixpacks.toml` under `phases.setup.nixPkgs` and redeploy. The included list is a best-effort common toolchain; if a Nix package name is unavailable for the selected builder, remove or replace that package and redeploy. This is build-time installation, not a button that can grant root access at runtime.

## Important limits and security
- This supports common bot/script runtimes, not literally every programming language, binary, system daemon or hosting model.
- Multiple long-running bot processes can consume the service's shared CPU/RAM. Railway plan limits, sleep/restart behavior, networking and storage rules still apply.
- Railway normally exposes one public HTTP port per service. Running a script does not automatically give every project its own public website/domain/port. Separate public web apps need a reverse proxy or separate Railway services.
- Uploaded code runs with the same OS permissions as the dashboard process. Project folders and virtual environments are not secure sandboxes. Only allow trusted users to upload/run code. Do not offer public multi-tenant arbitrary-code execution without per-project container isolation, quotas, network restrictions, and hardened authentication.
- Binary files cannot be edited in the browser. UTF-8 text editor limit: 5 MB.
- Runtime-installed packages, uploaded files, process state and logs may be lost when Railway replaces the container unless persistent storage is correctly configured. Process state/logs are in memory and clear on restart.
