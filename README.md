# Blogboek

A small self-hosted web app that helps the jury of a hiking event judge participant blogs. The interface is Dutch; code and this guide are English. Judges: see the [Dutch one-page guide](docs/juryhandleiding.md).

How it works: enter a pair number, the app reads the public blog and stores a fixed snapshot, judges score it with checklists, and the results come out as a table and a CSV file. Optionally, an AI makes two independent proposals with quotes. A proposal never counts until a judge confirms it.

All names in this guide (`blogboek.example.nl`, `nas.example`, `192.0.2.10`) are placeholders.

## Install

You need: a Synology NAS (x86-64) with Container Manager, a Windows PC with this repository, and a reverse proxy with a certificate.

### 1. Copy the files to the NAS

Create the folder `docker\blogboek` on the NAS first. In Windows PowerShell, in the repository folder, look at what would happen:

```powershell
.\deploy\deploy.ps1 -Target '\\nas.example\docker\blogboek' -WhatIf
```

Then do it:

```powershell
.\deploy\deploy.ps1 -Target '\\nas.example\docker\blogboek'
```

The script copies only the app files. It never reads or changes `.env` or the contents of `data`, and it saves the previous version in `_releases` first. If PowerShell refuses to run scripts, start it as `powershell.exe -ExecutionPolicy Bypass -File .\deploy\deploy.ps1 -Target ...`.

### 2. Fill in `.env`

Copy the example, then open it:

```powershell
Copy-Item '\\nas.example\docker\blogboek\.env.example' '\\nas.example\docker\blogboek\.env'
```

```powershell
notepad '\\nas.example\docker\blogboek\.env'
```

| Setting | Value |
|---|---|
| `ANTHROPIC_API_KEY_SONNET` | API key from the Claude Console. May stay empty if you do not use the AI. |
| `SETUP_TOKEN` | A long random code for creating the first admin. `[guid]::NewGuid().ToString('N')` makes one. |
| `PUBLIC_HOST` | The public name, for example `blogboek.example.nl` |
| `TRUSTED_PROXIES` | Address of the reverse proxy. Keep `172.16.0.0/12` in the list, because Docker often shows its own gateway. Example: `172.16.0.0/12,192.0.2.5` |
| `PUID`, `PGID` | Number of the NAS user that owns the data. Run `id <username>` over SSH, or keep the default. |
| `OEFENMODUS` | `true` for practice, `false` for the real event |

### 3. Start the container

In Container Manager, open **Project**, choose **Create**, name it `blogboek`, set the path to `docker/blogboek` and use the existing `docker-compose.yml`. Skip the Web Station portal. Building takes a few minutes.

- **What it does:** builds the image and starts the app on port 56003, plain HTTP. The app runs without root rights, restarts by itself and keeps its data in `docker/blogboek/data`.
- **Verify:** `http://<nas>:56003/healthz` shows `{"status":"ok"}` and the project is marked healthy. Logging in only works over HTTPS, so do the next step first.
- **Roll back:** stop the project. Nothing else on the NAS has changed.

`data` must be on a volume of the NAS itself, not on a mounted network share.

### 4. Reverse proxy

HAProxy example. Add the first part to your existing HTTPS frontend:

```haproxy
    acl host_blogboek req.hdr(host),field(1,:) -i blogboek.example.nl
    use_backend blogboek if host_blogboek

backend blogboek
    option httpchk GET /healthz
    http-request set-header X-Forwarded-For %[src]
    timeout server 120s
    server nas 192.0.2.10:56003 check
```

- **What it does:** sends traffic for this name to the NAS and passes on the visitor's address, which the app uses to limit login attempts.
- **Verify:** `haproxy -c -f <config file>` shows no errors. After a reload, `https://blogboek.example.nl/healthz` shows `{"status":"ok"}`. Once logged in, **Beheer > Dag en tijden** shows the address the app sees. If that is not your own address, add the proxy to `TRUSTED_PROXIES`.
- **Roll back:** remove these lines and reload HAProxy.

Never open port 56003 to the internet: it has no encryption. Allow it only from the reverse proxy.

### 5. First login

Open `https://blogboek.example.nl/setup`, enter the `SETUP_TOKEN` and create the first admin. Then, in **Beheer**:

1. Create a second admin and an account for every judge.
2. Import the pairs, or let judges add them by pair number. The CSV starts with `koppelnummer,categorie,url`; see [example.csv](example.csv). A semicolon works too.
3. Check the scoring model: number of posts, sketches and assignments per day, and the start of day 2.

`/setup` closes for good once an account exists.

## Practice first

Set `OEFENMODUS=true` to use fake blogs and a fake AI, without internet or costs. [example.csv](example.csv) contains addresses that work in practice mode. To see the day 2 blogs, set the overview to day 2 first. Practice data has its own database in `data/oefening`, so accounts and scores never mix with the real ones. You go through `/setup` again after switching.

After every change in `.env`, choose **Stop**, **Build** and **Start** in Container Manager. **Restart** alone does not read `.env` again.

## During the event

- A pair hands in: enter the pair number on the overview. Leave the address empty to use the fixed pattern from the scoring model.
- **Beheer > Dag en tijden** sets which day the overview opens with. Change it before day 2.
- Day 2 counts only text that is new since the day 1 snapshot. Take the day 1 snapshot of every pair before the start of day 2.
- Cannot read a blog? The overview says why. A judge can upload a PDF, or judge from the blog itself and write that in the remark.
- Download a backup and the results CSV after each day, and in between.

## AI proposals

The AI is off after installation. An admin switches it on in **Beheer > Momentopnamen en AI**. From then on, the text of each new snapshot goes to Anthropic. Photos and PDF pages are never sent, and email addresses and phone numbers are masked. Names in the text are not masked, so tell participants first. Anthropic may keep API data for up to 30 days.

Each blog is judged twice, separately. The server, not the AI, calculates the points and checks that every quote is really in the blog. Results are reused, so starting it again costs nothing unless you ask for a new judgement. The overview flags doubt, large differences, missing quotes and text that tries to influence the AI.

When a spending limit is reached or the key is wrong, the AI switches itself off and shows the reason. Judging by hand continues. The prompt and the scoring model can be changed in **Beheer**; every change becomes a new version, and scores it affects are marked as outdated.

## Backup and restore

**Beheer > Back-up** makes a zip with the database and PDFs. Download it to another device. It contains participant data, so store it safely.

To restore: upload the zip on the same page, then restart the project. The app checks the file, saves the current state as a new backup, and then replaces it. Everyone has to log in again. If the app no longer starts, put the zip in `data/restore` yourself and restart.

## Update and roll back

Update: get the new version of this repository, make a backup in the app, run `deploy.ps1` again, then **Stop**, **Build** and **Start**.

Roll back to the previous version, followed by the same **Stop**, **Build** and **Start**:

```powershell
.\deploy\deploy.ps1 -Target '\\nas.example\docker\blogboek' -Rollback
```

## Fallback: if the app, the NAS or the internet fails

1. Open the last results CSV in Excel. It has one row per pair per day with the address, the status and a column for every score. Without a recent CSV, use your participant list.
2. Divide the rows between the judges. Rows with status `definitief` are done.
3. Read blogs directly at the address in the row and fill in the columns by hand. The maximum per day is 30 points on day 1 and 20 on day 2; the [judge guide](docs/juryhandleiding.md) lists the points per part.
4. Is the app back? Enter the scores you made by hand, with a remark. Or keep the CSV as the final result, but do not use both.

Print the judge guide and download the CSV every few hours on event days, so this works without the app.

## After the event

Export the results, then use **Beheer > Alles verwijderen**. That deletes pairs, snapshots, PDFs, AI results, scores, the log and the backups in the app. Delete downloaded files, NAS snapshots and Hyper Backup copies yourself.

## Problems

| What you see | What to do |
|---|---|
| The container stops at once | Read the log in Container Manager. It names the setting that is wrong, usually `PUID` or folder permissions. |
| Login page returns after logging in | You are on http. Use the https address. |
| "Deze aanvraag komt niet van Blogboek zelf" | `PUBLIC_HOST` differs from the address in the browser. |
| "Te veel mislukte pogingen" for everyone | The app sees one address for all visitors. Fix `TRUSTED_PROXIES`. |
| All admins lost their password | Restore a backup from when it was known, or put a copy of `data` aside and start empty. |

## Development

Python 3.14. Tests use no internet and no paid API calls.

```bash
pip install -r requirements.txt && pip install -r requirements-dev.txt && python -m pytest -n 4
```

`requirements.in` lists the direct dependencies; `requirements.txt` is the locked list, made with `uv pip compile requirements.in -o requirements.txt --generate-hashes`. The deploy script has its own tests in `tests/deploy.Tests.ps1`.

The font [Overpass](https://github.com/RedHatOfficial/Overpass) is included under the SIL Open Font License.
