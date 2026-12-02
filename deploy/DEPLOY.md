# Deploying to a Hetzner server with a .xyz domain

About 1 hour, about $12-25 for one month. Steps 1-3 are done in the browser,
steps 4-6 on the server.

## 1. Buy the domain (~$1-3 first year)
- Buy a `.xyz` domain from Namecheap, Porkbun or similar.
- **Turn off auto-renew**; the second year costs much more.

## 2. Rent the server
- Create an account at hetzner.com/cloud, then a new project.
- Add server:
  - Location: **Singapore** (closest to Sri Lanka) or any EU location (cheaper).
  - Image: **Ubuntu 24.04**.
  - Type: shared vCPU with **4 vCPU / 8 GB RAM** (e.g. CPX31 or CX32).
  - SSH key: add yours (create one on Windows with `ssh-keygen` in PowerShell,
    then paste the contents of `C:\Users\<you>\.ssh\id_ed25519.pub`).
- Note the server's **IPv4 address**.

## 3. Point the domain at the server
In the domain registrar's DNS settings, add:

| Type | Host | Value |
|------|------|-------|
| A | `@` | server IP |
| A | `www` | server IP |

Remove any "parking" records the registrar added. Wait 5-30 minutes, then
check from PowerShell: `Resolve-DnsName yourname.xyz` should show the IP.

## 4. Get the code onto the server
The code on GitHub must include the latest work (commit and push first).

```bash
ssh root@SERVER_IP
git clone https://github.com/Bhanuka-Jayaweera/sinhala-news-platform.git /srv/newsapp
cd /srv/newsapp
```

(For a private repo, git asks for a username and a GitHub personal access
token instead of a password.)

## 5. Run the setup script
```bash
DOMAIN=yourname.xyz ANTHROPIC_API_KEY=sk-ant-... CERTBOT_EMAIL=you@mail.com \
  bash deploy/setup.sh
```
It takes 10-20 minutes (installing PyTorch and downloading Whisper).

## 6. Check it
- Open `https://yourname.xyz` and summarize a short clip.
- `https://yourname.xyz/healthz` should say `"status": "ok"`.

## Everyday commands (on the server)
| What | Command |
|------|---------|
| App logs | `journalctl -u newsapp -f` |
| Restart | `systemctl restart newsapp` |
| Update code | `cd /srv/newsapp && sudo -u newsapp git pull && systemctl restart newsapp` |
| Edit settings | `nano /srv/newsapp/.env`, then restart |

## After the viva
Delete the server in the Hetzner console (**Delete**, not just power off,
or billing continues). The domain simply expires if auto-renew is off.

## Known limits
- One transcription at a time; others wait. A 5-minute clip takes ~3-5 min.
- YouTube often blocks downloads from data-centre servers. Uploading the
  video file always works; keep a few clips on hand for the demo.
- Only the video summarizer runs. The older news-scraping pages (`/news`)
  stay empty: their scheduler only starts under `runserver`, and their models
  (`temp/models/`) are not in git.
