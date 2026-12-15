import { View } from 'react-native';

import type { AssistantCard } from '../lib/api';
import { Body, Card, inr, Muted } from './ui';

/** Visual cards rendered next to the spoken answer, straight from tool results. */
export function AssistantCards({ cards }: { cards: AssistantCard[] }) {
  return (
    <View>
      {cards.map((c, i) => (
        <Card key={i}>
          <CardBody card={c} />
        </Card>
      ))}
    </View>
  );
}

function Row({ k, v }: { k: string; v: string }) {
  return (
    <View style={{ flexDirection: 'row', justifyContent: 'space-between', paddingVertical: 3 }}>
      <Muted>{k}</Muted>
      <Body style={{ fontWeight: '600' }}>{v}</Body>
    </View>
  );
}

function CardBody({ card }: { card: AssistantCard }) {
  const d = card.data;
  switch (card.tool) {
    case 'get_spending_summary':
      return (
        <>
          <Row k={`Spent (${String(d.timeframe).replace(/_/g, ' ')})`} v={inr(d.total_spent)} />
          <Row k="Payments" v={String(d.transaction_count)} />
          {d.budget && <Row k="Budget left" v={inr(d.budget.remaining)} />}
          {(d.top_merchants as { merchant: string; total: number }[]).slice(0, 3).map((m) => (
            <Row key={m.merchant} k={m.merchant} v={inr(m.total)} />
          ))}
        </>
      );
    case 'simulate_emi_prepayment':
      return (
        <>
          {d.loan_name && <Body style={{ fontWeight: '700' }}>{d.loan_name}</Body>}
          <Row k="Extra each month" v={inr(d.extra_monthly_payment)} />
          <Row k="Interest saved" v={inr(d.interest_saved)} />
          <Row k="Months saved" v={String(d.months_saved)} />
          <Row k="Debt-free by" v={d.new_debt_free_date} />
        </>
      );
    case 'simulate_sip_wealth':
      return (
        <>
          <Row k="You invest" v={inr(d.invested_amount)} />
          <Row k="Projected gain" v={inr(d.wealth_gained)} />
          <Row k={`Value after ${d.years} yrs`} v={inr(d.maturity_value)} />
          <Muted style={{ marginTop: 6 }}>{d.disclaimer}</Muted>
        </>
      );
    case 'calculate_budget_allocation':
      return (
        <>
          <Row k="Needs (incl. EMIs)" v={inr(d.needs.total)} />
          <Row k="Wants" v={inr(d.wants)} />
          <Row k="Savings" v={inr(d.savings_and_investments)} />
          <Row k="Emergency fund goal" v={inr(d.emergency_fund_target)} />
          {(d.warnings as string[]).map((w) => <Muted key={w} style={{ marginTop: 4 }}>{w}</Muted>)}
        </>
      );
    case 'get_upcoming_dues':
      return (
        <>
          <Row k="Monthly EMIs" v={inr(d.total_monthly_emi)} />
          <Row k="Interest this month" v={inr(d.total_monthly_interest)} />
          {(d.dues as { name: string; amount: number; due_date: string }[]).map((x) => (
            <Row key={x.name} k={`${x.name} · ${x.due_date}`} v={inr(x.amount)} />
          ))}
        </>
      );
    default:
      return null;
  }
}
