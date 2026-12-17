// Next up (home): the agent status strip, then at most five action cards, most urgent first; the rest are listed
// compactly. On the side: messages from the agent, approved emails waiting to go out, and the latest activity.
import { useMemo, useState } from 'react';
import type { SendResult } from '../lib/adapter';
import { feed } from '../lib/activity';
import { KIND_INFO, approvedWaiting, nextUp, openAlerts, type NextItem } from '../lib/nextup';
import { isSendable, planSend } from '../lib/sender';
import { agentSettings } from '../lib/settings';
import { isRecord, toText } from '../lib/safe';
import { fmtWeekday } from '../lib/time';
import type { Notification } from '../lib/types';
import { useApp } from '../store';
import { Badge, Empty, cx } from '../ui/common';
import { ActionCard } from './cards';
import { AgentStrip, AppLink, useOppView, whenText } from './parts';

export const MAX_CARDS = 5;

export function useNextUp(): NextItem[] {
  const { db, ix, vx, now, tz } = useApp();
  return useMemo(() => nextUp(db, ix, vx, now, tz), [db, ix, vx, now, tz]);
}

export function NextUpView() {
  const { now, tz } = useApp();
  const items = useNextUp();
  const top = items.slice(0, MAX_CARDS);
  const rest = items.slice(MAX_CARDS);
  return (
    <>
      <div className="page-head">
        <h1>Next up</h1>
        <p className="meta">
          {fmtWeekday(now, tz)} · {items.length === 0 ? 'Nothing needs you right now.' : `${items.length} thing${items.length === 1 ? '' : 's'} need${items.length === 1 ? 's' : ''} you, most urgent first.`}
        </p>
      </div>
      <AgentStrip />
      <div className="nextup-grid">
        <div className="nextup-main" data-role="cards">
          {top.length === 0 && (
            <div className="card calm-empty">
              <p><strong>All clear.</strong> The agent keeps working and asks you here when it needs a decision.</p>
              <p className="meta">See what it is doing on the <a href="#activity">Activity</a> page, or every job on the <a href="#board">Board</a>.</p>
            </div>
          )}
          {top.map((it) => <ActionCard key={it.key} item={it} />)}
          {rest.length > 0 && <AlsoWaiting items={rest} />}
        </div>
        <aside className="nextup-side" aria-label="More from the agent">
          <AgentMessages />
          <WaitingToSend />
          <Latest />
        </aside>
      </div>
    </>
  );
}

function AlsoWaitingRow({ it }: { it: NextItem }) {
  const { ix, now, tz } = useApp();
  const view = useOppView(it.oppId);
  const name = view?.companyName ?? (it.companyId !== null ? ix.companies.get(it.companyId)?.name : null) ?? 'Unknown company';
  const sub = it.kind === 'approve' || it.kind === 'suspicious' || it.kind === 'question' ? null
    : it.kind === 'dry_run' || it.kind === 'needs_human' ? 'application' : it.kind === 'followup' || it.kind === 'reply' || it.kind === 'interview' ? 'messages' : null;
  return (
    <li className="waiting-row" data-kind={it.kind} data-key={it.key}>
      <span className="waiting-kind"><span className="ac-icon" aria-hidden="true">{KIND_INFO[it.kind].icon}</span>{KIND_INFO[it.kind].title}</span>
      <span className="waiting-what">
        {view ? <AppLink tab="opp" id={view.opp.id} sub={sub}>{name}</AppLink> : it.companyId !== null ? <AppLink tab="company" id={it.companyId} sub={sub}>{name}</AppLink> : name}
        {view && <span className="meta"> · {view.title}</span>}
      </span>
      <span className="meta waiting-when">{whenText(it.at, now, tz)}</span>
    </li>
  );
}

function AlsoWaiting({ items }: { items: NextItem[] }) {
  return (
    <section className="card waiting" aria-labelledby="waiting-h" data-role="also-waiting">
      <h2 id="waiting-h" className="card-title">Also waiting <span className="count">{items.length}</span></h2>
      <p className="meta">Less urgent. Open one to act on it; it moves up here as the cards above are done.</p>
      <ul className="waiting-list">{items.map((it) => <AlsoWaitingRow key={it.key} it={it} />)}</ul>
    </section>
  );
}

function AgentMessages() {
  const { db, actions, busy, now, tz } = useApp();
  const alerts = useMemo(() => openAlerts(db), [db]);
  if (!alerts.length) return null;
  return (
    <section className="card side-card" aria-labelledby="alerts-h" data-role="agent-messages">
      <h2 id="alerts-h" className="card-title">From the agent <span className="count">{alerts.length}</span></h2>
      <ul className="alert-list">
        {alerts.map((n: Notification) => (
          <li key={n.id} className="alert-item" data-notification-id={n.id}>
            <p>{toText(isRecord(n.payload) ? n.payload.text ?? n.payload.message : n.payload) || 'A message from the agent.'}</p>
            <div className="row">
              <span className="meta">{whenText(n.created_at, now, tz)}</span>
              <span className="spacer" />
              <button type="button" className="btn btn-sm" data-action="dismiss-alert" disabled={busy.has(`ntf:${n.id}`)} onClick={() => actions.answerNotification(n, null)}>Got it</button>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** Approved emails waiting for the agent's next cycle; "Send now" invokes the sender (send-approved). */
function WaitingToSend() {
  const { db, adapter, actions, busy, now, eff } = useApp();
  const [open, setOpen] = useState(false);
  const [result, setResult] = useState<SendResult | null>(null);
  const waiting = useMemo(() => approvedWaiting(db), [db]);
  const plan = useMemo(() => planSend(db, now), [db, now]);
  const sw = agentSettings(db.settings[0]).switches;
  const ids = plan.send.filter((o) => isSendable(o)).map((o) => o.id);
  if (!waiting.length && !result) return null;
  const sending = busy.has('send');
  const send = async () => {
    const r = await actions.sendApproved(ids);
    if (r) setResult(r);
    setOpen(false);
  };
  return (
    <section className="card side-card" aria-labelledby="send-h" data-role="waiting-to-send">
      <h2 id="send-h" className="card-title">Approved, waiting to go out <span className="count">{waiting.length}</span></h2>
      <p className="meta">The agent sends approved emails on its next cycle (about every 30 minutes), within {eff.cap} a day and outside quiet hours ({eff.quiet.start}–{eff.quiet.end}).</p>
      {plan.quiet && <p><Badge tone="warn">Quiet hours now</Badge> Nothing goes out until {eff.quiet.end}.</p>}
      {!sw.send_enabled && <p><Badge tone="neutral" icon="○">Sending is off</Badge> Turn it on in <a href="#settings">Settings</a> to send.</p>}
      {sw.send_enabled && sw.send_to_self && <p className="meta">Test mode: they go to your own inbox, marked [TEST].</p>}
      {open ? (
        <div className="confirm" role="group" aria-label="Confirm sending">
          <p>Send {ids.length} email{ids.length === 1 ? '' : 's'} now instead of waiting?</p>
          <p className="meta">{adapter.kind === 'demo' ? 'Demo: nothing leaves this browser; rows get fake ids.' : 'The sender checks approval, the recipient, your limit, quiet hours and the switches again.'}</p>
          <div className="row">
            <button type="button" className="btn btn-primary btn-sm" data-action="send-confirm" disabled={sending} onClick={send}>{sending ? 'Sending…' : 'Send now'}</button>
            <button type="button" className="btn btn-sm" onClick={() => setOpen(false)}>Cancel</button>
          </div>
        </div>
      ) : (
        waiting.length > 0 && <button type="button" className="btn btn-sm" data-action="send-open" disabled={ids.length === 0 || sending || (!sw.send_enabled && adapter.kind === 'live')} onClick={() => { setOpen(true); setResult(null); }}>Send now</button>
      )}
      {result && (
        <p className={cx('send-result')} data-role="send-result" role="status">
          <Badge tone={!result.ok || result.failed.length ? 'bad' : result.sent > 0 ? 'good' : 'warn'}>{result.sent > 0 ? `Sent ${result.sent}` : 'Nothing sent'}</Badge> {result.message}
        </p>
      )}
    </section>
  );
}

function Latest() {
  const { db, ix, vx, now, tz } = useApp();
  const items = useMemo(() => feed(db, ix, vx, { limit: 6, includeRuns: false }), [db, ix, vx]);
  return (
    <section className="card side-card" aria-labelledby="latest-h">
      <h2 id="latest-h" className="card-title">Lately</h2>
      {items.length === 0 ? <Empty>Nothing yet.</Empty> : (
        <ol className="mini-feed">
          {items.map((x) => (
            <li key={x.key} className={cx('mini-item', `tone-${x.tone}`)}>
              <span className="mini-icon" aria-hidden="true">{x.icon}</span>
              <span className="mini-text">
                {x.oppId ? <AppLink tab="opp" id={x.oppId}>{x.title}</AppLink> : x.title}
                <span className="meta"> · {whenText(x.at, now, tz)}</span>
              </span>
            </li>
          ))}
        </ol>
      )}
      <a href="#activity" className="side-more">All activity</a>
    </section>
  );
}
