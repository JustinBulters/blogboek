# Admin guide

For the people who run Blogboek during the event. Setting it up is in [Installation](installation.md); judges have their own [Dutch one-page guide](juryhandleiding.md).

- [Practice first](#practice-first)
- [During the event](#during-the-event)
- [Day 1 or day 2](#day-1-or-day-2)
- [Infocheck](#infocheck)
- [AI proposals](#ai-proposals)
- [Backup and restore](#backup-and-restore)
- [Fallback: if the app, the NAS or the internet fails](#fallback-if-the-app-the-nas-or-the-internet-fails)
- [After the event](#after-the-event)
- [Problems](#problems)

## Practice first

Set `OEFENMODUS=true` to use fake blogs and a fake AI, without internet or costs. [example.csv](../example.csv) contains addresses that work in practice mode. To see the day 2 blogs, set **Beheer > Dag en tijden** to day 2 first. Practice data has its own database in `data/oefening`, so accounts and scores never mix with the real ones. Only the superadmin exists in both: create the other accounts and fill in the sketches and assignments again after switching. The fake AI recognises the sentences of the fake blogs, so the Infocheck gives a realistic mix of results.

After every change in `.env`, choose **Stop**, **Build** and **Start** in Container Manager, or run `sudo docker compose up -d` if you use the [published image](installation.md#published-image-and-automatic-updates). **Restart** alone does not read `.env` again.

## During the event

- A pair hands in: enter the pair number on the overview. Leave the address empty to use the fixed pattern from the scoring model.
- The overview opens with the day of today. **Beheer > Dag en tijden** can fix it to one day.
- The date of a post decides its day, see [Day 1 or day 2](#day-1-or-day-2). Still take the day 1 snapshot of every pair, as late as possible but before the start of day 2.
- Cannot read a blog? The overview says why. A judge can upload a PDF, or judge from the blog itself and write that in the remark.
- Download a backup and the results CSV after each day, and in between.

## Day 1 or day 2

Day 2 starts at `dag2_vanaf` in the scoring model, 06:00 on 29 December. What a pair placed before that counts for day 1, also when it is from before the event. The rest counts for day 2. The app uses Dutch time, whatever time zone the blog has.

| Situation | What the app does |
|---|---|
| A post of day 1 gets more text on day 2 | Only the new text counts for day 2. This needs a snapshot from before the change: a blog does not tell which text came when |
| The same, but the app has no snapshot from before the change | All of it counts for day 1. Both days show **Dag 1 en 2 in één bericht**, and a judge decides |
| A post is placed or extended on day 1, after the day 1 snapshot | It does not count for day 2. Both days show **Later bericht van dag 1** until the blog is read again for day 1. If day 1 is confirmed, reopen it first: the app never changes a confirmed score |
| Day 1 is read again after day 2 started | Posts that changed since then keep their earlier version, if the app has one. If other text counts for day 2 as a result, day 2 shows **Dag 2 opnieuw lezen** |
| Day 1 is read again while a post is away, for example because the pair is editing it | The post does not count, and day 1 shows **Bericht van dag 1 is weg**. Read the blog again later |
| A post about day 1 is placed after the start of day 2 | It stays with day 2, but the AI does not count it. **Gaat over dag 1** asks a judge to decide |
| The date of a post is from before a snapshot that did not have it | It counts for day 1, with **Datum klopt misschien niet**. A pair can change the date of a post |
| The snapshot of day 1 or day 2 is a PDF | A PDF has no dates, so day 2 is what was not in the snapshot of day 1 |

After a change of `dag2_vanaf`, read the blogs again. For another event, change the year in it, and the times in **Beheer > Dag en tijden**.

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

## Fallback: if the app, the NAS or the internet fails

1. Open the last results CSV in Excel. It has one row per pair per day with the address, the status and a column for every score. Without a recent CSV, use your participant list.
2. Divide the rows between the judges. Rows with status `definitief` are done.
3. Read blogs directly at the address in the row and fill in the columns by hand. The maximum per day is 30 points on day 1 and 20 on day 2; the [judge guide](juryhandleiding.md) lists the points per part.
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
