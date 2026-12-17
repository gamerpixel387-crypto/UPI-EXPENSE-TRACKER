import { accountDeleted, endSession, getToken } from './session';

const BASE = (process.env.EXPO_PUBLIC_API_URL ?? 'http://10.0.2.2:8000').replace(/\/$/, '') + '/v1';

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = getToken();
  const headers: Record<string, string> = { ...(init.headers as Record<string, string>) };
  if (token) headers.Authorization = `Bearer ${token}`;
  if (init.body && typeof init.body === 'string') headers['Content-Type'] = 'application/json';
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, { ...init, headers });
  } catch {
    // Network failure: status 0, and a message people can act on.
    throw new ApiError(0, "Can't reach the server. Check your connection and try again.");
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      if (typeof body.detail === 'string') detail = body.detail; // a list when the input was malformed
    } catch {}
    // Signed out on the server. Ignore late replies to a token we no longer use.
    if (res.status === 401 && token && token === getToken()) await endSession();
    // Not awaited: erasing waits for payments being sent, and this may be that request.
    if (res.status === 410 && token && token === getToken()) void accountDeleted();
    throw new ApiError(res.status, detail || 'Something went wrong. Please try again.');
  }
  return res.json() as Promise<T>;
}

const json = (body: unknown) => JSON.stringify(body);

// ---- types mirrored from the backend ----
export interface BudgetRow {
  budget_id: number;
  period: 'DAILY' | 'WEEKLY' | 'MONTHLY';
  category: string | null;
  limit: number;
  spent: number;
  remaining: number;
  pct_used: number;
  alert_threshold_pct: number;
  threshold_crossed: boolean;
  exceeded: boolean;
}
export interface BudgetStatus {
  ist_date: string;
  budgets: BudgetRow[];
  nudge: { should_nudge: boolean; remaining_today: number | null; message: string | null; locked?: boolean };
}
export interface Leak {
  kind: string;
  label: string;
  category: string;
  total: number;
  count: number;
  headline: string;
}
export interface Due {
  name: string;
  type: string;
  amount: number;
  due_date: string;
  days_until_due: number;
}
export interface Subscription {
  status: string;
  premium: boolean;
  /** The ₹1 trial is once per person. */
  trial_available: boolean;
  trial_end_date: string | null;
  renews_at: string | null;
  access_until: string | null;
}
export interface AssistantCard {
  tool: string;
  data: Record<string, any>;
}
export interface AssistantResult {
  text: string;
  cards: AssistantCard[];
  grounded: boolean;
  transcript?: string;
  language?: string;
  audio_base64?: string | null;
}
export interface TxnIn {
  /** The same for every attempt to send one payment. */
  client_id: string;
  amount: string;
  type: 'DEBIT' | 'CREDIT';
  merchant_name?: string;
  upi_vpa?: string;
  upi_ref?: string;
  bank_account_last4?: string;
  timestamp: string;
  source: 'NOTIFICATION' | 'MANUAL';
  category?: string;
  note?: string;
}

export const api = {
  requestCode: (phone: string, client_id: string) =>
    request<{ expires_in: number; resend_after: number; test_code?: string }>(
      '/auth/otp/request', { method: 'POST', body: json({ phone, client_id }) }),
  verifyCode: (phone: string, code: string, client_id: string) =>
    request<{ token: string; user_id: number; is_new: boolean }>(
      '/auth/otp/verify', { method: 'POST', body: json({ phone, code, client_id }) }),
  logout: (everywhere: boolean) =>
    request(everywhere ? '/auth/logout-all' : '/auth/logout', { method: 'POST' }),
  deleteAccount: () => request('/me', { method: 'DELETE' }),
  updateMe: (profile: { monthly_income?: number }) =>
    request('/me', { method: 'PATCH', body: json(profile) }),
  addTransaction: (t: TxnIn) =>
    request<{ status: string }>('/transactions', { method: 'POST', body: json(t) }),
  addTransactions: (t: TxnIn[]) =>
    request<Record<string, number>>('/transactions/batch', { method: 'POST', body: json(t) }),
  budgetStatus: () => request<BudgetStatus>('/budgets/status'),
  setBudget: (period: BudgetRow['period'], limit_amount: number, category?: string) =>
    request('/budgets', { method: 'PUT', body: json({ period, limit_amount: limit_amount.toFixed(2), category }) }),
  leakAudit: () => request<{ leaks: Leak[]; discretionary_spend: number; window_days: number }>('/insights/leak-audit'),
  dues: () => request<{ dues: Due[]; total_monthly_emi: number; total_monthly_interest: number }>('/dues'),
  subscription: () => request<Subscription>('/subscription'),
  checkout: (plan: 'monthly' | 'yearly') =>
    request<{ subscription_id: string; key_id: string; renews_at: string; trial_amount_rupees: number }>(
      `/subscription/checkout?plan=${plan}`, { method: 'POST' }),
  cancel: () => request<{ status: string; access_until: string | null }>('/subscription/cancel', { method: 'POST' }),
  ask: (text: string, language?: string) =>
    request<AssistantResult>('/assistant/query', { method: 'POST', body: json({ text, language }) }),
  askVoice: (uri: string, language?: string) => {
    const form = new FormData();
    // React Native's FormData accepts { uri, name, type } for files.
    form.append('audio', { uri, name: 'query.m4a', type: 'audio/m4a' } as unknown as Blob);
    if (language) form.append('language', language);
    return request<AssistantResult>('/assistant/voice', { method: 'POST', body: form });
  },
};
