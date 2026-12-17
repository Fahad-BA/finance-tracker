# Security / الأمان

- `config.json` (PIN hash, session + SMS secrets, your basics) and `data.json`
  (your transactions) are gitignored and must never be committed or shared.
- Serve only behind HTTPS (reverse proxy / tunnel). The app binds
  `127.0.0.1` by default; set `HOST`/`PORT` env vars only if you know why.
- The SMS secret is a bearer credential for `POST /api/sms`: treat it like a
  password, regenerate it from Settings ⚙️ if it leaks.
- Found a vulnerability? Open a private security advisory on GitHub instead
  of a public issue.
