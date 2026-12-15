import { test } from 'node:test';
import assert from 'node:assert/strict';

import { parseNotification, type RawNotification } from '../parser.ts';

const T = Date.UTC(2026, 11, 14, 8, 5);
const n = (packageName: string, title: string, text = '', bigText?: string): RawNotification =>
  ({ packageName, title, text, bigText, postedAt: T });

const GPAY = 'com.google.android.apps.nbu.paisa.user';
const PHONEPE = 'com.phonepe.app';
const PAYTM = 'net.one97.paytm';
const BHIM = 'in.org.npci.upiapp';
const SMS = 'com.google.android.apps.messaging';

type Case = [string, RawNotification, Record<string, unknown>];

const DEBITS: Case[] = [
  ['GPay title', n(GPAY, '₹349 paid to Swiggy', 'Payment successful'),
    { amount: 349, merchantName: 'Swiggy', sourceApp: 'Google Pay' }],
  ['GPay "You paid"', n(GPAY, 'You paid ₹1,250.50 to Rahul Sharma', 'UPI transaction ID: 412345678901'),
    { amount: 1250.5, merchantName: 'Rahul Sharma', upiRef: '412345678901' }],
  ['PhonePe', n(PHONEPE, 'Paid ₹349 to SWIGGY', 'Paid from HDFC Bank a/c XX1234'),
    { amount: 349, merchantName: 'Swiggy', accountLast4: '1234', sourceApp: 'PhonePe' }],
  ['PhonePe payment of', n(PHONEPE, 'Payment of ₹120 to Uber India successful', ''),
    { amount: 120, merchantName: 'Uber India' }],
  ['Paytm', n(PAYTM, 'Paid Rs.89 to Chai Point', 'from Paytm UPI. UPI Ref: 412345678902'),
    { amount: 89, merchantName: 'Chai Point', upiRef: '412345678902' }],
  ['BHIM', n(BHIM, 'Transaction successful',
    'Your payment of Rs 349.00 to swiggy@icici is successful. UPI Ref: 412345678903'),
    { amount: 349, upiVpa: 'swiggy@icici', upiRef: '412345678903', merchantName: undefined }],
  ['HDFC', n(SMS, 'HDFCBK',
    'Rs.349.00 debited from A/c **1234 on 14-12-26 to VPA swiggy@icici (UPI Ref No 412345678904). Not you? Call 18002586161'),
    { amount: 349, accountLast4: '1234', upiVpa: 'swiggy@icici', upiRef: '412345678904', sourceApp: 'Messages' }],
  ['HDFC Sent', n(SMS, 'HDFCBK',
    'Sent Rs.500.00 From HDFC Bank A/C *1234 To ZOMATO LTD On 14/12/26 Ref 412345678905 Not You? Call 18002586161'),
    { amount: 500, merchantName: 'Zomato Ltd', accountLast4: '1234', upiRef: '412345678905' }],
  ['SBI', n(SMS, 'SBIUPI',
    'Dear UPI user A/C X1234 debited by 349.0 on date 14Dec26 trf to SWIGGY Refno 412345678906. If not u? call 1800111109. -SBI'),
    { amount: 349, merchantName: 'Swiggy', accountLast4: '1234', upiRef: '412345678906' }],
  ['ICICI', n(SMS, 'ICICIT',
    'ICICI Bank Acct XX234 debited for Rs 349.00 on 14-Dec-26; SWIGGY credited. UPI:412345678907. Call 18002662 for dispute.'),
    { amount: 349, merchantName: 'Swiggy', upiRef: '412345678907', accountLast4: undefined }],
  ['Axis', n(SMS, 'AXISBK',
    'INR 349.00 debited A/c no. XX1234 14-12-26, 13:35:02 UPI/P2M/412345678908/SWIGGY Not you? SMS BLOCKUPI Cust ID to 919951860002'),
    { amount: 349, merchantName: 'Swiggy', accountLast4: '1234', upiRef: '412345678908' }],
  ['Kotak', n(SMS, 'KOTAKB',
    'Sent Rs.349.00 from Kotak Bank AC X1234 to swiggy@icici on 14-12-26.UPI Ref 412345678909. Not you, https://kotak.com/KBANKT/Fraud'),
    { amount: 349, accountLast4: '1234', upiVpa: 'swiggy@icici', upiRef: '412345678909', merchantName: undefined }],
  ['bigText preferred', n(GPAY, '₹40 paid', 'Payment…', 'Payment of ₹40 to Metro Card Recharge was successful'),
    { amount: 40, merchantName: 'Metro Card Recharge' }],
];

for (const [name, notif, expected] of DEBITS) {
  test(`debit: ${name}`, () => {
    const r = parseNotification(notif);
    assert.ok(r, 'should parse');
    assert.equal(r.type, 'DEBIT');
    assert.equal(r.timestamp, T);
    for (const [k, v] of Object.entries(expected)) {
      assert.deepEqual((r as unknown as Record<string, unknown>)[k], v, `${name}: ${k}`);
    }
  });
}

test('credit: received from', () => {
  // "sent" appears, but in "sent you": money is coming in.
  const r = parseNotification(n(GPAY, 'Rahul Sharma sent you ₹500', 'You received ₹500 from Rahul Sharma'));
  assert.equal(r?.type, 'CREDIT');
  assert.equal(r?.amount, 500);
  assert.equal(r?.merchantName, 'Rahul Sharma');
});

test('credit: "sent you" alone', () => {
  assert.equal(parseNotification(n(PHONEPE, 'Priya sent you ₹250', ''))?.type, 'CREDIT');
});

test('credit: bank account credited', () => {
  const r = parseNotification(n(SMS, 'HDFCBK',
    'Rs.2000.00 credited to a/c XXXXXX1234 on 14-12-26 by a/c linked to VPA rahul@okaxis (UPI Ref No 412345678910).'));
  assert.ok(r);
  assert.equal(r.type, 'CREDIT');
  assert.equal(r.amount, 2000);
  assert.equal(r.upiVpa, 'rahul@okaxis');
});

test('credit: refund', () => {
  const r = parseNotification(n(PHONEPE, 'Refund of ₹349 received', 'from Swiggy'));
  assert.equal(r?.type, 'CREDIT');
});

const REJECTED: [string, RawNotification][] = [
  ['OTP', n(SMS, 'HDFCBK', '123456 is your OTP for payment of Rs 349 to Swiggy')],
  ['failed', n(GPAY, 'Payment of ₹349 to Swiggy failed', 'Money will be refunded')],
  ['collect request', n(PHONEPE, 'Swiggy is requesting ₹349', 'Tap to pay')],
  ['AutoPay pre-debit notice', n(SMS, 'HDFCBK', 'Rs 99.00 will be debited on 21-12-26 towards Razorpay mandate')],
  ['bill reminder', n(PAYTM, 'Electricity bill of Rs 1,240 is due on 20 Dec', 'Pay now')],
  ['promo', n(PHONEPE, 'Get up to ₹100 cashback', 'on your next recharge')],
  ['unknown app', n('com.whatsapp', 'Rahul', 'paid ₹200 to you')],
  ['no amount', n(GPAY, 'Payment successful', 'Your payment to Swiggy is complete')],
  ['no direction', n(GPAY, '₹349', 'Swiggy')],
  ['empty', n(GPAY, '', '')],
  ['zero amount', n(GPAY, '₹0 paid to Swiggy', '')],
  ['balance alert', n(SMS, 'SBI', 'Your A/C X1234 balance is Rs 12,000.00')],
];

for (const [name, notif] of REJECTED) {
  test(`rejected: ${name}`, () => assert.equal(parseNotification(notif), null));
}

test('bank SMS is read from any SMS app, but only when flagged as one', () => {
  const body = 'INR 1.00 debited A/c no. XX1234 15-12-26, 10:14:02 UPI/P2M/412345678908/SWIGGY';
  const viaTruecaller = parseNotification(n('com.truecaller', 'AXISBK', body));
  assert.equal(viaTruecaller?.amount, 1);
  assert.equal(viaTruecaller?.sourceApp, 'Truecaller');

  const other = n('com.example.sms', 'AXISBK', body);
  assert.equal(parseNotification(other), null);
  assert.equal(parseNotification({ ...other, fromSms: true })?.amount, 1);
});

test('a debit alert with an OTP warning in its footer is kept, a real OTP is not', () => {
  const r = parseNotification(n(SMS, 'SBIUPI', 'Rs 1.00 debited from A/c X1234 to SWIGGY. Never share your OTP with anyone.'));
  assert.equal(r?.amount, 1);
  assert.equal(r?.type, 'DEBIT');
  assert.equal(parseNotification(n(SMS, 'SBIUPI', '123456 is your OTP to pay Rs 1.00. Do not share it.')), null);
});

test('card-style alerts built from a custom layout', () => {
  const t = 'com.truecaller';
  assert.equal(parseNotification(n(t, '', '', 'Axis Bank . ₹1.00 . Debit . A/c XX1234'))?.type, 'DEBIT');
  assert.equal(parseNotification(n(t, '', '', 'Axis Bank . ₹500.00 . Credited . A/c XX1234'))?.type, 'CREDIT');
  assert.equal(parseNotification(n(t, 'AXISBK', '₹500 off with your debit card this weekend')), null);
});
