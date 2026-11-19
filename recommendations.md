# Fena Tulabe — Hosting Recommendations

Stack in use: Django 6.1 (gunicorn + nginx), SQLite, vanilla HTML/CSS/JS, Bunny Stream
for video storage/delivery, Pesapal for payments. Bunny webhooks and Pesapal IPN
require a public HTTPS URL.

## Recommended setup (cheapest that works)

| Piece | Provider | Cost |
|---|---|---|
| Django hosting | **Vultr Cloud Compute — 1 vCPU / 1 GB / 25 GB SSD, Johannesburg** | **$5/month** |
| Domain + free WHOIS privacy | **Namecheap** | ~$10–12/year |
| SSL | Let's Encrypt (certbot) | $0 |
| Video storage/delivery | Bunny Stream (already integrated) | usage-based |
| Database | SQLite on the VPS | $0 |

**Total: ~$5–6/month + domain + Bunny usage.**

Why Vultr Johannesburg:
- Closest mainstream region to Uganda/Kenya (~40–80 ms latency vs ~150 ms to Europe).
- 1 GB RAM is enough because video traffic never touches the server — Bunny serves it.
- You get root: the gunicorn systemd unit and nginx config already prepared in `deploy/`
  can be used as-is, plus certbot for free HTTPS.

## Options compared

| Option | Cost/month | Region | Verdict |
|---|---|---|---|
| Vultr Regular 1 GB | $5 | Johannesburg | **Recommended** — cheap, nearby, simple VPS |
| AWS Lightsail 512 MB / 1 GB | $5 / $7 | Cape Town | Fine alternative; 512 MB is tight |
| Hetzner CX22 (2 vCPU/4 GB) | ~€5.99 | EU | Best specs per dollar, but ~100 ms extra latency |
| Oracle Cloud Always Free | $0 | Johannesburg available | Cheapest possible, but capacity is often unavailable and idle accounts can be reclaimed |
| Contabo VPS | ~€4.5 | EU | Oversold CPU, slow support — avoid for a payment site |
| Render / Railway | $5–7 + DB/disk | EU/US | Zero-ops, but persistent disk/Postgres costs extra |
| Namecheap VPS (Pulsar) | $7–13 | US/UK only | Works, but far from East Africa |
| Bluehost VPS | $32+ | US | 6× the price for less control |
| Shared cPanel hosting (any host) | $2–10 | — | **Not suitable** — no WSGI/gunicorn support |

## Namecheap and Bluehost

**Bluehost — avoid for this app.** Shared plans are PHP/WordPress-only; Django cannot
run there. The VPS tier starts around $32/month, which is 6× the Vultr box with less
control over the stack.

**Namecheap — use for the domain, not the hosting.**
- Excellent registrar: cheap domains, free WHOIS privacy, solid DNS.
- Their own knowledge base says Django is not supported on shared servers
  (they point users to VPS/dedicated). The cPanel "Setup Python App" path uses
  Passenger/LiteSpeed and is fragile with Django 6.1, gunicorn, webhooks, and
  admin file uploads.
- Namecheap VPS is technically fine but only has US/UK locations (~150–200 ms to
  Uganda/Kenya) and costs more than Vultr.

**Conclusion: domain from Namecheap, hosting on Vultr Johannesburg.**

## Deployment checklist (when the VPS is ready)

1. Ubuntu 24.04 LTS on Vultr (Johannesburg).
2. Add 1–2 GB swap (insurance on a 1 GB box).
3. Run the existing `deploy/gunicorn-fenatulabe.service` + `deploy/nginx.conf`; issue
   SSL with `certbot` so Bunny webhooks and Pesapal IPN can reach HTTPS URLs.
4. Keep SQLite for now (WAL mode, max 2 gunicorn workers). Move to PostgreSQL only
   when traffic/concurrency grows.
5. Environment variables in a `.env` outside the repo (never commit):
   `DEBUG=False`, `ALLOWED_HOSTS`, `BUNNY_LIBRARY_ID`, `BUNNY_API_KEY`,
   `BUNNY_CDN_HOSTNAME`, `BUNNY_WEBHOOK_SECRET`, `PESAPAL_*`.
6. `python manage.py collectstatic`; nginx serves `staticfiles/`.
7. Nightly backup of `db.sqlite3` off-server — it is the only data that lives
   locally (videos are on Bunny).
8. Point the domain at the VPS (Cloudflare DNS optional, DNS-only is free).

## Bunny Stream cost reference

- Player, standard encoding, token auth: **free**.
- Storage: **$0.01/GB/month** (+ replication).
- Delivery: Europe/NA $0.010/GB, Asia/Oceania $0.030/GB,
  South America $0.045/GB, **Middle East & Africa $0.060/GB**.
- Volume network: flat $0.005/GB worldwide (lower above 500 TB).
- Optional: premium encoding $0.025–0.15/min, AI transcription $0.10/min per
  language, Enterprise DRM $99/month.
- $1/month account minimum.

## Ruled out

- **MediaFire** — consumer file-sharing, not a streaming CDN: throttled links,
  no adaptive bitrate, CORS restrictions, link expiry. Not suitable for paid
  video streaming; Bunny Stream remains the backend.
- **Cloudflare R2** — the cheapest storage at $0.015/GB with zero egress, but it
  requires building your own transcoding/player pipeline; not worth the added
  complexity given Bunny is already integrated.
