# Deploying to Vercel with a Neon database

The same code runs locally on SQLite and in the cloud on PostgreSQL (Neon). Email stays **simulated** unless you
deliberately switch it on, and nothing is served until you protect it with a password.

## How it differs from running locally

| | Local | Vercel + Neon |
|---|---|---|
| Database | SQLite file `data/basil_brass.db` | Neon Postgres, chosen by `DATABASE_URL` |
| Scheduler | background thread, every 15-30 s | **no thread**; `GET /api/cron/tick` does the same work whenever it is called |
| Access | open on your machine | password required (HTTP Basic), refuses to serve without one |
| Time-travel buttons | simulated mode only | same (only meaningful in simulated mode) |

## What you must do yourself (about 10 minutes)

The Vercel project and its first (preview) deployment are created for you. These steps need your accounts:

1. **Give the project its database.** A Neon project named `basil-brass-rsvp` already exists (region AWS US East 1, database `neondb`).
   In the Neon dashboard open it > *Connect* > choose **Pooled connection** > copy the connection string. In Vercel > project >
   *Settings* > *Environment Variables* add `DATABASE_URL` with that value (mark it Sensitive; Production and Preview).
   (If you use Vercel's Neon integration instead, it sets `DATABASE_URL` for you.) The tables are created on first use,
   inside their own schema: `BASIL_BRASS_PG_SCHEMA=basil_brass` is already set on the project, so even a database shared with other apps is never touched.
   Use the **pooled** string on Vercel; the app selects its schema per transaction, which is what makes pooling safe.
2. **Set the access password.** Project > *Settings* > *Environment Variables* > add `BASIL_BRASS_ACCESS_PASSWORD` with a long password
   of your choice (mark it Sensitive). Anyone opening the site is asked for it (the user name can be anything).
3. **Set the cron secret.** Add `CRON_SECRET` with a long random value (Sensitive). Vercel sends it automatically to its own cron job.
4. **Redeploy** (Deployments > the latest one > Redeploy) so the new variables take effect.
5. Open `https://<your-deployment>/healthz`: it should say `"ok": true`, `"database_reachable": true`, `"access_protection": true`.

## The scheduler on the Hobby plan (important)

`vercel.json` registers one cron job that calls `/api/cron/tick` **once a day**, because Vercel's free (Hobby) plan does not run cron jobs more
often. Reminders and the window closing need much finer timing (for example every minute). Pick one:

- **Free external pinger (recommended on Hobby):** a service such as cron-job.org calls
  `https://<your-domain>/api/cron/tick` every minute with the header `Authorization: Bearer <your CRON_SECRET>`.
- **Vercel Pro:** change the schedule in `vercel.json` to `* * * * *` (every minute) and redeploy.
- Without either, reminders, clarification emails and the final report only happen once a day, or when you press **Run scheduler now** on an event page.

Each call is safe to repeat: every email is reserved in the database first and unique constraints stop duplicates, so overlapping or
repeated calls never send the same email twice.

## Real email with Resend

Set `BASIL_BRASS_EMAIL_MODE=resend`, `BASIL_BRASS_RESEND_API_KEY` (Sensitive) and `BASIL_BRASS_SCHEDULER_SMTP=on` (so the scheduler may send).
Until you verify your own domain at resend.com/domains, Resend only delivers to the address your Resend account was created with
and the sender must be `onboarding@resend.dev` (the default). `BASIL_BRASS_RESEND_ALLOWED_TO` (comma-separated) refuses every other
recipient before anything is sent; guests you do not list show as FAILED in the email log. After verifying a domain, set
`BASIL_BRASS_FROM_ADDRESS` to an address on it and remove the allow-list. Replies are still entered on the event page
(Resend inbound needs a domain); the time-travel buttons are off in this mode, so use short RSVP windows (a few minutes) for tests.

## Real email (SMTP)

Not enabled by this deployment. Everything is simulated until you set `BASIL_BRASS_EMAIL_MODE=smtp` plus the SMTP/IMAP settings (see
`REAL_EMAIL_TEST_PLAN.md`). In that mode the cron endpoint refuses to send unless `BASIL_BRASS_SCHEDULER_SMTP=on` is also set. Do the
real-email test locally first.

## Checking and operating

- `GET /healthz` (public, flags only): backend, whether the database is reachable, whether static files and protection are present.
- Logs: Vercel dashboard > project > *Logs*.
- Roll back: Deployments > an older deployment > *Promote* / *Rollback*.
- Local use is unchanged: `python app.py`.
- Run the tests on both databases: `python -m pytest -q` (SQLite) and `BASIL_BRASS_TEST_BACKEND=postgres python -m pytest -q` (embedded Postgres, needs `pip install -r requirements-dev.txt`).

## Data protection note

Guest names, email addresses and reply texts are stored in the Neon database. The site is protected by the password above and, on new
Vercel projects, by Vercel's own deployment protection. Do not put real guest data in a deployment until both are in place.
