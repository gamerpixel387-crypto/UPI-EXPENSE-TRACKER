# UPI Expense Tracker & AI Financial Coach (MVP)

Android-first app that tracks UPI spending automatically, puts a short pause in
front of impulse payments, and answers money questions by voice, with every
number computed by deterministic code rather than by the language model.

```
backend/   FastAPI + SQLAlchemy (PostgreSQL in prod, SQLite in tests)
mobile/    Expo SDK 58 (React Native) + a local Android native module
```

## How the pieces fit

| Module | Where | Notes |
|---|---|---|
| A. Ingestion + categorisation | `mobile/src/ingestion/parser.ts`, `dedup.ts`; `backend/app/ingestion/` | Notifications are parsed **on the phone**; only amount/payee/ref/time are sent, with a random id so that a resent payment is recognised. AA statements are normalised from ReBIT JSON (`ingestion/aa.py`). The server reconciles notification ↔ AA ↔ manual entries so nothing is double-counted. |
| A. 30-day leak audit | `backend/app/insights.py` | Free onboarding hook (`GET /v1/insights/leak-audit`). |
| B. Limits + cooling-off nudge | `backend/app/budgets.py`; `mobile/modules/upi-listener` | Server decides *whether* to nudge (cached, Redis or in-memory); the phone stores that decision so the overlay works offline. Launch detection uses Usage Access, not Accessibility. |
| C. Habit substitution | `backend/app/insights.py` | Uses `habit_opportunity_cost` from the calculator module. |
| D. Calculators | `backend/app/finance/calculators.py` | `Decimal` math, paisa-exact. EMI is rounded up so schedules close on time. |
| E. Voice assistant | `backend/app/ai/` | Claude picks tools; backend runs them; **every number in the reply is checked against tool output** (`grounding.py`) and the reply is rewritten or replaced with a template if anything is ungrounded. Sarvam for STT/TTS. |
| F. Subscriptions | `backend/app/payments/` | Razorpay UPI AutoPay: Rs 1 addon at mandate auth, Rs 99 plan charge from day 7. Webhook-driven state machine, idempotent on event id. One-tap cancel; cancelling in the trial means no Rs 99 charge. The trial is once per user. |

## Signing in

Phone number, then a 6-digit code (`backend/app/auth.py`). Signing up and signing in are the same steps. Codes last 5 minutes and 5 guesses, and requests are limited per phone and per address. The app then holds a random session token in encrypted storage; the server stores only its hash, so a session can be ended at once (`POST /v1/auth/logout`, or `/logout-all` for a lost phone). It expires after 90 days without use.

For development set `OTP_PROVIDER=dev` (as in `.env.example`). The code is shown in the app only when the request comes from the same computer, which includes a phone linked by USB with `adb reverse`. Otherwise read it in the server log.

## Deleting an account

In the app: Settings, Delete account. Without the app: `/delete-account` on the server, a small page that checks the number with a code (`backend/app/web.py`). Both call `DELETE /v1/me` (`backend/app/accounts.py`), which first ends the Razorpay subscription and deletes nothing if Razorpay can't confirm that. Then the user and every row that belongs to them go for good. New tables with user data must reference `users.id` with `ondelete="CASCADE"`; a test fails until they are covered.

Kept: processed webhook ids, with the link to the person removed, and sign-in codes (with phone number and internet address) for a day, so that deleting an account doesn't reset the SMS limits. If the number has had the Rs 1 trial, the trial's date and an HMAC of the number also stay until two years after the trial, so that signing up again doesn't earn another (`backend/app/trials.py`).

On the phone, the app erases its own copy and stops reading payment alerts until someone signs in again. Other phones signed in to the account, and the phone of someone who used the web page, do the same the next time they reach the server: it answers 410 to a token of a deleted account. For that it keeps the hash of each random token, without a link to the person, until the token would have expired (90 days at most).

## Running

### Backend

Needs Python 3.11+.

```bash
cd backend
python -m venv .venv && .venv/Scripts/activate      # Windows; use bin/activate elsewhere
pip install -e ".[dev]"
pytest --cov=app --cov-report=term-missing
cp .env.example .env                                 # fill in keys
docker compose up -d                                 # Postgres + Redis (optional: SQLite works for dev)
alembic upgrade head                                 # create or update the database
uvicorn app.main:app --reload
```

The voice assistant runs on Claude or, for free local development, on [Ollama](https://ollama.com): set `ASSISTANT_PROVIDER=ollama` in `backend/.env` and run `ollama pull qwen3.5:4b`. Use Claude for real users: one PC answers one question at a time.

Claude needs credentials: `ant auth login` locally, or `ANTHROPIC_API_KEY` in `backend/.env` (restart the backend after changing it).

### Changing the database

After changing `backend/app/models.py`:

```bash
alembic revision --autogenerate --rev-id NNNN -m "what changed"   # NNNN: the next number
alembic upgrade head
```

Read the new file in `backend/app/migrations/versions` before running it. Alembic doesn't notice changed `CHECK` rules or renamed columns: it would drop the old column with its data and add an empty one. A test fails if the migrations and the models disagree.

The tests use SQLite. To run them on PostgreSQL, set `TEST_DATABASE_URL` to an empty database; everything in it is deleted.

### Mobile

```bash
cd mobile
npm install
npm test            # parser + dedup tests (Node 22+)
npm run typecheck
npx expo run:android    # needs a development build: the native module doesn't run in Expo Go
```

The Android build needs CMake 3.31.6, which Gradle does not download by itself (the default version fails on Windows with "Filename longer than 260 characters"; see `plugins/withCmakeVersion.js`). Install it once; on Windows, long paths must also be enabled:

```powershell
& "$env:LOCALAPPDATA\Android\Sdk\cmdline-tools\latest\bin\android.exe" sdk install "cmake;3.31.6"
```

Point the app at your backend with `EXPO_PUBLIC_API_URL` (defaults to `http://10.0.2.2:8000`, the host machine from the Android emulator).

## Before real users

- **Add an SMS provider for sign-in codes.** Sign-in works, but no SMS is sent yet: `OTP_PROVIDER=dev` shows the code in the app and the server log. Write a class with `send(phone, code)` in `app/auth.py`, return it from `get_sender()`, and add its name to `otp_provider` in `app/config.py`. Indian SMS needs DLT registration of the sender and the message text. With `OTP_PROVIDER` unset nobody can sign in.
- **Serve the API over HTTPS only.** The session token is sent with every request. Behind a proxy, set uvicorn's `--forwarded-allow-ips`, or the per-address limit on codes counts everyone as one caller.
- **Give Google Play the deletion link:** `https://<your server>/delete-account`, in Play Console under Data safety. Set the app's public name in `app/web.py`, and list in the Data safety form what is kept after deletion (see above).
- **Set `TRIAL_HASH_KEY`** (see `.env.example`) to a secret of its own, back it up, and never change it. Without it payments stay off.
- **Run `python -m app.daily` once a day** on the server. It erases old sign-in codes, trial records and marks of deleted accounts, and ends lapsed subscriptions.
- **On every deploy, back up the database and run `alembic upgrade head`** before starting the new version. The server refuses to start on a database of another version.
- **Verify in sandboxes:** Razorpay test mode (that the Rs 1 addon is collected at UPI mandate auth with a future `start_at`, and which webhooks fire for it; that cancelling twice at the end of a paid month does no harm), and Sarvam's current STT/TTS field names (`app/ai/speech.py`).
- **AA consent flow** (consent request, approval, FI fetch and decryption) is left to the provider SDK; `POST /v1/aa/fi-data` takes the decrypted data.
- **Play Store declarations:** notification access, Usage Access and "display over other apps" each need a prominent in-app disclosure (the onboarding screen has one) and a Play Console declaration.
