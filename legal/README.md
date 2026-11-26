# Fena Tulabe Legal Agreements & User Protection System

This directory contains the legal and user-protection subsystem for the Fena Tulabe Django application. It provides centrally managed, versioned agreements; exact-version consent records; cookie and marketing choices; account deletion; copyright complaints; and privacy, correction, restriction, deletion and refund requests.

> **Status:** The supplied policy text is a draft. It must be reviewed by a qualified Ugandan lawyer before production use, with particular attention to the Copyright and Neighbouring Rights Act, 2006 and the Data Protection and Privacy Act, 2019.
>
> **Important:** User agreements do not grant or replace movie distribution licences. Fena Tulabe must hold the necessary rights for every title, territory and delivery method.

## 1. Current policy set

All seeded documents are version `1.0`, with an effective date of **26 November 2026**.

| Code | Policy | Registration consent | Checkout consent |
|---|---|---:|---:|
| `terms` | Terms and Conditions | Yes | Included |
| `privacy` | Privacy Policy | Yes | Included |
| `age-policy` | Age Restriction Policy | Yes, including 18+ confirmation | Included |
| `subscriptions` | Subscription & Payment Agreement | No | Yes |
| `refunds` | Refund & Cancellation Policy | No | Yes |
| `copyright` | Copyright Policy | No | No |
| `cookies` | Cookie Policy | No | No |
| `acceptable-use` | Acceptable Use Policy | No | No |
| `parental-guidance` | Parental Guidance Policy | No | No |
| `account-sharing` | Account Sharing Policy | No | No |
| `content-removal` | Content Removal Policy | No | No |
| `service-availability` | Service Availability Policy | No | No |

“Included” means the registration policies are also part of the checkout consent scope. The checkout dialog displays only documents that are still pending for the signed-in user.

## 2. Main behaviours

### Registration and Google signup

- New accounts must accept the current Terms, Privacy Policy and Age Restriction Policy.
- The user must separately confirm that they are at least 18 years old.
- Marketing emails are optional and are not bundled with legal consent.
- Google OAuth users review and accept the same required agreements before the account is created.
- Signup does not display Pesapal or start payment checkout.

### Revised agreements

- The system compares the user’s accepted document versions with the latest published versions.
- Users with pending agreements are directed to `/legal/agreements/`.
- Acceptance is recorded against the exact document, version, title and SHA-256 content hash.
- Repeated acceptance of the same version refreshes its evidence rather than creating a duplicate row.
- Accepting a revised version preserves the previous version’s acceptance record.

### Premium checkout

- The Subscription & Payment Agreement and Refund & Cancellation Policy must be accepted before payment when they are pending.
- Premium plans are fixed-term purchases and do not renew automatically.
- Consent is recorded before the Pesapal request is initiated.
- If Pesapal cannot be used, the user sees a setup message instead of a technical gateway exception. Administrators can still inspect the technical error in the payment record.

### Cookies and marketing

- Essential cookies remain enabled for sessions, CSRF protection, security, remembered sessions and consent records.
- Analytics and marketing cookies default to off.
- Guest choices are stored in the URL-encoded `fena_cookie_consent` cookie for up to 180 days.
- Member choices are stored in `UserLegalPreference`.
- Marketing-email permission is independent of cookie permission.

### Account deletion

- Deletion requires typing `DELETE` and acknowledging the consequences.
- Remembered sessions may require password reauthentication first.
- The account is deactivated and anonymised; this is not an unconditional hard deletion.
- Linked sessions, devices and remember-me tokens are revoked.
- Limited user, consent and transaction records may be retained where required for security, fraud prevention, accounting or legal obligations.
- Rights requests linked to the account are anonymised.
- After completion, the user is signed out and redirected to `/login.html?deleted=1`.

### Complaints and rights requests

- Copyright complaints use `/legal/copyright-complaint/`.
- Privacy, correction, deletion, objection, restriction, refund and other requests use `/legal/request/`.
- Both forms use validation, a honeypot field and per-IP throttling.
- Copyright complaints record identity, affected work, URLs, rights details, declarations, signature, IP address and user agent.
- Staff review complaints and requests in the Django admin.

## 3. URLs

### Public pages

| URL | Purpose |
|---|---|
| `/legal/` | Searchable legal centre |
| `/legal/<policy-code>/` | Latest published policy |
| `/legal/copyright-complaint/` | Copyright complaint form |
| `/legal/request/` | Privacy, correction, deletion, restriction and refund form |

### Authenticated pages

| URL | Purpose |
|---|---|
| `/legal/agreements/` | Pending agreements and acceptance history |
| `/legal/google-consent/` | Consent step for new Google OAuth accounts |

### JSON APIs

| Method | URL | Purpose |
|---|---|---|
| `POST` | `/api/legal/accept/` | Record registration or checkout consent |
| `GET` | `/api/legal/cookies/` | Read effective cookie preferences |
| `POST` | `/api/legal/cookies/` | Save cookie preferences |
| `POST` | `/api/legal/account/deletion/` | Confirm and complete account deletion |

All mutating requests require the normal Django CSRF protection. Authenticated endpoints require an active session.

## 4. Administration

Open `/admin/` and use the **Legal & compliance** group.

### Publishing a revised agreement

1. Open **Legal documents**.
2. Use **Save as new** on the published document, or create a new document manually.
3. Choose a new version, such as `1.1`.
4. Enter the revised title, summary and plain-text content.
5. Keep it unpublished while it is under review.
6. Publish it manually or use the **Publish selected draft agreements** action.
7. Confirm that the new version appears in `/legal/` and that affected users see it as pending.
8. Notify users through an appropriate channel when a material change requires notice.

Published document content and metadata are immutable. Do not edit a published version in place; create a new version instead. Publication also requires a publication date and non-empty content.

### Acceptance records

- Acceptance rows cannot be added or deleted through the admin.
- Staff can revoke selected accepted records.
- Records include the accepted version, title, content hash, timestamp, source, IP address, user agent and revocation timestamp.

### Copyright complaints

Staff can:

- Link a complaint to the affected catalog movie.
- Mark it as under review.
- Record resolution notes.
- Mark it as actioned, not upheld or resolved.
- Record the review timestamp.

Linking a complaint does not itself remove or restrict content. Staff must perform and document the appropriate catalog action separately.

### Rights and refund requests

Staff can mark requests as under review, completed or not upheld, and record resolution notes. Refund decisions must follow the published policy, applicable consumer law and the actual payment record.

## 5. Data model

| Model | Purpose |
|---|---|
| `AgreementType` | Policy identity and consent-scope flags |
| `LegalDocument` | Immutable published versions and editable drafts |
| `AgreementAcceptance` | Exact-version acceptance evidence |
| `UserLegalPreference` | Cookie and marketing preferences |
| `CopyrightComplaint` | Rights-holder complaint and review workflow |
| `RightsRequest` | Privacy, correction, deletion, restriction and refund workflow |
| `AccountDeletionConfirmation` | Account-deletion confirmation evidence |

The principal services are in `legal/services.py`. Draft policy source content is in `legal/defaults.py`. Public templates are under `templates/legal/`, and the legal interface assets are under `legal/static/legal/`.

## 6. Installation and upgrades

Run commands from the project root.

```powershell
cd "C:\Users\KALEGGA M\Desktop\django-movie-website-main"
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py check
```

The initial legal migration creates the schema. The seed migration creates the twelve agreement types and their version `1.0` documents. Seed data is not a substitute for legal review.

For PostgreSQL production deployments, configure `DATABASE_URL` locally or in the deployment environment. Never commit database credentials or live API keys.

## 7. Testing

```powershell
python manage.py test legal --verbosity 2
python manage.py test --verbosity 1
python manage.py makemigrations --check --dry-run
node --check static/app.js
node --check legal/static/legal/legal.js
```

The tests cover consent validation, version history, revised agreements, signup, Google consent, checkout consent, cookie persistence, marketing separation, complaint validation, rights requests, account deletion, payment failure messaging and safe policy rendering.

When changing CSS or JavaScript, also verify phone, tablet and desktop layouts in both light and dark themes. Bump the asset query version in `templates/base.html` when deploying changed assets.

## 8. Deployment checklist

1. Complete the Ugandan legal review and approve the final policy wording.
2. Confirm the legal entity name, registered address, data-controller contact, privacy contact and copyright contact.
3. Confirm governing law, dispute resolution, refund timelines and any mandatory consumer disclosures.
4. Confirm the actual cookie and local-storage inventory against the Cookie Policy.
5. Confirm the retention schedule against database, backup, payment and security practices.
6. Confirm that every available movie has the required distribution rights.
7. Run migrations, tests and `collectstatic`.
8. Set `DEBUG=False` and configure production security settings.
9. Configure trusted origins, HTTPS, database backups and monitored error logging.
10. Test signup, revised-agreement prompts, checkout consent, cookie choices, complaint submission and account deletion in production.
11. Register and verify the Pesapal IPN URL when online payments are enabled.
12. Train staff on agreement publishing, complaint investigation, rights requests and refund decisions.

For the documented nginx/Gunicorn VPS setup, see the main project README. After deployment:

```bash
cd /srv/fenatulabe
source .venv/bin/activate
python manage.py migrate
python manage.py collectstatic --noinput
sudo systemctl restart gunicorn-fenatulabe.service
```

## 9. Ugandan legal-review checklist

Before launch, ask qualified Ugandan counsel to review at least the following:

- Correct identification of the service operator and data controller.
- Lawful grounds and disclosure for personal-data processing.
- Data-subject request procedures and response timelines.
- Cross-border transfers, processors and payment-provider disclosures.
- Retention, backup deletion and breach-response obligations.
- Consumer, electronic-transaction and payment requirements.
- Refund eligibility, cancellation wording and statutory rights.
- Copyright ownership, licensing, complaints, counter-notices and takedown procedures.
- Age restrictions and parental-guidance wording.
- Enforceability of account limits, suspension, disclaimers and liability limitations.
- Governing law, jurisdiction and dispute-resolution provisions.
- Whether notices, consent records or policies must be provided in another form or language.

## 10. Operational cautions

- This README documents the implementation; it is not legal advice.
- Do not place secrets, live Pesapal credentials, database URLs or private keys in policy text or documentation.
- Do not publish draft agreements accidentally.
- Do not overwrite published versions to make a correction.
- Do not treat a copyright complaint as proof of infringement; investigate it.
- Do not promise content availability, uninterrupted streaming or distribution rights that the service cannot guarantee.
- Do not describe account deletion as immediate erasure of every record unless the actual systems and lawful retention obligations support that statement.
