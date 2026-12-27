# Blogboek

[![Test and publish image](https://github.com/JustinBulters/blogboek/actions/workflows/image.yml/badge.svg)](https://github.com/JustinBulters/blogboek/actions/workflows/image.yml)

A small self-hosted web app that helps the jury of a hiking event judge participant blogs. The interface is Dutch; code and guides are English, except the guide for judges.

**This is not open source.** You may read the code, but not use, run, copy or change it without written permission: see [License](#license).

![The overview: one row per pair, with the Infocheck result, the provisional points and what to look at](docs/images/overzicht.png)

## How it works

1. A judge enters a pair number. The app reads the public blog and stores a fixed snapshot, so later changes to the blog do not change what is judged.
2. Judges score the snapshot with checklists. The date of a post decides whether it counts for day 1 or day 2.
3. The results come out as a table and a CSV file.

Optionally, an AI (Claude) reads every blog twice and makes two independent proposals with quotes. The **Infocheck** then shows what is in the blog, what is missing and what a person must look at. A proposal never counts until a judge confirms it. The AI is off after installation, and photos are never sent to it.

| Judging on a computer | On a phone, in dark mode |
|---|---|
| <img src="docs/images/beoordelen.png" width="560" alt="Judging a blog: the Infocheck with quotes on the left, the checklists with points on the right"> | <img src="docs/images/telefoon.png" width="230" alt="The same page on a phone in dark mode"> |

The screenshots show practice mode, with made-up blogs and a fake AI.

## Guides

| Guide | For | About |
|---|---|---|
| [Installation](docs/installation.md) | Admins | Synology NAS, `.env`, reverse proxy, first login, updates and rollback |
| [Admin guide](docs/admin-guide.md) | Admins | Practice, the event itself, Infocheck, AI, backups, problems and a fallback |
| [Juryhandleiding](docs/juryhandleiding.md) | Judges | One page, in Dutch |
| [Security](SECURITY.md) | Everyone | How to report a security problem or a leak |

Changed something in `.env`? Restarting is not enough: see [Practice first](docs/admin-guide.md#practice-first) for the steps.

## Run it locally

Only with permission, or to investigate a [security problem](SECURITY.md). Practice mode needs no internet, API key or costs. With Python 3.14, in Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
$env:OEFENMODUS = 'true'; $env:COOKIE_SECURE = 'false'; $env:PUBLIC_HOST = 'localhost'
$env:SUPERADMIN_USERNAME = 'beheer'; $env:SUPERADMIN_PASSWORD = [guid]::NewGuid().ToString('N')
"Password: $env:SUPERADMIN_PASSWORD"
.\.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

Open `http://localhost:8000` and log in as `beheer`. [example.csv](example.csv) has addresses that work in practice mode. `COOKIE_SECURE=false` is only for this: never use it on a real server.

## Development

Built with Python 3.14, FastAPI, SQLite and Docker. Tests use no internet and no paid API calls.

```bash
pip install -r requirements.txt && pip install -r requirements-dev.txt && python -m pytest -n 4
```

`requirements.in` lists the direct dependencies; `requirements.txt` is the locked list, made with `uv pip compile requirements.in -o requirements.txt --generate-hashes`. The deploy script has its own tests in `tests/deploy.Tests.ps1`.

Every push to `main` that changes more than documentation publishes a new image, which can restart a live app within minutes: see [Published image and automatic updates](docs/installation.md#published-image-and-automatic-updates).

## License

Copyright (c) 2026 JustinBulters. All rights reserved. The code is public to read only; see [LICENSE](LICENSE) for the terms and the few exceptions.

The font [Overpass](https://github.com/RedHatOfficial/Overpass) is included under the SIL Open Font License.
