# Fena Tulabe — Bunny Stream Configuration Guide

This guide explains, step by step, how to connect this Django movie website to **Bunny Stream**
(bunny.net's video hosting/encoding service) so that videos uploaded in Django Admin are
encoded by Bunny and played on the website's watch page.

---

## 1. How the pieces fit together

```
Django Admin (Add Movie + video file)
        │  catalog/bunny.py → create_and_upload()
        ▼
Bunny Stream  ── creates video ──► uploads file ──► encodes in the cloud
        │
        │  (a) webhook POST  ──►  /api/bunny/webhook/   (instant status updates)
        │  (b) on-demand GET ──►  catalog/bunny.py → refresh_movie()
        ▼
Movie.stream_status / encode_progress  (Django DB)
        │
        ▼
/api/movies/<slug>/  ──►  static/app.js  ──►  Bunny iframe player (watch page)
```

* **Upload path:** `catalog/admin.py` accepts a `video_file` on the Movie form and calls
  `catalog/bunny.py:create_and_upload()`, which creates the video in Bunny
  (`POST /library/{id}/videos`), then streams the file up
  (`PUT /library/{id}/videos/{guid}`), then reads back the first status.
* **Status path:** Bunny encodes in the background. Status reaches Django in two ways:
  1. **Webhook** (recommended): Bunny POSTs to `/api/bunny/webhook/` whenever a video event happens.
  2. **Polling fallback:** every time a visitor opens a title that is not ready yet,
     `catalog/views.py:movie_detail()` calls `refresh_movie()`; the admin also has a
     **"Refresh Bunny encode status"** bulk action.
* **Play path:** once `stream_status == 4 (Ready)` and a `bunny_video_id` exists,
  `Movie.embed_url` builds `https://player.mediadelivery.net/embed/{libraryId}/{videoGuid}`
  and the watch page swaps the placeholder for the Bunny player iframe.

Relevant code: `catalog/bunny.py` (API client), `catalog/admin.py` (upload UI),
`catalog/views.py` (`bunny_webhook`), `catalog/models.py` (`StreamStatus`, `embed_url`),
`config/settings.py` (the four `BUNNY_*` settings read from `.env`).

---

## 2. Prerequisites

1. A [bunny.net](https://bunny.net) account with some credit (Stream is pay-as-you-go).
2. This project running locally:
   ```bash
   pip install -r requirements.txt
   python manage.py migrate
   python manage.py runserver
   ```
3. A Django superuser (`python manage.py createsuperuser`) so you can reach `/admin/`.
4. The `.env` file in the project root (copy `.env.example` if missing).

---

## 3. Step 1 — Create a Stream video library

1. Log in at **bunny.net**.
2. In the left-hand menu choose **Stream**.
3. Click **Add video library** (or use an existing one).
4. Give it a name (e.g. `fena-tulabe`), pick the closest **storage region**, and create it.

One library is enough for the whole site; every Movie row stores the library it belongs to
(`Movie.bunny_library_id`, auto-filled from `.env` when left blank).

---

## 4. Step 2 — Find your Library ID and API key

1. In bunny.net go to **Stream → your library**.
2. Open the **API** section of that library (sometimes labelled *API & player*).
3. Copy the two values shown there:
   * **Library ID** — a numeric id (e.g. `103492`).
   * **API key** — the secret `AccessKey` used in the `AccessKey` HTTP header.
     Treat it like a password; never commit it to git.

These are exactly the values `catalog/bunny.py` sends:
base URL `https://video.bunnycdn.com/library/{LibraryID}/...` with header `AccessKey: {API key}`.

---

## 5. Step 3 — Fill in `.env`

Edit the `.env` file in the project root:

```dotenv
# Required for uploads + status refresh
BUNNY_LIBRARY_ID=103492                 # Stream → your library → API
BUNNY_API_KEY=0573f0ac-xxxx-xxxx-xxxx   # Stream → your library → API (AccessKey)

# Optional
BUNNY_CDN_HOSTNAME=vz-12345678-9ab.b-cdn.net   # your library's pull-zone hostname (custom player streams HLS from here)
BUNNY_WEBHOOK_SECRET=some-long-random-string   # shared secret for /api/bunny/webhook/ (see §8)
```

| Variable | Used by | Purpose |
|---|---|---|
| `BUNNY_LIBRARY_ID` | `settings.BUNNY_LIBRARY_ID` → `bunny.py` | Target library for create/upload/get calls |
| `BUNNY_API_KEY` | `settings.BUNNY_API_KEY` → `bunny.py` | `AccessKey` header for every Stream API call |
| `BUNNY_CDN_HOSTNAME` | `settings.BUNNY_CDN_HOSTNAME` → `Movie.hls_url` | Pull-zone hostname for the custom player's HLS playlist; without it the site falls back to Bunny's iframe player |
| `BUNNY_WEBHOOK_SECRET` | `catalog/views.py:bunny_webhook` | Rejects webhook calls that don't present the secret |

**Restart the dev server after editing `.env`** (settings are read at startup).

The custom player (`static/player.js`) streams `https://<BUNNY_CDN_HOSTNAME>/<videoId>/playlist.m3u8`. If the library has Stream **Token Authentication** enabled, those playlist URLs need signed tokens — disable token auth for the pull zone or add signing to `_hls_url()` in `catalog/models.py`. Without `BUNNY_CDN_HOSTNAME` the watch page keeps using Bunny's iframe, with a fullscreen button that works on Android and falls back to a fixed-position view where the browser blocks fullscreen.

Quick sanity check that Django can talk to Bunny:

```bash
python manage.py shell -c "from catalog import bunny; print(bunny.get_video.__module__)"   # imports ok
```

then in **Admin → Movies → tick a movie → "Refresh Bunny encode status"**: a success message
means the credentials work; an error message shows Bunny's HTTP status otherwise.

---

## 6. Step 4 — Upload your first video from Django Admin

1. Open `/admin/` → **Movies → Add movie**.
2. Fill the title details (title, slug, year, genres as JSON list, poster/backdrop URL **or**
   upload poster/backdrop images, tags).
3. In the **Bunny Stream** section choose a file under **Video file** (`.mp4` works best).
4. Click **Save**.

What happens on save (`catalog/admin.py:save_model` → `bunny.create_and_upload`):

1. `POST /library/{id}/videos` creates an empty video → stores `bunny_video_id`.
2. `PUT /library/{id}/videos/{guid}` streams your file to Bunny (large files are fine;
   the request allows up to 30 minutes).
3. Status is set to `Uploaded`, then Bunny takes over: `Processing → Transcoding → Ready`.

A green admin message means the upload succeeded; a red one quotes Bunny's error
(e.g. missing credentials: *"Set BUNNY_LIBRARY_ID and BUNNY_API_KEY in your .env file."*).

> Tip: you can skip the file upload entirely if the video already exists in Bunny —
> just paste its guid into **Bunny video id** and save; Django will fetch its status.

---

## 7. Step 5 — Understand the encode statuses

`Movie.stream_status` mirrors Bunny's numeric video status:

| Value | Label | Meaning |
|---|---|---|
| 0 | Created | Video row exists in Bunny, no file yet |
| 1 | Uploaded | File received, queueing |
| 2 | Processing | Bunny is analysing the file |
| 3 | Transcoding | Renditions (240p…1080p) are being built |
| 4 | Ready | **Playable** — watch page shows the Bunny player |
| 5 | Error | Encoding failed — check the video in the Bunny dashboard |
| 6 | Upload failed | The PUT to Bunny failed (network/size/credentials) |
| 9 | Not uploaded | No Bunny video attached yet |

While the status is below 4 the watch page shows a placeholder with
`encode_progress` (e.g. *"Transcoding · 62% encoded"*). The admin list and the
**Player** preview box on the Movie form show the same information.

---

## 8. Step 6 — Configure the Bunny webhook (recommended)

Without a webhook, statuses only update when someone opens the title or you run the
refresh action. The webhook pushes updates the moment Bunny finishes encoding.

### 8.1 Pick a secret

Choose any long random string, put the **same value** in:

* `.env` → `BUNNY_WEBHOOK_SECRET`
* the webhook URL query string (below)

`catalog/views.py:bunny_webhook` accepts a request only when the secret is presented
either as `?secret=...` or as an `Authorization` header; otherwise it answers **401**.
If `BUNNY_WEBHOOK_SECRET` is empty the endpoint accepts all calls — set it in production.

### 8.2 Register the URL in Bunny

1. bunny.net → **Stream → your library → Webhooks** (webhook settings of the library).
2. Add a new webhook endpoint with the URL:

   ```
   https://YOUR-DOMAIN/api/bunny/webhook/?secret=YOUR-BUNNY_WEBHOOK-SECRET
   ```

3. Enable the video events — at minimum **Encoding** and **Finished**; enabling all of
   them is harmless (unknown events are ignored).
4. Save.

Bunny POSTs a small JSON body on every event:

```json
{ "VideoLibraryId": 103492, "VideoGuid": "9b4d1c2e-1234-5678-9abc-def012345678", "Status": 4 }
```

The handler matches `VideoGuid` to `Movie.bunny_video_id` and then re-reads the full video
object from Bunny (`refresh_movie`) so `encode_progress` and the final status are always
exact. Unrecognised guids are acknowledged with `{"ok": true, "ignored": true}`.

### 8.3 Local development (Bunny can't reach `localhost`)

Expose your dev server with a tunnel, then register the tunnel URL in Bunny:

```bash
ngrok http 8000
# or: cloudflared tunnel --url http://localhost:8000
```

Use the printed `https://xxxx.ngrok-free.app` host in the webhook URL:

```
https://xxxx.ngrok-free.app/api/bunny/webhook/?secret=YOUR-SECRET
```

Test the wiring without Bunny:

```bash
curl -X POST "http://127.0.0.1:8000/api/bunny/webhook/?secret=YOUR-SECRET" \
     -H "Content-Type: application/json" \
     -d '{"VideoGuid":"<a real bunny_video_id from your DB>","Status":4}'
```

---

## 9. Step 7 — End-to-end checklist

- [ ] `.env` has `BUNNY_LIBRARY_ID` + `BUNNY_API_KEY`; server restarted.
- [ ] Admin → Movies → Add movie → attach `video_file` → Save → green message.
- [ ] Movie row shows status climbing `Uploaded → Processing → Transcoding → Ready`
      (webhook or refresh action).
- [ ] Admin Movie form **Player** box shows the Bunny iframe preview.
- [ ] Website `watch.html?id=<slug>` plays the video in the Bunny player.
- [ ] Webhook registered (production host or tunnel) and secret set in `.env`.

---

## 10. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Admin error *"Set BUNNY_LIBRARY_ID and BUNNY_API_KEY in your .env file."* | env vars empty / server not restarted | Fill `.env`, restart `runserver` |
| `Could not create Bunny video: 401 ...` | Wrong `BUNNY_API_KEY` | Re-copy the key from Stream → library → API |
| `Could not create Bunny video: 404 ...` | Wrong `BUNNY_LIBRARY_ID` | Re-copy the numeric library id |
| Status stuck at *Processing/Transcoding* | No webhook and nobody refreshed | Run admin action **Refresh Bunny encode status**, or configure §8 |
| Webhook returns 401 | Secret mismatch | Make `?secret=` in the Bunny URL identical to `BUNNY_WEBHOOK_SECRET` |
| Webhook never arrives locally | Bunny cannot reach `localhost` | Use an ngrok/cloudflared tunnel (§8.3) |
| Watch page shows placeholder although Bunny says finished | Stale status in DB | Refresh action, or open the title once (it self-refreshes) |
| `Upload failed (6)` | Network drop / file too large / key rotated | Retry the upload from the admin form |

Bunny-side debugging: open **Stream → your library → videos → the video** in bunny.net to
see encode logs, renditions and the exact error for status 5.

---

## 11. Security notes

* `.env` is git-ignored — never commit `BUNNY_API_KEY` or `BUNNY_WEBHOOK_SECRET`.
* The API key grants full control of your library; rotate it in the Bunny dashboard if leaked.
* Keep `BUNNY_WEBHOOK_SECRET` set in production so strangers cannot flip your stream statuses.
* Bunny also signs webhook deliveries with an HMAC-SHA256 header derived from your library key;
  this project authenticates webhooks with the shared secret instead, which is sufficient for
  the current threat model (the handler only triggers a re-read from Bunny's API).

---

## 12. References

* Bunny Stream HTTP API: https://bunny.net/docs/stream/http-api
* Bunny Stream webhooks: https://bunny.net/docs/stream/webhooks
* Player embed format used by `Movie.embed_url`: `https://player.mediadelivery.net/embed/{libraryId}/{videoGuid}`

---

## 13. Deploying with nginx (Linux VPS)

In production nginx sits in front of Django: it serves `/static/` and `/media/` straight
from disk and proxies everything else to **Gunicorn** (a production WSGI server — never use
`runserver` in production). Ready-made files are in the `deploy/` folder:

| File | Install to | Purpose |
|---|---|---|
| `deploy/nginx.conf` | `/etc/nginx/sites-available/fenatulabe.conf` | HTTPS vhost, static/media, proxy, big-upload limits |
| `deploy/gunicorn-fenatulabe.socket` | `/etc/systemd/system/` | unix socket at `/run/gunicorn/fenatulabe.sock` |
| `deploy/gunicorn-fenatulabe.service` | `/etc/systemd/system/` | runs `gunicorn config.wsgi:application` |

The examples assume the project lives at `/srv/fenatulabe` with a virtualenv at
`/srv/fenatulabe/.venv`. Change those paths (and `server_name`) to match your server.

### 13.1 Steps

```bash
# 1. Put the code on the server, create + activate a virtualenv
cd /srv/fenatulabe
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt          # gunicorn is included (non-Windows)

# 2. Production env — see §14 for exactly what to set
nano .env

# 3. Migrations + collect static into staticfiles/
python manage.py migrate
python manage.py collectstatic --noinput

# 4. Gunicorn (socket + service)
sudo cp deploy/gunicorn-fenatulabe.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now gunicorn-fenatulabe.socket gunicorn-fenatulabe.service

# 5. nginx
sudo cp deploy/nginx.conf /etc/nginx/sites-available/fenatulabe.conf
sudo ln -s /etc/nginx/sites-available/fenatulabe.conf /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx

# 6. Free TLS certificate (fills in ssl_certificate lines + auto HTTPS)
sudo apt install certbot python3-certbot-nginx
sudo certbot --nginx -d fenatulabe.com -d www.fenatulabe.com
```

### 13.2 Why these nginx settings matter for Bunny uploads

* **`client_max_body_size 2g;`** — the browser POSTs the video to Django before Django
  streams it to Bunny. nginx's default `1m` would reject big movies with **413**.
* **`proxy_read_timeout 1800s` + gunicorn `--timeout 1800`** — the admin *Save* request
  stays open while `bunny.py` PUTs the file (allowed up to 30 minutes). Short timeouts cut
  large uploads off mid-stream.
* **`location /media/`** — `config/urls.py` only serves media when `DEBUG=True`, so with
  `DEBUG=False` nginx **must** serve admin-uploaded posters/backdrops from `media/`.
* **`location /static/`** — served from `staticfiles/` (created by `collectstatic`);
  re-run `collectstatic` after every deploy that changes CSS/JS/images.
* **Static caching** — WhiteNoise marks versioned app assets (`style.css`, `app.js`,
  `player.js`, `data.js`, `hls.min.js`, `fonts/`, `vendor/`, `img/`) as one-year
  `immutable`, while Django/Jazzmin admin files keep a 60-second cache. When you edit
  one of those app assets, bump its `?v=` in `templates/base.html` (or use a new image
  filename) so browsers fetch the new copy. `brotli` in `requirements.txt` lets
  `collectstatic` write `.br` files; nginx's `gzip_static on` serves the pre-compressed
  `.gz`/`.br` files instead of compressing on every request.

---

## 14. What to change for Bunny Stream in production

Bunny itself needs **no code changes** — only configuration. The embed player
(`player.mediadelivery.net`) and the `/api/…` routes work unchanged behind nginx.

### 14.1 `.env` on the server

```dotenv
SECRET_KEY=<a long unique random string>       # NOT "dev-only-change-me"
DEBUG=False                                    # turns off media-in-Django, enables secure cookies
ALLOWED_HOSTS=fenatulabe.com,www.fenatulabe.com,<server-ip>
CSRF_TRUSTED_ORIGINS=https://fenatulabe.com,https://www.fenatulabe.com
SECURE_SSL_REDIRECT=False                      # nginx already redirects HTTP→HTTPS (avoids a loop)

BUNNY_LIBRARY_ID=103492
BUNNY_API_KEY=0573f0ac-xxxx-xxxx-xxxx
BUNNY_CDN_HOSTNAME=vz-12345678-9ab.b-cdn.net   # optional, as before
BUNNY_WEBHOOK_SECRET=<same long random string used in the webhook URL>
```

* `DEBUG=False` also switches on `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE` and HSTS in
  `config/settings.py` (added for production).
* `CSRF_TRUSTED_ORIGINS` is **required** or login / signup / watchlist / profile POSTs will
  fail with **403 CSRF verification failed** once served over HTTPS.

### 14.2 Point the Bunny webhook at your real domain

Replace the ngrok/cloudflared tunnel from §8.3 with the production URL
(**Stream → your library → Webhooks**):

```
https://fenatulabe.com/api/bunny/webhook/?secret=<BUNNY_WEBHOOK_SECRET>
```

* The `?secret=` value must equal `BUNNY_WEBHOOK_SECRET` in `.env`, or the endpoint answers **401**.
* Keep events **Encoding** + **Finished** enabled.
* Verify after deploy:

  ```bash
  curl -X POST "https://fenatulabe.com/api/bunny/webhook/?secret=<SECRET>" \
       -H "Content-Type: application/json" \
       -d '{"VideoGuid":"<a real bunny_video_id from your DB>","Status":4}'
  # expect: {"ok": true}
  ```

### 14.3 Production checklist

- [ ] `.env`: `DEBUG=False`, real `SECRET_KEY`, correct `ALLOWED_HOSTS` + `CSRF_TRUSTED_ORIGINS`.
- [ ] `collectstatic` run; `staticfiles/` populated.
- [ ] nginx serving `/static/` and `/media/` (open a poster image directly to confirm).
- [ ] `client_max_body_size` / proxy timeouts set so large admin uploads don't 413 or time out.
- [ ] TLS active (certbot); HTTP redirects to HTTPS.
- [ ] Bunny webhook URL updated to `https://<your-domain>/api/bunny/webhook/?secret=…` and tested.
- [ ] Admin → upload a short video → status climbs to **Ready** → watch page plays it.
- [ ] SMTP configured (`EMAIL_*`) → a new signup receives the 6-digit code and the account is created only after it is entered (§15).
- [ ] If any plan allows downloads: Bunny Stream → Encoding → **MP4 Fallback** on, and plans set under Billing → Plans (§16.8).

---

## 15. Email verification and password reset

### Email verification on signup

**No account details are stored until the address is proven.** Signup checks the address first,
emails a 6-digit code, and creates the `User` only when that code is entered correctly. Until then
the database holds a `SignupChallenge`: a keyed HMAC digest of the address, a hashed code
(`make_password`), timestamps, an attempt counter and a resend counter — no name, email, password
or invite code. Four layers run at signup (`catalog/views.py`, `catalog/email_validation.py`):

1. **Syntax** — `email_validator` normalises the address and rejects malformed input.
2. **Domain can receive mail** — a DNS **MX** lookup (`dnspython`). NXDOMAIN, no answer and a null
   MX (`example.com`) are rejected; a resolver outage fails **open** so a DNS hiccup never blocks
   real users. Toggle with `EMAIL_DNS_CHECK`.
3. **Disposable addresses** — the domain (or any parent domain) must not be in
   `catalog/data/disposable_email_domains.txt`, a ~10,400-domain blocklist bundled with the project.
   Gmail, Outlook, Yahoo and custom business domains are **not** rejected.
4. **Ownership** — a random 6-digit code is emailed; only entering it creates the account.

The signup form also runs the first three checks **before registration** through
`POST /api/auth/email-check/` `{email}`: as the address is typed (debounced) and on blur it shows
the exact problem inline and disables **Send verification code**. The endpoint is rate-limited to
30 checks per minute per IP and never reveals whether an address already has an account; the
signup endpoint re-runs every check server-side regardless.

Everything happens on the single `signup.html` page: email → **Send verification code** → code
entry showing **Verified** or **Failed** inline → rest of the details → **Sign up** (enabled only
after the code verifies).

1. `POST /api/auth/signup/` `{email}` validates the address but stores **only** the non-personal
   `SignupChallenge` and emails the code. It returns **202** with the same body whatever the
   address is, so it cannot be used to discover registered accounts. No `User`, trial or referral
   exists yet. If the email cannot be sent, it returns **502** and the challenge is rolled back.
2. Typing six digits posts `POST /api/auth/verify-code/` `{email, code}`. This only checks the
   code and reports `verified: true` or `false` (plus a lock flag when attempts run out); it never
   creates an account. Wrong codes are counted against the challenge.
3. **Sign up** then posts `POST /api/auth/verify-email/` `{email, code, name, password, ref?}`.
   On a correct code the account is created with the details typed in the browser, the free trial
   starts, an invite is recorded, the challenge is deleted and the visitor goes to
   `login.html?verified=1`. A wrong or expired code gets the same generic response whether or not
   a challenge exists, so even the final call can't be replayed for information.
4. `POST /api/auth/verify-email/resend/` `{email}` mails a fresh code. It always replies
   `{"ok": true}` so it can't be used to discover which addresses are registered.

Codes expire after `EMAIL_OTP_MINUTES` (default 10) and lock at `EMAIL_OTP_MAX_ATTEMPTS`
(default 5) wrong attempts. Resends preserve the original expiry and attempt budget, are limited to
one per `EMAIL_OTP_RESEND_SECONDS` (default 60), at most five per challenge, and throttled per IP
and per address; signups are throttled to `EMAIL_SIGNUP_RATE_PER_HOUR` (default 10) per network.
Signing up again with the same address rotates the code at most once per minute; the old code
stops working.

Accounts created before this challenge flow (`is_active=False` with an `EmailVerification` row)
still finish through `verify-email.html` and `{email, code}`; those legacy rows remain visible in
**Django Admin → Catalog → Email verifications**. Password reset does not activate an account.

Google sign-in skips the local code because Google reports `email_verified=true`; any outstanding
signup challenge for that address is discarded.

With the default console email backend the code is printed in the `runserver` console. In
production, configure SMTP (below) or nobody can receive a signup or reset email.

To refresh the disposable-domain blocklist:

```bash
curl -o catalog/data/disposable_email_domains.txt \
  https://raw.githubusercontent.com/disposable-email-domains/disposable-email-domains/master/disposable_email_blocklist.conf
```

### Password reset

The "Forgot password?" flow emails a signed, single-use reset link.

| Step | Endpoint | Page |
|---|---|---|
| Request a link | `POST /api/auth/password-reset/` `{email}` | `forgot-password.html` |
| Set a new password | `POST /api/auth/password-reset-confirm/` `{uid, token, password}` | `reset-password.html?uid=…&token=…` |

How it works (`catalog/views.py`):

* `password_reset_request` looks the user up by email and, **only if the account exists**, builds a
  link `…/reset-password.html?uid=<base64 pk>&token=<signed token>` using Django's
  `default_token_generator`, then emails it. It always replies `{"ok": true}` so the endpoint
  can't be used to discover which emails are registered.
* `password_reset_confirm` decodes the uid, verifies the token, requires password ≥ 6 chars, and
  calls `set_password()`. The token is tied to the user's password hash, so it becomes invalid the
  moment the password changes — i.e. each link is single-use and expires after
  `PASSWORD_RESET_TIMEOUT` seconds (default 3600).

### Admin password reset

The admin login page has its own **Forgotten your password?** link leading to
`/admin/password_reset/`. It uses Django's token-based reset views (`catalog/admin_auth.py`, routes
in `config/urls.py`), so links are single-use and expire with `PASSWORD_RESET_TIMEOUT`:

| Step | URL |
|---|---|
| Ask for a link | `GET/POST /admin/password_reset/` |
| Confirmation sent | `GET /admin/password_reset/done/` |
| Choose a new password | `GET/POST /admin/reset/<uidb64>/<token>/` |

* Only addresses on **staff** accounts receive mail; a viewer's email is silently ignored, and the
  page always shows the same generic "check your inbox" answer.
* The email subject is "Reset your Fena Tulabe admin password" and the link uses `SITE_URL` when
  set (otherwise the request host), like the site flow.
* Saving a new password redirects to `/admin/login/?reset=1`, which shows a success notice. The
  password-change signal revokes all remember-me tokens for the account, so remembered admin
  browsers must sign in again.
* The reset pages are exempt from the remember-me middleware, so a browser that still holds an
  old `admin_remember_me` cookie can complete a reset instead of being bounced to the login form.

### Viewing the live site

Signed-in staff see a **View live site** link in the admin top bar
(`JAZZMIN_SETTINGS["topmenu_links"]`). It opens `/` in a new tab — the public site exactly as
anonymous viewers get it. To check a subscriber's experience, sign in on the site with that
account.

### Sessions and "Remember me"

Signing in always issues a **browser-session cookie** (`sessionid`): no `Max-Age`, ended by the
browser, after 30 minutes without a request, or 12 hours at most. Ticking **Remember me** adds a
second cookie whose only job is to start a fresh short session after the browser closes:

| | Remember me unchecked | Remember me checked |
|---|---|---|
| Cookies | `sessionid` | `sessionid` + `remember_me` (site) or `admin_remember_me` (admin) |
| Session lifetime | browser close, 30 min idle, 12 h cap | same short session; the remember cookie lasts 30 days |
| Trust level | password | restored sessions are low-trust until the password is re-entered |

The remember cookie is `selector.validator` (`catalog/remember.py`). Only a SHA-256 digest of the
validator is stored in `RememberToken`, never the value itself. Every restore rotates the
validator; the previous digest stays valid for two minutes so parallel tab loads do not count as
reuse. A valid selector with an unknown validator revokes every remember token for that account,
which is the theft-detection signal. Logging out, changing the password, changing the email, or
revoking a device deletes the matching tokens.

The site and the admin have separate remember cookies, so logging out of one does not end the
other. Requests made from a restored session are marked `fena_auth_level = "remember"`:

* `POST /api/profile/`, `POST /api/billing/checkout/` and `POST /api/auth/devices/<id>/revoke/`
  reply `403 {"reauth": true}`; the page shows a **Confirm your password** dialog, posts it to
  `POST /api/auth/reauth/` `{password}`, and retries. Reauth is rate-limited per IP and account.
* Any unsafe request under `/admin/` from a restored admin session (except the login and logout
  views) is signed out and redirected to `/admin/login/?reauth=1&next=…`, so staff must enter
  their password again before saving anything. Admin logouts and password changes revoke the
  `admin_remember_me` token.

To force every remembered browser to sign in again after an incident, delete that account's
`RememberToken` rows in the shell:

```python
python manage.py shell -c "from catalog.models import RememberToken; RememberToken.objects.filter(user_id=<id>).delete()"
```

### Email configuration

`.env` controls the mail backend (`config/settings.py`):

```dotenv
# Local dev (default): emails (including the signup code) are printed to the console instead of sent.
EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend

# Production (SMTP), e.g. Gmail/SES/Mailgun:
EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=smtp.your-provider.com
EMAIL_PORT=587
EMAIL_USE_TLS=True
EMAIL_HOST_USER=you@your-domain.com
EMAIL_HOST_PASSWORD=your-smtp-password
DEFAULT_FROM_EMAIL=Fena Tulabe <no-reply@your-domain.com>
PASSWORD_RESET_TIMEOUT=3600
EMAIL_OTP_MINUTES=10
EMAIL_OTP_MAX_ATTEMPTS=5
EMAIL_OTP_RESEND_SECONDS=60
EMAIL_DNS_CHECK=True
EMAIL_SIGNUP_RATE_PER_HOUR=10
EMAIL_TIMEOUT=15
SITE_URL=https://your-domain.com
```

If the SMTP server is unreachable or rejects the credentials, the request still returns
`{"ok": true}` (so accounts can't be probed) but nothing is sent; the failure is logged as
`Password reset email failed for user <pk>` with the SMTP error. Check the server log
(`runserver` console, gunicorn/nginx log, or Vercel → Deployments → Functions → Logs).

> **Local testing:** with the console backend, submit the forgot-password form and read the reset
> link straight from the `runserver` console output. In production, point `EMAIL_*` at a real SMTP
> provider — Django does not send mail without it. The reset link uses the request's host, so it
> automatically carries your real domain behind nginx (no extra setting needed).
>
> **On Vercel the console backend is not usable** — the "email" only appears in the function logs.
> Add `EMAIL_BACKEND`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS`, `EMAIL_HOST_USER`,
> `EMAIL_HOST_PASSWORD` and `DEFAULT_FROM_EMAIL` as Vercel environment variables (same values as
> `.env`) and redeploy, otherwise users never receive a reset link **or signup verification code**.

#### Brevo quick start (recommended — 300 free emails/day)

1. Create a free account at [brevo.com](https://www.brevo.com) and confirm the verification email.
2. **Verify a sender** (Brevo only sends from verified addresses):
   * Quick option: **Senders, Domains & Dedicated IPs → Senders → Add sender**, then click the
     confirmation link Brevo emails you. Use this address in `DEFAULT_FROM_EMAIL`.
   * Later, verify the whole `fenatulabe.com` domain (DNS records Brevo shows you) and switch
     `DEFAULT_FROM_EMAIL` to `Fena Tulabe <no-reply@fenatulabe.com>`.
3. **Create an SMTP key**: **SMTP & API → SMTP → Create a new SMTP key** (shown once, starts with
   `xsmtpsib-`). This key is the `EMAIL_HOST_PASSWORD`. Note: SMTP keys (`xsmtpsib-...`) are
   different from Brevo HTTP API keys (`xkeysib-...`) — you need the SMTP one.
4. Set in `.env`:

```dotenv
EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=smtp-relay.brevo.com
EMAIL_PORT=587
EMAIL_USE_TLS=True
EMAIL_HOST_USER=<SMTP login from SMTP & API → SMTP, e.g. xxxxxxx@smtp-brevo.com>
EMAIL_HOST_PASSWORD=<xsmtpsib-... key>
DEFAULT_FROM_EMAIL=Fena Tulabe <your verified sender>
```

> **The `EMAIL_HOST_USER` is NOT your Brevo account email.** Brevo shows a dedicated SMTP login
> (format `xxxxxxx@smtp-brevo.com`) at **SMTP & API → SMTP → "Login"**. Using your account email
> as the username fails with `535 Authentication failed` even when the key is correct.

Test with `python manage.py shell -c "from django.core.mail import send_mail; send_mail('Fena Tulabe SMTP test', 'It works.', None, ['your-inbox@example.com'])"`.

**Brevo SMTP error codes:**

| Error | Meaning | Fix |
| --- | --- | --- |
| `535 Authentication failed` | Wrong SMTP login and/or key | Copy the exact `Login` value and an active key from **SMTP & API → SMTP** |
| `525 Unauthorized IP address` | "Blocking unauthorized IP addresses" is active for SMTP keys | **Security → Authorized IPs**: add your IP, or **Deactivate for SMTP keys** |

For local dev, deactivating the IP block is easiest (home IPs change). On the production VPS,
re-enable it and whitelist the server's static IP — a leaked key then can't be used elsewhere.

---

## 16. Payments with Pesapal

Fena Tulabe sells access, not individual titles. Every title is behind a plan; brand-new accounts
get a free trial (`TRIAL_DAYS`, default 7) and the catalogue stays browsable afterwards — only the
player URL and the detail/watch endpoints are gated.

### 16.1 How it works

```
Visitor signs up ──> Subscription (status=trialing, 7 days) ──> can watch
                    │
Plans page ─────────┴─> POST /api/billing/checkout/ ──> Pesapal SubmitOrderRequest
                                                         │
                          redirect_url <────────────────┘  (hosted checkout: M-Pesa,
                                 │                          Airtel Money, cards)
                                 v
                          payer approves ──> Pesapal calls /api/billing/ipn/  (server-to-server)
                                 │        └─> browser returns to payment-return.html
                                 v
                          GET /api/billing/verify/ ──> Pesapal GetTransactionStatus
                                 │
                    payment_status_code == 1 ──> Payment(status=complete).grant_access()
                                                 └─> Subscription(status=active, +N days)
```

Key points:

* **The IPN is never trusted on its own.** Both the webhook and the browser callback re-ask Pesapal
  for `GetTransactionStatus` before anything is granted, so a forged request can't buy access.
* **Renewals stack.** A new term starts at `max(now, latest expiry)`, so paying early never loses days.
* **One trial per account, ever.** `billing.start_trial()` refuses if the user already has any
  `Subscription` row, including an expired trial.
* Sandbox (`cybqa.pesapal.com`) and live (`pay.pesapal.com`) use **different keys and a different
  `ipn_id`**. `PESAPAL_ENV` picks the host.

| `payment_status_code` | Meaning | Our `Payment.status` |
| --- | --- | --- |
| 0 | Invalid | failed |
| 1 | Completed | complete → grants access |
| 2 | Failed | failed |
| 3 | Reversed | reversed |
| 200 | Processing | pending |

### 16.2 `.env` on the server

```dotenv
PESAPAL_ENV=sandbox          # or: live
PESAPAL_CONSUMER_KEY=...     # dashboard.pesapal.com -> Settings -> API Keys
PESAPAL_CONSUMER_SECRET=...
PESAPAL_IPN_ID=...           # printed by the command in 16.3
TRIAL_DAYS=7                 # 0 disables the trial
```

Then create the plans once (they stay editable — prices, durations, perks — in Django Admin under
**Billing → Plans**):

```bash
python manage.py seed_plans
```

Defaults: Weekly $1.99/7d · Monthly $4.99/30d · 6 Months $24.99/180d · Yearly $44.99/365d.

### 16.3 Register the IPN URL (once per environment)

Pesapal must be able to reach the webhook from the internet, so it needs a **public HTTPS** URL.

On the VPS:

```bash
python manage.py pesapal_register_ipn https://fenatulabe.com/api/billing/ipn/
```

For local testing, expose port 8000 with a tunnel first (the same one used for the Bunny webhook):

```bash
devtunnel host -p 8000 --allow-anonymous     # or: cloudflared tunnel --url http://localhost:8000
python manage.py pesapal_register_ipn https://<your-tunnel-host>/api/billing/ipn/
```

The command prints `PESAPAL_IPN_ID=...` — paste that value into `.env` and restart the server.
Registering is a one-time setup; you only repeat it when the public URL or the environment changes.

### 16.4 Sandbox test

**Automated (offline, no Pesapal account needed):** `python manage.py test catalog` runs the whole
billing flow against mocked Pesapal HTTP — token caching, order submission, status codes, the
checkout/verify/IPN endpoints, trial and renewal stacking, the paywall, and the admin re-check
action. Run this after any change to `pesapal.py`, `billing.py`, or the billing views.

**Manual (real sandbox):**

1. `PESAPAL_ENV=sandbox` + sandbox consumer key/secret + the sandbox `ipn_id`.
2. Sign up a fresh account → you should be able to watch immediately (7-day trial).
3. **Plans** → *Choose Monthly* → you land on Pesapal's hosted checkout.
4. Pay with their sandbox test credentials (see their "Simulate a payment" docs — sandbox cards and
   a sandbox M-Pesa number).
5. Pesapal redirects the browser to `payment-return.html`, which calls `/api/billing/verify/`.
   You should see "Payment received" and the banner on **Plans** now shows the paid expiry date.
6. Confirm in Django Admin → **Billing → Payments** that the row is `Complete` and a matching
   **Subscription** exists. If Pesapal was slow, select the payment and run the
   *Re-check status with Pesapal* action.

### 16.5 Going live

1. Complete Pesapal's merchant onboarding and get **live** API keys.
2. Set `PESAPAL_ENV=live`, swap in the live key/secret.
3. Re-run `pesapal_register_ipn` against your real domain and put the new `PESAPAL_IPN_ID` in `.env`.
4. Restart the server, then make one small real purchase to confirm end to end.

### 16.6 Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `Set PESAPAL_CONSUMER_KEY and PESAPAL_CONSUMER_SECRET…` | Keys missing from `.env` | Fill them in and restart `runserver`/gunicorn |
| `Set PESAPAL_IPN_ID in .env` | IPN never registered | Run `pesapal_register_ipn` (§16.3) |
| `Pesapal auth failed: 401` | Sandbox key used against live (or vice versa) | Match `PESAPAL_ENV` to the keys |
| Checkout opens but no access is granted | IPN URL unreachable, and the browser callback was closed early | Admin → Payments → *Re-check status with Pesapal* |
| Plans page says "No plans are on sale yet" | Nothing seeded | `python manage.py seed_plans` |
| A user got two trials | Manual `Subscription` row was added in Admin | `start_trial()` only skips when a row already exists |

### 16.7 Granting access by hand (admin)

Admin accounts (`is_staff`) never expire: they always have access and show `∞` in the navbar, so
the site owner doesn't need a subscription of their own.

To give an ordinary user viewing time without Pesapal:

1. Django Admin → **Billing → Subscriptions** → **Grant access** (button, top right).
2. Pick the account (type to search), enter a number, then pick **Days**, **Weeks** or **Months**
   (1 month = 30 days). Optionally attach a plan so the navbar shows its name.
3. Submit. The term stacks on top of any time the user still has left, so nothing is lost.

The Subscriptions list also shows a **Days left** column and whether each row currently grants
access. Rows created by hand start as *Active* with a 30-day expiry pre-filled.

### 16.8 Offline downloads (admin-controlled, per plan)

The custom player's settings (gear) menu only holds **playback speed** and **quality** — there is
deliberately no download option there. Downloads are a plan perk granted by the admin instead:

1. **Bunny first:** Stream → the library → **Encoding** → enable **MP4 Fallback** (720p is enough;
   the player picks up to 1080p). Bunny only generates MP4s for videos encoded *after* the setting
   is enabled, so re-upload older titles if they should be downloadable.
2. **Django Admin → Billing → Plans:** set **Allow downloads** and **Download limit per term**
   (`0` = unlimited). Leave both at their defaults to keep a plan download-free.
3. **Per subscriber:** **Billing → Movie downloads** lists every title saved, and each
   **Subscription** row has an inline of the same records with a **Downloads** count
   (e.g. `3 / 10`). Delete a record to free that slot again for the current term.

How it behaves:

* Limits are **per term** (`MovieDownload` rows hang off the Subscription), so a renewal or a new
  plan starts the count from zero.
* Re-downloading a title already saved in the same term does **not** use another slot.
* The check runs server-side under a row lock (`select_for_update`), so refreshing the page or
  racing two tabs can't exceed the limit.
* Only titles with `bunny_video_id` + Ready status are offered; episodes of series are not.
* The MP4 link is only returned by `POST /movies/<slug>/download/` after the quota check — it is
  never included in the catalogue JSON, so it can't be scraped or hotlinked.
* Bunny serves MP4s **inline** (the browser plays them). The site says
  "If it starts playing, use your browser's save option" — that is expected.
* Staff accounts bypass plans entirely, so they have no download allowance (`∞` access but no
  buttons); use a normal subscriber account to test the flow.

If downloads 403/404 while everything above is set, check the Bunny pull zone: **Token
Authentication**, **Allowed Referrers** and **Block Direct Access** must all permit plain
`play_720p.mp4` requests for the CDN hostname in `BUNNY_CDN_HOSTNAME`.

---

## 17. The `.env` file

All configuration is read from a single `.env` file in the project root (next to `manage.py`).
`config/settings.py` loads it automatically with `python-dotenv` (line 8), so every variable
below can also be set as a real environment variable (useful on the production server).

### 17.1 Create it

```bash
# Linux / macOS / Git Bash
touch .env

# Windows PowerShell
New-Item .env
```

Then paste the template from §17.2. Save as UTF-8 without BOM.

Generate a fresh `SECRET_KEY` for the machine:

```bash
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
```

`.env` is listed in `.gitignore` — never commit it, and never reuse the dev key in production.

### 17.2 Full template (all supported variables)

```dotenv
# --- Django core ---
SECRET_KEY='paste-a-generated-key-here'
DEBUG=True
ALLOWED_HOSTS=127.0.0.1,localhost
CSRF_TRUSTED_ORIGINS=

# Postgres for Vercel/production (e.g. Neon). Leave empty locally to use SQLite.
DATABASE_URL=

# --- Email (signup verification + password reset, README §15) ---
EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend
EMAIL_HOST=smtp.gmail.com
EMAIL_PORT=587
EMAIL_USE_TLS=True
EMAIL_HOST_USER=
EMAIL_HOST_PASSWORD=
DEFAULT_FROM_EMAIL='Fena Tulabe <no-reply@fenatulabe.com>'
PASSWORD_RESET_TIMEOUT=3600
EMAIL_OTP_MINUTES=10
EMAIL_OTP_MAX_ATTEMPTS=5
EMAIL_OTP_RESEND_SECONDS=60
EMAIL_DNS_CHECK=True
EMAIL_SIGNUP_RATE_PER_HOUR=10

# --- Bunny Stream (README §3-§5) ---
BUNNY_LIBRARY_ID=
BUNNY_API_KEY=
BUNNY_CDN_HOSTNAME=
BUNNY_WEBHOOK_SECRET=

# --- Pesapal billing (README §16) ---
PESAPAL_ENV=sandbox
PESAPAL_CONSUMER_KEY=
PESAPAL_CONSUMER_SECRET=
PESAPAL_IPN_ID=

# --- Access rules ---
TRIAL_DAYS=7

# --- Production only (ignored while DEBUG=True) ---
SECURE_SSL_REDIRECT=True
```

### 17.3 What each variable does

| Variable | Required | Default | Purpose / where to get it |
| --- | --- | --- | --- |
| `SECRET_KEY` | Yes (production) | `dev-only-change-me` | Django signing key. Generate a new one per environment |
| `DEBUG` | No | `True` | `False` in production. Enables secure cookies + HSTS when off |
| `ALLOWED_HOSTS` | Yes (production) | `127.0.0.1,localhost` | Comma-separated hostnames, e.g. `fenatulabe.com,www.fenatulabe.com` |
| `CSRF_TRUSTED_ORIGINS` | Yes (production) | empty | Full origins incl. scheme, e.g. `https://fenatulabe.com` |
| `DATABASE_URL` | No locally, yes on Vercel | empty → SQLite | Postgres URL (Neon etc.). When set, Postgres replaces SQLite |
| `EMAIL_BACKEND` | No | console backend | Local dev prints emails (reset link, signup code) to the terminal |
| `EMAIL_HOST` / `EMAIL_PORT` / `EMAIL_USE_TLS` | No | `localhost` / `587` / `True` | SMTP server for real password-reset emails |
| `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD` | No | empty | SMTP credentials (use an app password, not your login) |
| `DEFAULT_FROM_EMAIL` | No | `Fena Tulabe <no-reply@fenatulabe.demo>` | Sender address on outgoing mail |
| `PASSWORD_RESET_TIMEOUT` | No | `3600` | Reset-link lifetime in seconds |
| `EMAIL_OTP_MINUTES` | No | `10` | Signup verification-code lifetime; accounts stay inactive (and get no trial) until the code is entered |
| `EMAIL_OTP_MAX_ATTEMPTS` | No | `5` | Wrong codes allowed per code before the account locks until a resend |
| `EMAIL_OTP_RESEND_SECONDS` | No | `60` | Minimum seconds between code emails for the same pending account |
| `EMAIL_DNS_CHECK` | No | `True` | Reject signup domains whose MX lookup fails; resolver outages still fail open |
| `EMAIL_SIGNUP_RATE_PER_HOUR` | No | `10` | Signup attempts allowed per IP per hour |
| `SESSION_IDLE_MINUTES` | No | `30` | Minutes without a request before any session ends, remembered or not. The player heartbeat pauses the idle clock while watching |
| `SESSION_ABSOLUTE_HOURS` | No | `12` | Longest a session can last, even with constant activity (applies while watching too); persistence comes from the remember cookie, not a long session cookie |
| `SESSION_REMEMBER_DAYS` | No | `30` | Lifetime of the `remember_me` / `admin_remember_me` cookie and its stored token |
| `REMEMBER_TOKEN_GRACE_SECONDS` | No | `120` | How long the previous validator is still accepted right after rotation (parallel tab loads); after this a mismatch is treated as token theft |
| `ADMIN_SESSION_IDLE_MINUTES` | No | `15` | Minutes of inactivity before a staff `/admin/` session is signed out |
| `WATCH_LEASE_SECONDS` | No | `180` | How long the player's heartbeat keeps the idle timeout paused after the last playback ping. The player pings every 60 s while playing, so a dropped heartbeat still leaves ~3 minutes before the idle clock matters |
| `MAX_SIGNED_IN_DEVICES` | No | `5` | Devices that can stay signed in to one account at once; a new sign-in beyond the limit ends the least recently used session |
| `EMAIL_TIMEOUT` | No | `15` | Seconds to wait on SMTP before giving up (keeps serverless requests fast) |
| `SITE_URL` | No | empty | Base URL in emailed reset links, e.g. `https://fenatulabe.com`. Empty = use the request's host |
| `BUNNY_LIBRARY_ID` | Yes (admin uploads) | empty | Bunny dashboard → Stream → library → API |
| `BUNNY_API_KEY` | Yes (admin uploads) | empty | Bunny Stream `AccessKey` for the same library |
| `BUNNY_CDN_HOSTNAME` | No | empty | Pull-zone hostname; used for the player's HLS stream and for plan-approved MP4 downloads (`play_720p.mp4`), see §16.8 |
| `BUNNY_WEBHOOK_SECRET` | Yes (production) | empty | Shared secret checked by `/api/bunny/webhook/` (§8) |
| `PESAPAL_ENV` | No | `sandbox` | `sandbox` (cybqa.pesapal.com) or `live` (pay.pesapal.com) |
| `PESAPAL_CONSUMER_KEY` | Yes (payments) | empty | Pesapal dashboard → Settings → API Keys |
| `PESAPAL_CONSUMER_SECRET` | Yes (payments) | empty | Same dashboard; differs between sandbox and live |
| `PESAPAL_IPN_ID` | Yes (payments) | empty | Printed by `python manage.py pesapal_register_ipn <https-url>` (§16.3) |
| `TRIAL_DAYS` | No | `7` | Free-trial length granted at signup; `0` disables it |
| `SECURE_SSL_REDIRECT` | No | `True` | Only applied when `DEBUG=False`; set `False` only for plain-HTTP testing |

### 17.4 Rules of thumb

- **Restart the server after editing `.env`** — values are read once at startup.
- Sandbox and live Pesapal keys are **not interchangeable**; switching `PESAPAL_ENV` requires
  swapping the key, secret, and `PESAPAL_IPN_ID` together, then re-registering the IPN.
- Production checklist: new `SECRET_KEY`, `DEBUG=False`, real `ALLOWED_HOSTS`,
  `CSRF_TRUSTED_ORIGINS`, SMTP credentials, and the live Bunny/Pesapal values.
- Check that it loads: `python manage.py check` (prints systems check results, no env errors).

---

## 18. Testing on Vercel

Vercel runs each request in a serverless function with a read-only filesystem, so the local
SQLite file cannot be used there. The project is already wired for Vercel:

- `DATABASE_URL` switches Django from SQLite to Postgres (`config/settings.py`, via `dj-database-url`).
- WhiteNoise serves `/static/` when `DEBUG=False` (`requirements.txt`, `STORAGES`).
- When Vercel sets its `VERCEL` env var, settings automatically allow all `*.vercel.app` hosts
  and CSRF origins, so preview URLs work without edits.

### 18.1 One-time setup

1. **Create a free Postgres** at [neon.tech](https://neon.tech) (or Supabase) and copy the
   connection string — it looks like
   `postgresql://user:password@ep-xxx.eu-central-1.aws.neon.tech/neondb?sslmode=require`.
2. **Vercel → Project → Settings → Environment Variables** (enable for Production *and*
   Preview). Add:

   | Variable | Value |
   | --- | --- |
   | `DATABASE_URL` | your Neon connection string |
   | `DEBUG` | `False` |
   | `SECRET_KEY` | a new random key (generate with the command in §17.1) |
   | `CSRF_TRUSTED_ORIGINS` | optional — `*.vercel.app` is added automatically by the app |
   | `BUNNY_LIBRARY_ID` / `BUNNY_API_KEY` / `BUNNY_CDN_HOSTNAME` / `BUNNY_WEBHOOK_SECRET` | as in `.env` |
   | `PESAPAL_ENV` / `PESAPAL_CONSUMER_KEY` / `PESAPAL_CONSUMER_SECRET` | sandbox values for testing |

3. **Vercel → Settings → Build & Development Settings** — set the Build Command to:

   ```bash
   python manage.py collectstatic --noinput && python manage.py migrate
   ```

4. **Create tables and an admin user** against the Neon database, from your machine:

   ```bash
   # Git Bash / Linux / macOS
   export DATABASE_URL="postgresql://...neon.tech/neondb?sslmode=require"
   python manage.py migrate
   python manage.py createsuperuser

   # Windows PowerShell
   $env:DATABASE_URL="postgresql://...neon.tech/neondb?sslmode=require"
   python manage.py migrate
   python manage.py createsuperuser

   # Windows cmd
   set DATABASE_URL=postgresql://...neon.tech/neondb?sslmode=require
   python manage.py migrate && python manage.py createsuperuser
   ```

5. **Redeploy** (env-var changes only take effect on a new deployment: `vercel --prod` or
   push a commit). Then open:

   - Site: `https://<your-project>.vercel.app/`
   - Admin: `https://<your-project>.vercel.app/admin/` — log in with the superuser from step 4

### 18.2 Testing payments on Vercel

Sandbox Pesapal must be able to reach the deployment's IPN endpoint:

```bash
python manage.py pesapal_register_ipn https://<your-project>.vercel.app/api/billing/ipn/
```

Put the printed `PESAPAL_IPN_ID` into Vercel's env vars and redeploy. The same applies to the
Bunny webhook (README §8) — it needs the public Vercel URL too.

### 18.3 Vercel caveats

- Every request may hit a fresh instance, so the Pesapal access-token cache (in-memory) is
  rebuilt occasionally — harmless, just one extra auth call.
- Uploaded files are not supported (read-only FS), but this project uploads videos straight
  to Bunny via TUS, so nothing local is written.
- Admin image **uploads** (`poster_file`, `backdrop_file`, VJ `photo_file`) still write to
  `MEDIA_ROOT` and raise `OSError: [Errno 30] Read-only file system: '/var/task/media'` on
  Vercel. Use the matching URL fields (`poster`, `backdrop`, `photo`) instead and leave the
  file fields empty — the template helpers fall back to the URL whenever no file is uploaded.
- Vercel is fine for a demo/test deployment; a small VPS (see `recommendations.md`) remains the
  cheaper, simpler option for production.
- Never use live Pesapal keys or `DEBUG=True` on a public preview URL.


