# Installation

How to install Blogboek on a Synology NAS, update it and go back to an older version. Daily use is in the [admin guide](admin-guide.md). Installing it needs permission from the owner, see [LICENSE](../LICENSE).

All names in this guide (`blogboek.example.nl`, `nas.example`, `192.0.2.10`) are placeholders.

- [1. Copy the files to the NAS](#1-copy-the-files-to-the-nas)
- [2. Fill in `.env`](#2-fill-in-env)
- [3. Start the container](#3-start-the-container)
- [4. Reverse proxy](#4-reverse-proxy)
- [5. First login](#5-first-login)
- [Published image and automatic updates](#published-image-and-automatic-updates)
- [Update and roll back](#update-and-roll-back)

You need: a Synology NAS (x86-64) with Container Manager, a Windows PC with this repository, and a reverse proxy with a certificate.

## 1. Copy the files to the NAS

Create the folder `docker\blogboek` on the NAS first. In Windows PowerShell, in the repository folder, look at what would happen:

```powershell
.\deploy\deploy.ps1 -Target '\\nas.example\docker\blogboek' -WhatIf
```

Then do it:

```powershell
.\deploy\deploy.ps1 -Target '\\nas.example\docker\blogboek'
```

The script copies only the app files. It never reads or changes `.env` or the contents of `data`, and it saves the previous version in `_releases` first. If PowerShell refuses to run scripts, start it as `powershell.exe -ExecutionPolicy Bypass -File .\deploy\deploy.ps1 -Target ...`.

## 2. Fill in `.env`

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

## 3. Start the container

In Container Manager, open **Project**, choose **Create**, name it `blogboek`, set the path to `docker/blogboek` and use the existing `docker-compose.yml`. Skip the Web Station portal. Building takes a few minutes.

- **What it does:** builds the image and starts the app on port 56003, plain HTTP. The app runs without root rights, restarts by itself and keeps its data in `docker/blogboek/data`.
- **Verify:** `http://<nas>:56003/healthz` shows `{"status":"ok"}` and the project is marked healthy. Logging in only works over HTTPS, so do the next step first.
- **Roll back:** stop the project. Nothing else on the NAS has changed.

`data` must be on a volume of the NAS itself, not on a mounted network share.

## 4. Reverse proxy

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

## 5. First login

Open `https://blogboek.example.nl` and log in with the superadmin from `.env`. Then, in **Beheer**:

1. Create at least one admin and an account for every judge. Each new account gets a temporary password, which its owner replaces at the first login.
2. Import the pairs, or let judges add them by pair number. The CSV starts with `koppelnummer,categorie,url`; see [example.csv](../example.csv). A semicolon works too.
3. Check the scoring model: the start of day 2, and enter the posts of each day. The letters behind a post number say which categories come there: `1JSV` is for everyone, `2JS` not for veteranen, `4V` only for veteranen. The app shows these names as they are. The four posts per day in `config/scoring.yaml` are examples: do not put the real list there in a public repository.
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

## Published image and automatic updates

Instead of building on the NAS, you can run the published image. Every push to `main` that changes more than documentation runs the tests, builds the image, starts it once and then publishes it as `ghcr.io/justinbulters/blogboek:latest`. [deploy/compose.yaml](../deploy/compose.yaml) runs that image. It does not update itself: that needs a [Watchtower](https://watchtower.nickfedor.com/) on the same NAS, without a scope, for example one that checks every hour for all containers. Without Watchtower, run the command below again to update.

This replaces steps 1 and 3 of the installation. Put `compose.yaml` and a filled-in `.env` in the project folder, create the folder `data` there, and start it over SSH:

```sh
cd /volume1/docker/blogboek && sudo docker compose pull && sudo docker compose up -d
```

- **Verify:** `sudo docker ps --filter name=blogboek` shows one healthy container. After the next check, the log of your Watchtower shows no errors for `blogboek`.
- **After a change in `.env` or `compose.yaml`:** run the same command again. Watchtower replaces the image only and keeps the old settings.
- **Every update restarts the app.** Open pages keep working after that, but do not push to `main` while the jury is busy. To pause updates: stop your Watchtower, which pauses them for all its containers.
- **Roll back:** replace `latest` in `compose.yaml` with the `sha-<commit>` tag of an older version and run the command again. That tag never changes, so updates stop until you put `latest` back.

`compose.yaml` wins over `docker-compose.yml` in the same folder. To go back to building on the NAS, remove it first.

## Update and roll back

Update: get the new version of this repository, make a backup in the app, run `deploy.ps1` again, then **Stop**, **Build** and **Start**.

Roll back to the previous version, followed by the same **Stop**, **Build** and **Start**:

```powershell
.\deploy\deploy.ps1 -Target '\\nas.example\docker\blogboek' -Rollback
```
