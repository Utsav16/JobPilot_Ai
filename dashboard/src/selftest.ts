// index.html?selftest=1 — runs on the synthetic v2 sample (in memory, nothing saved) and drives the real UI:
// every screen and every opportunity tab renders without broken text; links are safe (demo links never navigate);
// Next up shows at most five cards and every kind of owner action; approving, skipping and item-by-item approval
// write exactly the rows of CONTRACTS §11; owner tasks, stage moves, the kill switch and the live switches work;
// the guards refuse what the database triggers refuse. Writes PASS/FAIL lines into <pre id="selftest">.
import type { DemoAdapter } from './lib/demoAdapter';
import type { Application, EventRow, Notification, Opportunity, Outreach, ResumeVersion, SettingsRow, Task } from './lib/types';

interface Check { name: string; ok: boolean; detail: string }

const MAIN_VIEWS = ['next', 'board', 'activity', 'brain', 'settings', 'matches', 'documents', 'stats'];
const OPP_TABS = ['verify', 'research', 'people', 'resume', 'application', 'messages', 'timeline'];
const CARD_KINDS = ['interview', 'reply', 'needs_human', 'approve', 'dry_run', 'followup', 'suspicious', 'question'];
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

async function waitFor(fn: () => unknown, timeout = 4000): Promise<boolean> {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) {
    try { if (fn()) return true; } catch { /* keep waiting */ }
    await sleep(20);
  }
  try { return !!fn(); } catch { return false; }
}

/** Polls an async condition (waitFor would treat the returned Promise itself as truthy). */
async function poll(fn: () => Promise<boolean>, tries = 150): Promise<boolean> {
  for (let i = 0; i < tries; i++) {
    if (await fn()) return true;
    await sleep(20);
  }
  return false;
}

// '—,' only appears when a date failed to format next to a time (e.g. "—, 09:00").
const BAD = [/\[object /, /\bundefined\b/, /\bNaN\b/, /\bInfinity\b/, /Invalid Date/, /—,/, /\bnull\b/];

/** Returns a snippet around the first bad token in text or attributes, or null. */
function badText(root: HTMLElement): string | null {
  const text = root.textContent ?? '';
  const attrs: string[] = [];
  for (const el of root.querySelectorAll('*')) {
    for (const a of ['title', 'aria-label', 'placeholder', 'value', 'href', 'alt', 'd', 'x', 'y', 'width', 'height', 'cx', 'cy', 'x1', 'x2', 'y1', 'y2']) {
      const v = el.getAttribute(a);
      if (v) attrs.push(`${a}=${v}`);
    }
  }
  for (const [where, s] of [['text', text], ['attribute', attrs.join(' | ')]] as const) {
    for (const re of BAD) {
      const m = re.exec(s);
      if (m) return `${where}: …${s.slice(Math.max(0, m.index - 60), m.index + 40)}…`;
    }
  }
  return null;
}

/**
 * Links must be in-app (#…) or http(s) opening in a new tab with noopener noreferrer; with synthetic data there must
 * be no external link at all (every one is a non-navigating demo link with a marker and an explanation).
 */
function linkProblems(root: HTMLElement, synthetic: boolean): string | null {
  for (const a of root.querySelectorAll('a[href]')) {
    const href = a.getAttribute('href') ?? '';
    if (href.startsWith('#')) continue;
    if (synthetic) return `a navigating link in synthetic demo data: ${href.slice(0, 60)}`;
    if (!/^https?:\/\//i.test(href)) return `unsafe href ${href.slice(0, 60)}`;
    const rel = (a.getAttribute('rel') ?? '').split(/\s+/);
    if (!rel.includes('noopener') || !rel.includes('noreferrer') || a.getAttribute('target') !== '_blank') return `link without noopener noreferrer: ${href.slice(0, 60)}`;
  }
  for (const d of root.querySelectorAll('.demo-link')) {
    if (!d.querySelector('.demo-link-mark')?.textContent?.includes('demo link')) return 'demo link without its marker';
    if (!(d.getAttribute('title') ?? '').startsWith('Demo link') || !d.querySelector('[role="tooltip"]')?.textContent) return 'demo link without an explanation';
  }
  const el = root.querySelector('img, iframe, script, object, embed');
  if (el) return `unexpected <${el.tagName.toLowerCase()}> element`;
  return null;
}

function setInput(el: HTMLInputElement | HTMLTextAreaElement, value: string) {
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, 'value')!.set!.call(el, value);
  el.dispatchEvent(new Event('input', { bubbles: true }));
}

function click(el: Element | null | undefined): boolean {
  if (!el) return false;
  (el as HTMLElement).click();
  return true;
}

export async function runSelftest(adapter: DemoAdapter): Promise<void> {
  const checks: Check[] = [];
  const add = (name: string, ok: boolean, detail = '') => checks.push({ name, ok, detail });
  const root = document.getElementById('root')!;
  const main = () => root.querySelector('main') as HTMLElement | null;
  const pre = document.createElement('pre');
  pre.id = 'selftest';
  pre.textContent = 'SELFTEST RUNNING';
  document.body.appendChild(pre);
  const synthetic = adapter.demo.source().synthetic;

  const go = async (hash: string, view: string) => {
    location.hash = hash;
    const ok = await waitFor(() => main()?.dataset.view === view && (main()?.textContent?.length ?? 0) > 40);
    await sleep(30);
    return ok;
  };
  const scan = (name: string) => {
    const bad = badText(root) ?? linkProblems(root, synthetic);
    add(name, !bad, bad ?? '');
  };
  const one = async <T>(table: Parameters<DemoAdapter['list']>[0], id: number) => (await adapter.list(table, { where: { id } }))[0] as unknown as T;
  const opp = (id: number) => one<Opportunity>('opportunities', id);
  const out = (id: number) => one<Outreach>('outreach', id);
  const app = (id: number) => one<Application>('applications', id);
  const rv = (id: number) => one<ResumeVersion>('resume_versions', id);
  const tasks = async () => (await adapter.list('tasks')) as Task[];
  const events = async (type: string) => (await adapter.list('events', { where: { type } })) as EventRow[];
  const settings = async () => (await adapter.list('settings'))[0] as SettingsRow;
  const card = (kind: string, oppId?: number) => root.querySelector(`article.action-card[data-kind="${kind}"]${oppId !== undefined ? `[data-opp-id="${oppId}"]` : ''}`) as HTMLElement | null;
  const resetDemo = async () => {
    click(root.querySelector('[data-action="reset-demo"]'));
    await waitFor(() => root.querySelector('[data-action="reset-confirm"]'));
    click(root.querySelector('[data-action="reset-confirm"]'));
    await sleep(60);
  };

  try {
    add('the bundled sample is synthetic, so links must not navigate', synthetic);

    // ---------------------------------------------------------------- every screen renders cleanly
    for (const v of MAIN_VIEWS) {
      const ok = await go('#' + v, v);
      if (!ok) { add(`view ${v} renders`, false, 'view did not render'); continue; }
      scan(`view ${v}: no broken text, links are safe`);
    }

    // ---------------------------------------------------------------- Next up
    await go('#next', 'next');
    const cards = [...root.querySelectorAll('[data-role="cards"] > article.action-card')] as HTMLElement[];
    const rows = [...root.querySelectorAll('[data-role="also-waiting"] .waiting-row')] as HTMLElement[];
    const kinds = new Set([...cards, ...rows].map((e) => e.dataset.kind));
    add('next up: at most 5 action cards, the rest listed below', cards.length === 5 && rows.length >= 1, `${cards.length} cards, ${rows.length} more`);
    add('next up: every kind of owner action is present', CARD_KINDS.every((k) => kinds.has(k)), [...kinds].join(', '));
    add('next up: cards are ranked (interview, reply, help first)', cards[0]?.dataset.kind === 'interview' && cards[1]?.dataset.kind === 'reply' && cards[2]?.dataset.kind === 'needs_human',
      cards.map((c) => c.dataset.kind).join(' > '));
    add('next up: one primary action per card', cards.every((c) => c.querySelectorAll('.ac-actions .btn-primary').length <= 1 && c.querySelectorAll('.btn-primary').length >= 1),
      cards.map((c) => c.querySelectorAll('.ac-actions .btn-primary').length).join(','));
    const strip = root.querySelector('[data-role="agent-strip"]');
    add('status strip: heartbeat, mode, switches, today vs caps, stop button',
      !!strip && /Running/.test(strip.textContent ?? '') && /Last check-in 4 min ago/.test(strip.textContent ?? '') && /Asks once per company/.test(strip.textContent ?? '')
      && /Test: to you only/.test(strip.textContent ?? '') && /Dry run/.test(strip.textContent ?? '') && strip.querySelectorAll('.meter-row').length === 3 && !!strip.querySelector('[data-action="stop-agent"]'));
    const preview = card('approve', 9)?.querySelector('[data-role="package-preview"]');
    add('approve card: preview of resume, application, email with status, LinkedIn to paste',
      !!preview && ['resume', 'application', 'email', 'linkedin'].every((k) => preview.querySelector(`[data-item="${k}"]`))
      && /Verified/.test(preview.querySelector('[data-item="email"]')?.textContent ?? '') && !!preview.querySelector('[data-item="linkedin"] [data-action="copy"]')
      && /does not submit it/.test(preview.textContent ?? '') && /\[TEST\]/.test(preview.textContent ?? ''));
    add('demo links: shown with a marker, never as navigating links', root.querySelectorAll('.demo-link').length >= 2 && !root.querySelector('a[href^="http"]'),
      `${root.querySelectorAll('.demo-link').length} demo links`);

    // ---------------------------------------------------------------- Board
    await go('#board', 'board');
    const cols = [...root.querySelectorAll('[data-role="board"] .board-col')] as HTMLElement[];
    const oppCards = root.querySelectorAll('[data-role="board"] .opp-card');
    add('board: 7 stage groups, trust badge and score on every card',
      cols.length === 7 && oppCards.length === 17 && [...oppCards].every((c) => c.querySelector('.trust-badge') && c.querySelector('.score-chip')), `${cols.length} groups, ${oppCards.length} cards`);
    add('board: closed and rejected are folded away', root.querySelectorAll('[data-role="closed"] .opp-card').length === 3 && !(root.querySelector('[data-role="closed"]') as HTMLDetailsElement)?.open);
    const needsMe = root.querySelector('[data-field="board-needs-me"]') as HTMLInputElement | null;
    click(needsMe);
    await sleep(60);
    const filtered = root.querySelectorAll('[data-role="board"] .opp-card').length;
    add('board: "Needs me" shows only what waits for you', filtered > 0 && filtered < 17 && [...root.querySelectorAll('[data-role="board"] .opp-card')].every((c) => c.classList.contains('opp-card-needs')), `${filtered} cards`);
    click(needsMe);
    await sleep(30);

    // ---------------------------------------------------------------- every opportunity, every tab
    const opps = (await adapter.list('opportunities')) as Opportunity[];
    let oppBad = '';
    for (const o of opps) {
      for (const t of OPP_TABS) {
        location.hash = `#opp/${o.id}/${t}`;
        const ok = await waitFor(() => main()?.dataset.view === 'opp' && root.querySelector(`[data-tab-panel="${t}"]`) && root.querySelector(`.opp-page[data-opp-id="${o.id}"]`));
        const bad = !ok ? 'did not render' : badText(root) ?? linkProblems(root, synthetic);
        if (bad) { oppBad = `opportunity ${o.id} ${t}: ${bad}`; break; }
      }
      if (oppBad) break;
    }
    add(`opportunity: all ${opps.length} opportunities × ${OPP_TABS.length} tabs render cleanly`, !oppBad, oppBad);
    await go('#company/12', 'company');
    scan('a company without an opportunity still has a page');

    await go('#opp/12/verify', 'opp');
    add('verify tab: every signal with its result, effect and evidence', root.querySelectorAll('[data-role="signals"] tbody tr').length === 12
      && root.querySelectorAll('[data-role="signals"] .weight-down').length >= 5 && root.querySelectorAll('[data-role="signals"] .demo-link').length >= 3);
    await go('#opp/14/people', 'opp');
    add('people tab: founder flag and email status badges', !!root.querySelector('.person .badge') && /Founder/.test(root.textContent ?? '') && /Not checked/.test(root.textContent ?? ''));
    await go('#opp/17/people', 'opp');
    add('people tab: a risky (guessed) address is marked and never emailed', !!root.querySelector('.person[data-email-status="risky"]') && /Not emailed: email is risky/.test(root.textContent ?? ''));
    await go('#opp/6/messages', 'opp');
    const probe = (root.textContent ?? '').includes('<img src=x onerror=');
    add('untrusted email HTML is shown as text, never parsed', probe && !root.querySelector('img'), probe ? '' : 'probe text not found');
    await go('#opp/9', 'opp');
    const tablist = root.querySelector('[role="tablist"]');
    const first = tablist?.querySelector('[role="tab"][aria-selected="true"]') as HTMLElement | null;
    first?.focus();
    first?.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
    const moved = await waitFor(() => root.querySelector('[data-tab-panel="research"]'));
    add('tabs: arrow keys move between tabs', moved && document.activeElement?.getAttribute('data-tab') === 'research');

    // ---------------------------------------------------------------- approve a package (one owner act, CONTRACTS §11)
    await go('#next', 'next');
    click(card('approve', 9)?.querySelector('[data-action="approve-package"]'));
    const approved = await poll(async () => !!(await opp(9))?.approved_at);
    const o9 = await opp(9);
    add('approve package: resume, application and every message approved, approved_at set',
      approved && (await rv(5)).status === 'approved' && (await app(5)).status === 'approved' && (await out(24)).status === 'approved' && (await out(32)).status === 'approved' && o9.stage === 'awaiting_approval',
      `approved_at ${o9?.approved_at}, stage ${o9?.stage}`);
    add('approve package: logs package_approved by owner:dashboard and answers the approval requests',
      (await events('package_approved')).some((e) => (e.payload as { opportunity_id?: number; by?: string }).opportunity_id === 9 && (e.payload as { by?: string }).by === 'owner:dashboard')
      && (await one<Notification>('notifications', 1)).status === 'answered' && (await one<Notification>('notifications', 1)).response === 'approve');
    const tg = await one<Notification>('notifications', 2);
    add('approve package: the Telegram request (the runtime\'s row) is left alone', tg.channel === 'telegram' && tg.status === 'sent' && tg.response === null);
    add('approve package: the card leaves Next up', await waitFor(() => !card('approve', 9)));

    // failed checks need a second, explicit confirmation
    click(card('approve', 10)?.querySelector('[data-action="approve-package"]'));
    const dialog = await waitFor(() => (root.querySelector('dialog[data-dialog="approve-anyway"]') as HTMLDialogElement | null)?.open);
    add('approve with failed checks asks first (modal dialog listing the failed checks)', dialog && /led a team of 10 engineers/.test(root.querySelector('dialog[data-dialog="approve-anyway"]')?.textContent ?? ''));
    click(root.querySelector('[data-action="approve-anyway-cancel"]'));
    await sleep(60);
    add('cancelling the dialog changes nothing', !(await opp(10)).approved_at && (await out(22)).status === 'draft');

    // skip
    click(card('approve', 10)?.querySelector('[data-action="skip-package"]'));
    await waitFor(() => card('approve', 10)?.querySelector('[data-action="skip-package-confirm"]'));
    click(card('approve', 10)?.querySelector('[data-action="skip-package-confirm"]'));
    await poll(async () => (await opp(10)).stage === 'closed');
    add('skip package: messages skipped, application withdrawn, stage closed "skipped by owner", logged',
      (await out(22)).status === 'skipped' && (await out(23)).status === 'skipped' && (await app(6)).status === 'withdrawn'
      && (await opp(10)).closed_reason === 'skipped by owner' && (await events('package_skipped')).some((e) => (e.payload as { opportunity_id?: number }).opportunity_id === 10));

    // send now (the fake sender, after the approval above)
    await waitFor(() => root.querySelector('[data-action="send-open"]'));
    click(root.querySelector('[data-action="send-open"]'));
    await waitFor(() => root.querySelector('[data-action="send-confirm"]'));
    click(root.querySelector('[data-action="send-confirm"]'));
    await poll(async () => (await out(24)).status === 'sent');
    add('send now: the approved email is sent by the fake sender (fake Gmail id)', (await out(24)).status === 'sent' && /^demo-msg-/.test((await out(24)).gmail_message_id ?? ''));

    // ---------------------------------------------------------------- the other card actions
    click(card('needs_human')?.querySelector('[data-action="retry-application"]'));
    await poll(async () => (await app(7)).status === 'approved');
    add('needs help: "I fixed it" approves the application again and queues apply (by owner)',
      (await app(7)).status === 'approved' && (await tasks()).some((t) => t.type === 'apply' && t.status === 'queued' && (t.payload as { by?: string; retry?: boolean }).by === 'owner' && (t.payload as { retry?: boolean }).retry === true));
    add('needs help: the card goes and does not come back while the agent retries', await waitFor(() => !root.querySelector('article.action-card[data-opp-id="11"]')));

    const replyCard = card('reply');
    click(replyCard?.querySelector('[data-action="approve"]'));
    await poll(async () => (await out(12)).status === 'approved');
    add('reply: the drafted answer is approved from its card, and the card goes', (await out(12)).status === 'approved' && await waitFor(() => !card('reply')));

    const ic = card('interview');
    click(ic?.querySelector('[data-action="log-interview"]'));
    await waitFor(() => ic?.querySelector('[data-field="interview-at"]'));
    setInput(ic!.querySelector('[data-field="interview-at"]') as HTMLInputElement, '2026-12-18T15:00');
    await sleep(30);
    click(ic?.querySelector('[data-action="save-interview"]'));
    await poll(async () => (await events('interview')).some((e) => (e.payload as { at?: string }).at === new Date('2026-12-18T15:00').toISOString()));
    add('interview: the time is logged (interview event with its time) and the card goes', await waitFor(() => !card('interview')));

    // the rest are below the fold: act on them from their opportunity pages (same cards)
    await go('#opp/12', 'opp');
    click(card('suspicious', 12)?.querySelector('[data-action="override-verification"]'));
    await poll(async () => (await tasks()).some((t) => t.type === 'qualify' && t.opportunity_id === 12));
    add('suspicious: "It\'s real" queues qualify with override=verification (by owner), and the card goes',
      (await tasks()).some((t) => t.type === 'qualify' && t.opportunity_id === 12 && (t.payload as { override?: string; by?: string }).override === 'verification' && (t.payload as { by?: string }).by === 'owner')
      && await waitFor(() => !card('suspicious', 12)));
    await go('#opp/13', 'opp');
    click(card('question', 13)?.querySelector('[data-action="answer-yes"]'));
    await poll(async () => (await one<Notification>('notifications', 4)).status === 'answered'
      && (await tasks()).some((t) => t.type === 'qualify' && t.opportunity_id === 13));
    add('question: "Yes" answers the notification and queues qualify (answer yes), and the card goes',
      (await one<Notification>('notifications', 4)).response === 'approve' && (await tasks()).some((t) => t.type === 'qualify' && t.opportunity_id === 13 && (t.payload as { answer?: string }).answer === 'yes')
      && (await events('owner_answered')).length >= 2 && await waitFor(() => !card('question', 13)));
    await go('#opp/8', 'opp');
    click(card('followup', 8)?.querySelector('[data-action="approve"]'));
    await poll(async () => (await out(20)).status === 'approved');
    add('follow-up: approved from its card (follow-ups always ask the owner)', (await out(20)).status === 'approved');

    // stage move and an owner task from the opportunity menu
    await go('#opp/1', 'opp');
    click(root.querySelector('[data-action="stage-offer"]'));
    await waitFor(() => (root.querySelector('dialog[data-dialog="stage"]') as HTMLDialogElement | null)?.open);
    click(root.querySelector('[data-action="stage-confirm"]'));
    await poll(async () => (await opp(1)).stage === 'offer');
    add('stage: the owner moves an opportunity to Offer (stage_changed by owner:dashboard)',
      (await opp(1)).stage === 'offer' && (await events('stage_changed')).some((e) => (e.payload as { opportunity_id?: number; by?: string; to?: string }).opportunity_id === 1 && (e.payload as { to?: string }).to === 'offer' && (e.payload as { by?: string }).by === 'owner:dashboard'));
    click(root.querySelector('[data-action="task-verify"]'));
    await poll(async () => (await tasks()).some((t) => t.type === 'verify' && t.opportunity_id === 1));
    add('owner task: "Check the job again" queues verify with payload.by=owner', (await tasks()).some((t) => t.type === 'verify' && t.opportunity_id === 1 && (t.payload as { by?: string }).by === 'owner'));

    // edit application answers while prepared
    await go('#opp/17/application', 'opp');
    click(root.querySelector('[data-action="edit-answers"]'));
    await waitFor(() => root.querySelector('[data-field-name="salary"] input'));
    setInput(root.querySelector('[data-field-name="salary"] input') as HTMLInputElement, '31');
    await sleep(30);
    click(root.querySelector('[data-action="save-answers"]'));
    await poll(async () => ((await app(8)).fields as { name: string; answer: string }[]).some((f) => f.name === 'salary' && f.answer === '31'));
    const salary = ((await app(8)).fields as { name: string; answer: string; source: string }[]).find((f) => f.name === 'salary');
    add('application: answers are edited while prepared and marked as the owner\'s', salary?.answer === '31' && salary.source === 'owner' && (await app(8)).status === 'prepared');

    // ---------------------------------------------------------------- approve_each: item by item
    await resetDemo();
    await go('#settings', 'settings');
    click(root.querySelector('[data-autonomy="approve_each"] input'));
    await poll(async () => (await settings()).autonomy === 'approve_each');
    add('settings: autonomy set to approve each item', (await settings()).autonomy === 'approve_each');
    await go('#opp/9', 'opp');
    const decide = async (kind: string, id: number, action: 'approve-item' | 'skip-item') => {
      await waitFor(() => root.querySelector(`[data-item-kind="${kind}"][data-item-id="${id}"] [data-action="${action}"]`));
      click(root.querySelector(`[data-item-kind="${kind}"][data-item-id="${id}"] [data-action="${action}"]`));
      await sleep(80);
    };
    await decide('resume', 5, 'approve-item');
    await decide('application', 5, 'approve-item');
    await decide('outreach', 24, 'approve-item');
    add('approve each: nothing is final until every item is decided', !(await opp(9)).approved_at && (await rv(5)).status === 'approved');
    await decide('outreach', 32, 'skip-item');
    await poll(async () => !!(await opp(9)).approved_at);
    add('approve each: the last decision finishes the package (approved_at, package_approved mode approve_each)',
      !!(await opp(9)).approved_at && (await out(32)).status === 'skipped' && (await events('package_approved')).some((e) => (e.payload as { mode?: string; opportunity_id?: number }).mode === 'approve_each' && (e.payload as { opportunity_id?: number }).opportunity_id === 9));

    // ---------------------------------------------------------------- kill switch and live switches
    await go('#settings', 'settings');
    click(root.querySelector('.settings [data-action="stop-agent"]'));
    await poll(async () => (await settings()).agent_enabled === false);
    add('stop agent: one click sets agent_enabled=false and logs agent_stopped', (await settings()).agent_enabled === false && (await events('agent_stopped')).some((e) => (e.payload as { by?: string }).by === 'owner:dashboard'));
    add('stop agent: the header shows it', await waitFor(() => root.querySelector('[data-agent-state="stopped"]')));
    click(root.querySelector('.settings [data-action="start-agent"]'));
    await waitFor(() => root.querySelector('[data-action="start-confirm"]'));
    click(root.querySelector('[data-action="start-confirm"]'));
    await poll(async () => (await settings()).agent_enabled === true);
    add('start agent: asks first, then sets agent_enabled=true', (await settings()).agent_enabled === true);
    click(root.querySelector('[data-action="switch-submit_enabled"]'));
    const warn = await waitFor(() => (root.querySelector('dialog[data-dialog="switch"]') as HTMLDialogElement | null)?.open);
    add('live switch: turning on real submissions shows a plain warning first', warn && /final/.test(root.querySelector('dialog[data-dialog="switch"]')?.textContent ?? '') && (await settings()).caps?.submit_enabled === false);
    click(root.querySelector('[data-action="switch-confirm"]'));
    await poll(async () => (await settings()).caps?.submit_enabled === true);
    add('live switch: confirmed, settings.caps.submit_enabled=true (other caps kept)', (await settings()).caps?.submit_enabled === true && (await settings()).caps?.applications_per_day === 8);
    const sw = () => root.querySelector('[data-action="switch-submit_enabled"]') as HTMLButtonElement | null;
    await waitFor(() => sw() && !sw()!.disabled && !(root.querySelector('dialog[data-dialog="switch"]') as HTMLDialogElement | null)?.open);
    click(sw());
    await poll(async () => (await settings()).caps?.submit_enabled === false);
    add('live switch: turning back to the safe side happens at once', (await settings()).caps?.submit_enabled === false);
    scan('settings after changes renders cleanly');

    // ---------------------------------------------------------------- brain and activity
    await go('#brain', 'brain');
    const dots = root.querySelectorAll('[data-chart="evals"] svg circle').length;
    add('brain: lessons by status, playbooks, and the eval chart (one dot per tested version)', dots === 14 && root.querySelectorAll('.lesson').length === 8 && root.querySelectorAll('.playbook').length === 7, `${dots} dots`);
    click(root.querySelector('[data-chart="evals"] [data-action="toggle-table"]'));
    add('brain: the eval chart has a table view', await waitFor(() => root.querySelectorAll('[data-chart="evals"] table tbody tr').length === 14));
    scan('brain table view renders cleanly');
    await go('#activity', 'activity');
    add('activity: right now, up next and the feed', !!root.querySelector('[data-role="agent-now"]') && root.querySelectorAll('[data-role="queue"] li').length >= 3 && root.querySelectorAll('[data-role="feed"] .tl-item').length >= 20);
    click(root.querySelector('.activity .filters [data-group="problem"]'));
    await sleep(60);
    const probs = [...root.querySelectorAll('[data-role="feed"] .tl-item')] as HTMLElement[];
    add('activity: the Problems filter shows only problems', probs.length > 0 && probs.every((x) => x.dataset.group === 'problem'), `${probs.length} items`);

    // ---------------------------------------------------------------- refusals (the database triggers refuse the same)
    const refuse = async (fn: () => Promise<unknown>) => { try { await fn(); return false; } catch { return true; } };
    add('guard: the dashboard cannot set application submitted / needs_human', await refuse(() => adapter.update('applications', { id: 5 }, { status: 'submitted' })) && await refuse(() => adapter.update('applications', { id: 5 }, { status: 'needs_human' })));
    add('guard: the dashboard cannot move a stage the agent owns', await refuse(() => adapter.update('opportunities', { id: 15 }, { stage: 'applied' })) && (await opp(15)).stage === 'researched');
    add('guard: the dashboard cannot set outreach sent or failed', await refuse(() => adapter.update('outreach', { id: 33 }, { status: 'sent' })) && (await out(33)).status === 'draft');
    add('guard: owner tasks need payload.by=owner', await refuse(() => adapter.insert('tasks', [{ type: 'apply', opportunity_id: 11, payload: {} }])));
    const res = await adapter.invoke('send-approved', { outreach_ids: [33] });
    add('send refuses a draft', res.sent === 0 && (await out(33)).status === 'draft');
  } catch (e) {
    add('self-test finished without an exception', false, e instanceof Error ? `${e.message}\n${e.stack ?? ''}` : String(e));
  }

  const passed = checks.filter((c) => c.ok).length;
  const allOk = passed === checks.length && checks.length > 0;
  const lines = [
    `SELFTEST ${allOk ? 'PASS' : 'FAIL'} (${passed}/${checks.length})`,
    ...checks.map((c) => `${c.ok ? 'PASS' : 'FAIL'}  ${c.name}${c.detail && !c.ok ? `  -- ${c.detail}` : c.detail ? `  (${c.detail})` : ''}`),
  ];
  pre.textContent = lines.join('\n');
  pre.className = allOk ? 'selftest-pass' : 'selftest-fail';
  document.title = `SELFTEST ${allOk ? 'PASS' : 'FAIL'}`;
  console.log(lines.join('\n'));
}
