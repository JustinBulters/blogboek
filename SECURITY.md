# Security

## Report a problem

Found a security problem, or personal data or a key that should not be here? Please report it privately: use [Report a vulnerability](https://github.com/JustinBulters/blogboek/security/advisories/new) on GitHub. Do not open a public issue.

Tell what you found, where, and how to repeat it. Never include participant data, blog addresses, passwords or keys, also not in screenshots. Practice mode (`OEFENMODUS=true`) has made-up blogs that you can use as an example.

This is a hobby project, so there is no fixed response time and no reward.

## Supported version

Only the latest version of `main`, which is the image `ghcr.io/justinbulters/blogboek:latest`.

## Please do not test on a live site

To investigate a security problem, you may run an unchanged copy in practice mode on your own computer: see [Run it locally](README.md#run-it-locally). Any other use needs permission, see [LICENSE](LICENSE).

## If you run Blogboek yourself

- Keep `.env`, `data` and backups private. They contain passwords, keys and participant data.
- Do not open the port of the app to the internet. Put a reverse proxy with HTTPS in front of it.
- Leaked an API key? Delete it in the Claude Console first, then report or clean up.
