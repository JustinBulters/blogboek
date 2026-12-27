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
| `SUPERADMIN_USERNAME` | Login name of the superadmin: 2 to 40 letters (a-z), digits, dots, dashes or underscores. Make it hard to guess: many wrong logins lock a name for 15 minutes. |
| `SUPERADMIN_PASSWORD` | At least 10 characters, only letters and digits, because Docker can change `$`, `#` and quotes. `[guid]::NewGuid().ToString('N')` makes one. |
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

Open `https://blogboek.example.nl` and log in with the superadmin from `.env`. Then, in **Beheer**:

1. Create at least one admin and an account for every judge. Each new account gets a temporary password, which its owner replaces at the first login.
2. Import the pairs, or let judges add them by pair number. The CSV starts with `koppelnummer,categorie,url`; see [example.csv](example.csv). A semicolon works too.
3. Check the scoring model: the start of day 2, and enter the posts of each day. The letters behind a post number say which categories come there: `1JSV` is for everyone, `2JS` not for veteranen, `4V` only for veteranen. The app shows them as Post 1, Post 2 and Post 4. The four posts per day in `config/scoring.yaml` are examples: do not put the real list there in a public repository.
4. Fill in the sketches and assignments from the route booklet, in the same scoring model, before the AI starts. Use a list of names, a number, or `geen` for a day without any. `0` means not filled in yet, and then the Infocheck never says **Compleet**:

   ```yaml
   schetsen:
     standaard: {1: [Kerktoren, Brug over de beek], 2: geen}
   opdrachten:
     standaard: {1: [Morsecode, Raadsel], 2: 3}
   ```

   Do not put the real names in `config/scoring.yaml` in a public repository: participants could read them before the event. Changing a list later means that the AI has to read those blogs again.

| | Superadmin | Admin (Beheerder) | Judge (Jurylid) |
|---|---|---|---|
| Judge blogs, see the results | yes | yes | yes |
| Read the AI prompt (**Prompt** in the menu) | yes | yes | yes |
| Open **Beheer**: change the prompt and scoring model, pairs, AI, backups | yes | yes | no |
| Add, block or reset judges | yes | yes | no |
| Add, block or reset admins | yes | no | no |
| Restore a backup | yes | no | no |

There is one superadmin, and `.env` always wins: at every start the app takes over the name and password from there. The password cannot be changed in the app.

## Practice first

Set `OEFENMODUS=true` to use fake blogs and a fake AI, without internet or costs. [example.csv](example.csv) contains addresses that work in practice mode. To see the day 2 blogs, set the overview to day 2 first. Practice data has its own database in `data/oefening`, so accounts and scores never mix with the real ones. Only the superadmin exists in both: create the other accounts and fill in the sketches and assignments again after switching. The fake AI recognises the sentences of the fake blogs, so the Infocheck gives a realistic mix of results.

After every change in `.env`, choose **Stop**, **Build** and **Start** in Container Manager, or run `sudo docker compose up -d` if you use the [published image](#published-image-and-automatic-updates). **Restart** alone does not read `.env` again.

## During the event

- A pair hands in: enter the pair number on the overview. Leave the address empty to use the fixed pattern from the scoring model.
- **Beheer > Dag en tijden** sets which day the overview opens with. Change it before day 2.
- Day 2 counts only text that is new since the day 1 snapshot. Take the day 1 snapshot of every pair before the start of day 2.
- Cannot read a blog? The overview says why. A judge can upload a PDF, or judge from the blog itself and write that in the remark.
- Download a backup and the results CSV after each day, and in between.

## Infocheck

With the AI on, nobody has to read every blog. The overview shows one result per pair:

| Result | Meaning | What to do |
|---|---|---|
| **Compleet** | Both AI readings found everything, with a quote that is really in the blog | Look at the photos, give the points for layout, sketches and assignments, confirm |
| **Mist ...** | Both readings agree that something is not there | Pass on the ready-made text to the pair |
| **Zelf kijken** | The readings differ, the AI has doubts, a quote is not in the blog, a list is not filled in, or the AI could not read the blog (only photos, or too long) | Look at the parts that are named |

It checks the introduction, the report per post, every sketch and assignment on the list, whether an assignment has a post of its own, and whether posts were placed or changed after the closing time (**Beheer > Dag en tijden**, 15:30 on day 2). The AI cannot see photos: it finds where the blog names a sketch, and the app counts the photos there. The Infocheck does not change any points. What a judge changes counts at once, and everything else that was filled in counts after confirming. If the blog or the lists change after that, the Infocheck asks for a new look.

## AI proposals

The AI is off after installation. An admin switches it on in **Beheer > Momentopnamen en AI**. From then on, the text of each new snapshot goes to Anthropic. Photos and PDF pages are never sent, and email addresses and phone numbers are masked. Names in the text are not masked, so tell participants first. Anthropic may keep API data for up to 30 days.

Each blog is judged twice, separately. The server, not the AI, calculates the points and checks that every quote is really in the blog. Results are reused, so starting it again costs nothing unless you ask for a new judgement. The overview flags doubt, large differences, missing quotes and text that tries to influence the AI.

When a spending limit is reached or the key is wrong, the AI switches itself off and shows the reason. Judging by hand continues. The prompt and the scoring model can be changed in **Beheer**; every change becomes a new version, and scores it affects are marked as outdated.

## Backup and restore

**Beheer > Back-up** makes a zip with the database and PDFs. Download it to another device. It contains participant data, so store it safely.

To restore: log in as the superadmin, upload the zip on the same page, then restart the project. The app checks the file, refuses one that was edited or made by a version with another database layout, saves the current state as a new backup, and then replaces it. Everyone has to log in again. If the app no longer starts, put the zip in `data/restore` yourself and restart.

## Update and roll back

Update: get the new version of this repository, make a backup in the app, run `deploy.ps1` again, then **Stop**, **Build** and **Start**.

Roll back to the previous version, followed by the same **Stop**, **Build** and **Start**:

```powershell
.\deploy\deploy.ps1 -Target '\\nas.example\docker\blogboek' -Rollback
```

## Published image and automatic updates

Instead of building on the NAS, you can run the published image. Every push to `main` that changes more than documentation runs the tests, builds the image, starts it once and then publishes it as `ghcr.io/justinbulters/blogboek:latest`. [deploy/compose.yaml](deploy/compose.yaml) runs that image, plus a small Watchtower that checks for a new one every 2 minutes. It updates the `blogboek` container only, and another Watchtower on the same NAS leaves `blogboek` alone.

This replaces steps 1 and 3 of the installation. Put `compose.yaml` and a filled-in `.env` in the project folder, create the folder `data` there, and start it over SSH:

```sh
cd /volume1/docker/blogboek && sudo docker compose pull && sudo docker compose up -d
```

- **Verify:** `sudo docker ps --filter name=blogboek` shows two containers, and `sudo docker logs blogboek-watchtower` shows a check every 2 minutes.
- **After a change in `.env` or `compose.yaml`:** run the same command again. Watchtower replaces the image only and keeps the old settings.
- **Every update restarts the app.** Open pages keep working after that, but do not push to `main` while the jury is busy. To pause updates: `sudo docker compose stop updater`.
- **Roll back:** replace `latest` in `compose.yaml` with the `sha-<commit>` tag of an older version and run the command again. That tag never changes, so updates stop until you put `latest` back.

`compose.yaml` wins over `docker-compose.yml` in the same folder. To go back to building on the NAS, remove it first.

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
| The container stops at once | Read the log in Container Manager. It names the setting that is wrong: `PUID`, folder permissions, or the superadmin in `.env`. |
| Login page returns after logging in | You are on http. Use the https address. |
| "Deze aanvraag komt niet van Blogboek zelf" | `PUBLIC_HOST` differs from the address in the browser. |
| "Te veel mislukte pogingen" for everyone | The app sees one address for all visitors. Fix `TRUSTED_PROXIES`. |
| An admin lost their password | The superadmin makes a new temporary one in **Beheer > Gebruikers**. |
| The superadmin password is lost or must change | Change `SUPERADMIN_PASSWORD` in `.env`, then recreate the container as after every [change in `.env`](#practice-first). |

## Development

Python 3.14. Tests use no internet and no paid API calls.

```bash
pip install -r requirements.txt && pip install -r requirements-dev.txt && python -m pytest -n 4
```

`requirements.in` lists the direct dependencies; `requirements.txt` is the locked list, made with `uv pip compile requirements.in -o requirements.txt --generate-hashes`. The deploy script has its own tests in `tests/deploy.Tests.ps1`.

The font [Overpass](https://github.com/RedHatOfficial/Overpass) is included under the SIL Open Font License.
