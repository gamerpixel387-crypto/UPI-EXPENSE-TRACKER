"""The one web page: account deletion for people who no longer have the app.

Google Play asks for this link in the Data safety form. It uses the same sign-in
and delete routes as the app.
"""

from __future__ import annotations

import base64
import hashlib

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

APP_NAME = "UPI Expense Tracker"

_STYLE = """
:root { color-scheme: light dark; --bg: #f7f6f3; --card: #fff; --text: #1c1b1f; --muted: #5f5c64; --line: #d5d1ca; --danger: #b3261e; --on-danger: #fff }
@media (prefers-color-scheme: dark) { :root { --bg: #121214; --card: #1d1d20; --text: #f2f0ec; --muted: #a19da6; --line: #3a393f; --danger: #f2b8b5; --on-danger: #3b0b08 } }
* { box-sizing: border-box }
body { margin: 0; padding: 24px 16px; background: var(--bg); color: var(--text); font: 16px/1.5 system-ui, sans-serif }
main { max-width: 30rem; margin: 0 auto; padding: 24px; background: var(--card); border: 1px solid var(--line); border-radius: 16px }
h1 { font-size: 1.4rem; margin: 0 0 12px }
label { display: block; margin-top: 16px; font-weight: 600 }
input, button { width: 100%; padding: 12px; margin-top: 8px; font: inherit; border-radius: 12px; border: 1px solid var(--line); background: transparent; color: inherit }
button { font-weight: 600; cursor: pointer }
button.danger { background: var(--danger); border-color: var(--danger); color: var(--on-danger) }
button:disabled { opacity: .5; cursor: default }
:focus-visible { outline: 3px solid #4c8dff; outline-offset: 2px }
.muted { color: var(--muted); font-size: .9rem }
#status { min-height: 1.5em; margin: 16px 0 0 }
"""

_SCRIPT = """
const $ = (id) => document.getElementById(id);
let phone = '', token = null;
const ids = {};

// The same id when the same thing is sent again, so that a lost answer does no harm.
function idFor(step, value) {
  if (ids[step]?.value !== value) {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    ids[step] = { value, id: Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('') };
  }
  return ids[step].id;
}

async function call(path, method, body) {
  let res;
  try {
    res = await fetch('/v1' + path, { method, headers: {
      ...(body && { 'Content-Type': 'application/json' }),
      ...(token && { Authorization: 'Bearer ' + token }),
    }, body: body && JSON.stringify(body) });
  } catch { throw new Error("Can't reach the server. Check your connection and try again."); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Something went wrong. Please try again.');
  return data;
}

function show(step, message) {
  for (const s of ['phone', 'code', 'confirm', 'done']) $(s + '-step').hidden = s !== step;
  $('status').textContent = message || '';
  $(step + '-step').querySelector('input, button, [tabindex]')?.focus();
}

function on(id, event, work) {
  $(id).addEventListener(event, async (e) => {
    e.preventDefault();
    const buttons = document.querySelectorAll('button');
    buttons.forEach((b) => { b.disabled = true; });
    $('status').textContent = 'Please wait…';
    try { await work(); } catch (err) { $('status').textContent = err.message; }
    buttons.forEach((b) => { b.disabled = false; });
  });
}

function finish(message) { token = null; $('result').textContent = message; show('done'); }

on('phone-step', 'submit', async () => {
  phone = $('phone').value;
  const r = await call('/auth/otp/request', 'POST', { phone, client_id: idFor('phone', phone) });
  delete ids.phone;
  $('code').value = '';
  show('code', r.test_code ? `Test mode: no SMS is sent. Type ${r.test_code}.` : `We sent a 6-digit code to ${phone}.`);
});

on('code-step', 'submit', async () => {
  const code = $('code').value.trim();
  const r = await call('/auth/otp/verify', 'POST', { phone, code, client_id: idFor('code', code) });
  token = r.token;
  if (!r.is_new) return show('confirm');
  await call('/me', 'DELETE'); // checking the code made an empty account: remove it again
  finish('There is no account with this number, so there was nothing to delete.');
});

on('delete', 'click', async () => {
  await call('/me', 'DELETE');
  finish('Your account and its data have been deleted.');
});

on('keep', 'click', async () => {
  await call('/auth/logout', 'POST').catch(() => {});
  finish('Nothing was deleted. You can close this page.');
});

show('phone');
"""

_PAGE = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Delete your {APP_NAME} account</title>
<style>{_STYLE}</style>
</head>
<body>
<main>
<h1>Delete your {APP_NAME} account</h1>
<p>This erases your phone number, income, tracked payments, limits, loans and dues, and signs you out everywhere. If you have Premium, it ends straight away and AutoPay stops. It can't be undone.</p>
<p class="muted">What stays: your number and internet address, for about a day, to stop misuse of sign-in codes. If you've had the ₹1 trial, we keep its date and a scrambled code made from your number until two years after the trial, only so it can't be taken twice. A random code for each phone that was signed in also stays for up to 90 days, so that phone knows to erase its copy. Razorpay keeps its own records of any Premium payments.</p>
<noscript><p>This page needs JavaScript to check that the number is yours.</p></noscript>
<form id="phone-step" hidden>
<label for="phone">Mobile number</label>
<input id="phone" type="tel" autocomplete="tel-national" required>
<button>Send code</button>
</form>
<form id="code-step" hidden>
<label for="code">6-digit code</label>
<input id="code" inputmode="numeric" autocomplete="one-time-code" maxlength="6" required>
<button>Continue</button>
</form>
<div id="confirm-step" hidden>
<p tabindex="-1"><strong>Delete this account for good?</strong></p>
<button id="delete" class="danger" type="button">Delete my account</button>
<button id="keep" type="button">Keep my account</button>
</div>
<div id="done-step" hidden><p id="result" tabindex="-1"></p></div>
<p id="status" role="status"></p>
</main>
<script>{_SCRIPT}</script>
</body>
</html>
"""


def _csp_hash(text: str) -> str:
    return f"'sha256-{base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()}'"


_HEADERS = {
    "Content-Security-Policy": (
        f"default-src 'none'; script-src {_csp_hash(_SCRIPT)}; style-src {_csp_hash(_STYLE)}; "
        "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}

router = APIRouter()


@router.get("/delete-account", response_class=HTMLResponse, include_in_schema=False)
def delete_account_page() -> HTMLResponse:
    return HTMLResponse(_PAGE, headers=_HEADERS)
