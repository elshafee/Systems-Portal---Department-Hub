<p align="center">
  <img src="core_app/static/brand/diwan-logo.svg" alt="Diwan ديوان" width="420">
</p>

<p align="center">
  <b>Official letters, council meetings and records in one place.</b><br>
  Built for the Faculty of Engineering, Horus University – Egypt.
</p>

<p align="center">
  Python 3.12+ · Flask 3 · PostgreSQL · Vercel
</p>

<p align="center"><b>The whole system is designed and developed by ESSIC.</b></p>

---

*Diwan* (ديوان) is the traditional Arabic word for the office that writes, numbers and keeps official letters.
This system does that work for several departments at once. Each department has its own Word template, logos,
colours and serial numbers.

![Dashboard](docs/dashboard.png)

## Contents

- [What it does](#what-it-does)
- [How it is built](#how-it-is-built)
- [Run it on your computer](#run-it-on-your-computer)
- [Settings](#settings)
- [Publish on Vercel](#publish-on-vercel)
- [Tests and code style](#tests-and-code-style)
- [Security](#security)
- [Support](#support)
- [Credits](#credits)

## What it does

**Letters**
- Writes Arabic letters on each department's Word template and gives each one the next serial number.
- Shows the real page while you type, with tables, pictures and page breaks.
- Signatures: several people, several positions for one person, and free dragging to any place under the text.
- QR code that lets anyone check a letter's number, date and status, without showing its subject. It can stand
  anywhere on the page, beside the logos too, in any size that still scans.
- Ready templates, AI-assisted writing, cover letters, PDF report reformatting and numbering of scanned papers.

**Council meetings**
- Agenda, members, attachments and e-mail invitations with a personal reply link.
- Live session: a big screen, a page on each member's phone, attendance and voting.
- Minutes in Word, numbered in the same register as the letters, and edited by clicking on the page itself.
- Older councils: upload a scan, photos or a Word file, review what was read, and keep it with the original.
- A register of all decisions, with search and Excel export. Postponed topics move to the next council in one click.

**Follow-up and records**
- Sent letters, late replies, received letters, reminders, search, Excel export, history and a recycle bin.

**People**
- Sign-in with an authenticator code, trusted devices, and separate rights for each department.

## How it is built

```
Diwan
├── core_app/                 The application (published on Vercel)
│   ├── app.py                Settings, database and start-up
│   ├── config.py             Environment settings and folders
│   ├── access.py             Who may do what
│   ├── sign_in.py            Trusted devices and how long a sign-in lasts
│   ├── activity.py           History of every change
│   ├── models.py             Database tables
│   ├── offices.py            The departments: names, templates, colours
│   ├── routes/               Pages, one file per job (letters, council, tracking, ...)
│   ├── services/             The work behind them (Word files, signatures, e-mail, AI, OneDrive)
│   ├── templates/, static/   What the user sees
│   ├── template_*.docx       The Word template of each department
│   └── keep_alive.py         Scheduled database ping (GitHub Actions)
├── Gateway/                  Optional single sign-in page for running departments separately
├── tests/                    Automatic tests
└── start_all.sh              Starts everything on one computer
```

A letter goes through one function, `build_letter` in `services/letter_builder.py`. The preview, the final
file and later edits all use it, so they always match.

To add a department, add its entry in `offices.py` and its Word template beside the others.

## Run it on your computer

You need Python 3.12 or newer.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r core_app/requirements.txt
```

Create `core_app/.env` with at least these values:

```ini
SECRET_KEY=a-long-random-text
SSO_SECRET=another-long-random-text
SUPABASE_DB_URL=sqlite:///diwan.db
ADMIN_EMAILS=you@example.edu
ALLOWED_EMAILS=you@example.edu
```

Then start it and open <http://127.0.0.1:5001>:

```bash
cd core_app
python app.py
```

The tables are created on the first start. For random texts, use
`python3 -c "import secrets; print(secrets.token_urlsafe(48))"`.

## Settings

| Name | Needed | Purpose |
|---|---|---|
| `SECRET_KEY` | Yes | Protects sign-in cookies |
| `SSO_SECRET` | Yes | Shared with the Gateway |
| `SUPABASE_DB_URL` | Yes | Database address |
| `ADMIN_EMAILS`, `ALLOWED_EMAILS` | Yes | First administrators and users, separated by commas |
| `SUPPORT_EMAIL` | Optional | The address shown to anyone who needs help. Default: `ESSIC-Support@horus.edu.eg` |
| `FERNET_KEY` | For AI | Encrypts the saved AI keys |
| `CRON_SECRET` | On Vercel | Protects the scheduled addresses |
| `PUBLIC_BASE_URL` | Recommended | The address printed in QR codes and invitations |
| `ONEDRIVE_SHARE_URL`, `ONEDRIVE_PREVIEW_SHARE_URL` | Optional | Where finished files are stored |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | For e-mail | Invitations and reminders |
| `DATA_DIR` | Optional | Folder for generated files |
| `GATEWAY_URL`, `GATEWAY_SECRET_KEY` | Gateway only | Single sign-in page |

## Publish on Vercel

1. Import the repository and set **Root Directory** to `core_app`.
2. Add the settings above in **Settings → Environment Variables**.
3. Deploy. `vercel.json` sets the region (Frankfurt, beside the database) and the two daily jobs.

## Tests and code style

```bash
python -m unittest discover -s tests -t .

ruff check . && ruff format --check .
prettier --check "core_app/static/{js,css}/*.{js,css}"
```

The tests use a temporary database and never touch real data, e-mail or OneDrive.

## Security

- Passwords and keys belong in environment settings only. `.gitignore` leaves out `.env` files, databases and
  generated letters.
- Forms carry a security token, sign-in attempts are limited, and any device can be signed out from **My Devices**.
- Council members enter a session with the meeting link and their name. There is no password, so check the names
  before an important vote.

## Support

For any problem, or to be added as a user, write to **ESSIC-Support@horus.edu.eg**.

## Credits

Designed and developed by **ESSIC**, the Electronic Services & Scientific Innovation Center, Horus University – Egypt.

© 2026 ESSIC, Horus University. All rights reserved.
