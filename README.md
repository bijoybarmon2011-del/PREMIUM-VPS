# Mini VPS Panel (Railway)

Ek chhota web-based VPS jaisa panel — Railway pe deploy hota hai. Owner users banata hai, har user apni Python / Node / Shell files upload, run, restart, stop kar sakta hai, modules install kar sakta hai, aur real-time logs dekh sakta hai.

## Owner credentials
- Username: `adminbijoy`
- Password: `bijoy2011`

## Deploy on Railway

1. Is `vps-panel/` folder ko ek naye GitHub repo ki **root** me push karo.
2. Railway → New Project → Deploy from GitHub repo → repo select karo.
3. Railway automatically `nixpacks.toml` se Python 3.11 + Node 20 install karega aur `Procfile` se gunicorn start karega.
4. Settings → Networking → **Generate Domain**.
5. Domain pe jao, `@OWNER_BIJOY` se login karo.

## Features

**Owner:**
- Naye users banao (username, password, expiry hours)
- Har user ka **auto-login link** milta hai (share karne ke liye)
- Users ko extend / delete karo
- Expiry hone par user auto-delete + uska process auto-stop

**User:**
- Multiple files ek saath upload (200MB tak), including `.zip` project archives
- ZIP archive safe extraction (path traversal / symlink blocking; 500MB expanded-size cap)
- Nested project folders ke `.py` / `.js` / `.sh` entry files ko Start / Stop / Restart
- Python projects ke liye per-user virtual environment; `requirements.txt` startup par auto-install
- Node.js projects ke liye `package.json` dependencies startup par auto-install
- Real-time logs (auto-refresh)
- Modules install: `pip install <package>` ya `npm install <package>`; Python packages per-user `.venv` me install hote hain
- File view aur delete

## Notes

- Railway ke ephemeral filesystem ki wajah se redeploy hone par uploaded files / users.json reset ho sakte hain. Persist karne ke liye Railway Volume mount karo `/app/vps-panel/data` aur `/app/vps-panel/user_files` pe.
- `SECRET_KEY` env var set karo production me (warna har restart pe sessions reset ho jate hain).
- Installer shell command execute nahi karta; sirf `pip install ...` / `npm install ...` package-manager operations chalay.
- Railway container-e OS-level package manager, system service, privileged/root VPS feature guarantee kora jay na.
- Uploaded bot code user-er own responsibility. Ei panel same Railway container-e user code chalay; untrusted public users-er jonno production-grade isolation/sandbox nei. Public multi-user hosting-er age prottek user-er jonno alada container/worker isolation add korte hobe.

## Local run

```bash
cd vps-panel
pip install -r requirements.txt
python app.py
# open http://localhost:5000
```
