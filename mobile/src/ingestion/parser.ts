/**
 * UPI notification parser. Runs on the phone: raw notification text never leaves
 * the device, only the structured fields below are synced.
 *
 * Covers UPI-app notifications (GPay, PhonePe, Paytm, BHIM, CRED, Amazon Pay) and
 * bank alerts (HDFC, SBI, ICICI, Axis, Kotak) as they appear in a bank app's or
 * the SMS app's notification. Fields are found by shape (12-digit UPI ref, token
 * with "@", "A/c XX1234") rather than by fixed position, because banks change
 * their templates without notice. Every template we know of has a fixture in
 * __tests__/parser.test.ts; add one there whenever a new format shows up.
 *
 * Pure TypeScript with no imports so it runs under Node's test runner as well
 * as in the app.
 */

export type TxnType = 'DEBIT' | 'CREDIT';

export interface RawNotification {
  packageName: string;
  title?: string | null;
  text?: string | null;
  bigText?: string | null;
  postedAt: number; // epoch ms
  key?: string; // same key = the same notification, updated
  fromSms?: boolean; // posted by the user's SMS app, whichever one that is
}

export interface ParsedTxn {
  amount: number; // rupees, 2dp
  type: TxnType;
  merchantName?: string;
  upiVpa?: string;
  upiRef?: string;
  accountLast4?: string;
  timestamp: number; // epoch ms (notification post time)
  sourceApp: string;
  notificationKey?: string;
}

export const UPI_APP_PACKAGES: Record<string, string> = {
  'com.google.android.apps.nbu.paisa.user': 'Google Pay',
  'com.phonepe.app': 'PhonePe',
  'net.one97.paytm': 'Paytm',
  'in.org.npci.upiapp': 'BHIM',
  'com.dreamplug.androidapp': 'CRED',
  'in.amazon.mShop.android.shopping': 'Amazon Pay',
};

export const BANK_PACKAGES: Record<string, string> = {
  'com.snapwork.hdfc': 'HDFC Bank',
  'com.hdfcbank.payzapp': 'HDFC PayZapp',
  'com.sbi.lotusintouch': 'SBI YONO',
  'com.sbi.upi': 'BHIM SBI Pay',
  'com.csam.icici.bank.imobile': 'ICICI iMobile',
  'com.axis.mobile': 'Axis Mobile',
  'com.msf.kbank.mobile': 'Kotak',
};

/** SMS apps: their notifications carry bank alerts. Opt-in in settings. */
export const SMS_APP_PACKAGES: Record<string, string> = {
  'com.google.android.apps.messaging': 'Messages',
  'com.samsung.android.messaging': 'Samsung Messages',
  'com.truecaller': 'Truecaller',
};

export function sourceAppFor(pkg: string): string | undefined {
  return UPI_APP_PACKAGES[pkg] ?? BANK_PACKAGES[pkg] ?? SMS_APP_PACKAGES[pkg];
}

// Things that look like payments but are not money that moved.
const REJECT = new RegExp(
  [
    '\\botp\\b', 'one time password', '\\bfailed\\b', '\\bdeclined\\b', 'unsuccessful',
    '\\bpending\\b', 'requested', 'request(?:ed)? money', 'collect request', 'is requesting',
    'will be debited', 'to be debited', 'due on', '\\bis due\\b', 'due date', 'reminder',
    'cashback (?:offer|upto|up to)', 'get up to', 'win ', 'pre-?debit', 'mandate (?:created|registered)',
    'autopay (?:set ?up|registered)', 'balance is', 'avl bal is', 'insufficient',
  ].join('|'),
  'i',
);

// Bank footers that would otherwise trip the OTP rule on a real debit alert.
const OTP_WARNING = /\b(?:do not|don'?t|never)\s+(?:ever\s+)?(?:share|disclose)\b[^.;\n]*/gi;

const AMOUNT = /(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d{1,2})?)/i;
const AMOUNT_NO_CURRENCY = /\b(?:debited|credited)\s+(?:by|with|for)\s+([\d,]+(?:\.\d{1,2})?)/i;
const DEBIT_WORDS = /\b(debited|debit(?!\s*card)|withdrawn|paid|sent|payment of|spent|deducted|transferred|purchase)\b/i;
const CREDIT_WORDS = /\b(received|refund(?:ed)?|credited to (?:your )?a\/?c|a\/?c\s*\S*\s*(?:is\s+)?credited|credited|reversed)\b/i;
const STRONG_CREDIT = /\b(sent you|you received|you have received|received (?:₹|rs\.?|inr)|refund(?:ed)?\b)/i;
const REF =
  /(?:upi\s*ref(?:\.|erence)?\s*(?:no\.?|number|id)?|ref(?:erence)?\s*(?:no\.?|number|id)?|refno|rrn|utr|upi)\s*[:.\-]?\s*(\d{12})(?!\d)/i;
const BARE_REF = /(?<!\d)(\d{12})(?!\d)/;
const VPA = /\b([a-z0-9._-]{2,256}@[a-z]{2,64})\b/i;
const ACCOUNT = /\b(?:a\/?c|acct|account|ac)\b\.?\s*(?:no\.?)?\s*[*xX]*\s*(\d{3,6})\b/i;

const MERCHANT_PATTERNS: RegExp[] = [
  // "₹349 paid to Swiggy", "Paid ₹349 to Swiggy", "You paid ₹349.00 to Swiggy", "payment of Rs 349 to X"
  /(?:paid|sent|payment of\s+(?:₹|rs\.?|inr)\s*[\d,.]+)\s+(?:(?:₹|rs\.?|inr)\s*[\d,.]+\s+)?to\s+(.+?)(?=\s+(?:on|from|via|using|is|was|has|successful|successfully|\(|ref|upi)\b|[.;,(\n]|$)/i,
  // SBI: "trf to SWIGGY Refno"
  /\btrf to\s+(.+?)(?=\s+ref|\s+on\b|[.;]|$)/i,
  // ICICI: "...; SWIGGY credited."
  /;\s*([^;]+?)\s+credited\b/i,
  // Axis: "UPI/P2M/412345678901/SWIGGY"
  /upi\/p2[mp]\/\d{12}\/([^/\n]+?)(?=\/|\s|$)/i,
  // Generic "to VPA x@y" / "to X on"
  /\bto\s+(?:vpa\s+)?(.+?)(?=\s+(?:on|ref|via|from)\b|\s*\(|[.;\n]|$)/i,
];
const CREDIT_FROM = /\b(?:from|by)\s+(?:vpa\s+)?(.+?)(?=\s+(?:on|ref|via|to|in)\b|\s*\(|[.;\n]|$)/i;

const NOT_A_MERCHANT = /^(?:your|you|a\/?c|ac|acct|account|bank|beneficiary|the)\b|\b(?:bank|a\/c)$/i;

function clean(text: string): string {
  return text.replace(/\s+/g, ' ').trim();
}

function toAmount(raw: string): number | undefined {
  const n = Number(raw.replace(/,/g, ''));
  return Number.isFinite(n) && n > 0 ? Math.round(n * 100) / 100 : undefined;
}

function tidyName(raw: string | undefined): string | undefined {
  if (!raw) return undefined;
  let name = raw.replace(/\s+/g, ' ').trim().replace(/^[-:\s]+|[-:,\s]+$/g, '');
  if (!name || name.length > 60 || NOT_A_MERCHANT.test(name)) return undefined;
  if (/^[\d\s*xX]+$/.test(name)) return undefined;
  if (name === name.toUpperCase() && /[A-Z]/.test(name)) {
    name = name.toLowerCase().replace(/\b[a-z]/g, (c) => c.toUpperCase());
  }
  return name;
}

export function parseNotification(n: RawNotification): ParsedTxn | null {
  const sourceApp = sourceAppFor(n.packageName) ?? (n.fromSms ? 'SMS' : undefined);
  if (!sourceApp) return null;

  // Prefer bigText (the expanded notification) but keep the title: UPI apps put
  // the amount in the title and only "Payment successful" in the body.
  const body = n.bigText && n.bigText.length > (n.text ?? '').length ? n.bigText : n.text ?? '';
  const text = clean(`${n.title ?? ''} . ${body}`);
  if (!text || REJECT.test(text.replace(OTP_WARNING, ''))) return null;

  const amountRaw = AMOUNT.exec(text)?.[1] ?? AMOUNT_NO_CURRENCY.exec(text)?.[1];
  const amount = amountRaw ? toAmount(amountRaw) : undefined;
  if (amount === undefined) return null;

  const isDebit = DEBIT_WORDS.test(text);
  const isCredit = CREDIT_WORDS.test(text);
  if (!isDebit && !isCredit) return null;
  // "X sent you ₹500" contains "sent" but is money coming in.
  const type: TxnType = STRONG_CREDIT.test(text) || !isDebit ? 'CREDIT' : 'DEBIT';

  const looksUpi = /\bupi\b|@|vpa/i.test(text) || sourceApp in invert(UPI_APP_PACKAGES);
  const upiRef = REF.exec(text)?.[1] ?? (looksUpi ? BARE_REF.exec(text)?.[1] : undefined);
  const upiVpa = VPA.exec(text)?.[1]?.toLowerCase();

  const acct = ACCOUNT.exec(text)?.[1];
  const accountLast4 = acct && acct.length >= 4 ? acct.slice(-4) : undefined;

  let merchantName: string | undefined;
  if (type === 'DEBIT') {
    for (const re of MERCHANT_PATTERNS) {
      const candidate = tidyName(re.exec(text)?.[1]);
      if (candidate) {
        merchantName = candidate;
        break;
      }
    }
  } else {
    merchantName = tidyName(CREDIT_FROM.exec(text)?.[1]);
  }
  if (merchantName && merchantName.includes('@')) merchantName = undefined; // it was the VPA

  return {
    amount,
    type,
    ...(merchantName ? { merchantName } : {}),
    ...(upiVpa ? { upiVpa } : {}),
    ...(upiRef ? { upiRef } : {}),
    ...(accountLast4 ? { accountLast4 } : {}),
    timestamp: n.postedAt,
    sourceApp,
    ...(n.key ? { notificationKey: n.key } : {}),
  };
}

function invert(o: Record<string, string>): Record<string, string> {
  return Object.fromEntries(Object.entries(o).map(([k, v]) => [v, k]));
}
