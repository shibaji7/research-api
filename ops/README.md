# Server runbook

One Hetzner server (Ubuntu 24.04, Ashburn) runs everything in `compose.yml`: Caddy (HTTPS), the website
(Astro server), the XRAP, SCUBAS and GeoPulse APIs, and Redis. The stack keeps no data of its own (Redis is
a cache), so there is nothing to back up except `.env`. Analytics is Cloudflare Web Analytics, hosted by
Cloudflare. GitHub Pages keeps serving a static copy of the website as the fallback.

| Script | Where | What |
|---|---|---|
| `ops/bootstrap.sh` | new server, as root, once | packages, automatic security updates, swap, user `deploy`, SSH keys only, firewall (22/80/443), Docker, code in `/srv`, autodeploy cron |
| `ops/deploy.sh` | server, as `deploy` | pull code, build, start, wait for healthy, check, warm the flare-map examples |
| `ops/autodeploy.sh` | server, cron every 5 min | runs `deploy.sh` when GitHub has new commits (merged articles go live on their own); log: `journalctl -t autodeploy` |
| `ops/check.sh local` | server | every service through Caddy on this machine |
| `ops/check.sh public [site]` | anywhere | real names over HTTPS, certificate dates |

CI runs `bootstrap.sh` on a fresh GitHub Ubuntu 24.04 machine and starts the stack with `deploy.sh`
on every push, so both scripts are exercised before they touch the real server.

## Step 8: first deploy (APIs only)

The website stays on GitHub Pages in this phase; only `api.` points at the server.

1. **Create the server** (Hetzner console): Ubuntu 24.04, Ashburn, your SSH key added. CPX12 (1 vCPU / 2 GB)
   runs this stack (about 1–1.2 GB in use, plus the 2 GB swap file); CPX22 (2 vCPU / 4 GB) gives headroom.
   Note its IPv4 and IPv6 addresses.
2. **DNS** (Cloudflare, all *DNS only*, grey cloud):

   | Type | Name | Content |
   |---|---|---|
   | A | `api` | server IPv4 |
   | AAAA | `api` | server IPv6 |

3. **Bootstrap** (from your machine, in this repository):

   ```bash
   ssh root@SERVER_IP 'bash -s' < ops/bootstrap.sh
   ```

   After it finishes, root login is off. Check that this works before closing the root session:
   `ssh deploy@SERVER_IP`.
4. **Settings** (on the server):

   ```bash
   cd /srv/research-api && cp .env.example .env
   nano .env        # CF_BEACON_TOKEN; leave the website lines commented
   chmod 600 .env
   ```

5. **Deploy**: `ops/deploy.sh` (the first build takes several minutes). It ends with `0 failed`.
6. **Check from outside**: `ops/check.sh public` on your own machine.

To look at the server-rendered website before the cut-over: add DNS `preview` A/AAAA (DNS only), set
`PREVIEW_ADDR`, `PREVIEW_USER`, `PREVIEW_HASH` in `.env` (see `.env.example`) and run `ops/deploy.sh`; then open
`https://preview.shibajichakraborty.science` (password-protected, not indexed). The contact form refuses posts
from this address on purpose (it only accepts its own site). Or, from a machine with the SSH key:
`ssh -L 8080:localhost:80 deploy@SERVER_IP` and `http://localhost:8080`.

## Step 9: cut-over (website to the server)

1. In `.env`, uncomment `SITE_ADDR`, `WWW_ADDR` and `SITE_URL`, delete the `PREVIEW_*` lines; run `ops/deploy.sh`.
   Caddy cannot get certificates for these names until DNS points here, so do step 2 straight after.
2. Cloudflare (DNS only): replace the four GitHub A records and four AAAA records on the apex
   with one A (server IPv4) and one AAAA (server IPv6); change `www` from a CNAME to
   `shibaji7.github.io` into A/AAAA records for the server. Write the old values down (below).
3. Wait a few minutes, then `ops/check.sh public site`. Open a few old URLs (`/publications.html`,
   `/blog/solar-burps.html`, a paper page) and one LinkedIn link.
4. Contact form live, when the accounts exist: set `CONTACT_MODE=live`, `CONTACT_TO`, `CONTACT_FROM`,
   `RESEND_API_KEY` or `POSTMARK_TOKEN`, `TURNSTILE_SITEKEY`, `TURNSTILE_SECRET`; `ops/deploy.sh`;
   send yourself one message.

## Failover (server down)

Point the apex and `www` back to GitHub Pages; the static copy there is rebuilt on every website push.

| Type | Name | Content |
|---|---|---|
| A | `@` | 185.199.108.153, 185.199.109.153, 185.199.110.153, 185.199.111.153 |
| AAAA | `@` | 2606:50c0:8000::153, 2606:50c0:8001::153, 2606:50c0:8002::153, 2606:50c0:8003::153 |
| CNAME | `www` | `shibaji7.github.io` |

The APIs, `/now`, the flare map and the contact form are unavailable while on the copy (analytics keeps working);
everything else works. Switch back once `ops/check.sh local` passes on the server again.

## Day to day

- Update: automatic within 5 minutes of a push to either repository (`journalctl -t autodeploy`); by hand:
  `ops/deploy.sh`. Pause the automatic one: `touch /srv/research-api/.autodeploy-off`.
- Logs: `cd /srv/research-api && docker compose logs --tail 100 <service>`.
- Restart one service: `docker compose restart xrap`.
- Analytics: Cloudflare dashboard > Analytics & Logs > Web Analytics.
- Resize (step 11): Hetzner console > Rescale; a few minutes down; nothing to change here.
