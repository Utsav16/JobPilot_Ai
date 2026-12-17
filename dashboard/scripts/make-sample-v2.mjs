// Builds fixtures/demo.v2.sample.json: the v1 synthetic sample (fixtures/demo.sample.json, from make-sample.mjs) plus
// the v2 agent world: opportunities in every stage, verifications (real / suspicious / scam / unclear), people with
// email statuses, resume versions, applications, tasks, agent runs, the brain (lessons, playbooks, eval runs) and
// notifications. Every person, company, address and link is made up; domains use the reserved .example TLD.
// The owner is the fictional "Asha Rao" from profile.example/. Same shape as demo.json:
// {"generated_at", "owner_id", "tables": {table: [rows…]}}.
// Run: node scripts/make-sample-v2.mjs   (no dependencies, no network; deterministic)
import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const v1Path = fileURLToPath(new URL('../fixtures/demo.sample.json', import.meta.url));
const ds = JSON.parse(readFileSync(v1Path, 'utf8'));
const OWNER = ds.owner_id;
const GENERATED_AT = ds.generated_at; // 2026-12-16 11:00 IST
const T = ds.tables;

function ist(dayOffset, hm = '10:00') {
  const [h, m] = hm.split(':').map(Number);
  const base = Date.UTC(2026, 11, 16, h, m) - 330 * 60 * 1000; // IST = UTC+05:30
  return new Date(base + dayOffset * 86400000).toISOString();
}
const plus = (iso, minutes) => new Date(Date.parse(iso) + minutes * 60000).toISOString();
const words = (s) => (s.trim().match(/\S+/g) || []).length;
const byId = (rows) => Object.fromEntries(rows.map((r) => [r.id, r]));
const ok = (rubric, notes = []) => ({ facts: { ok: true, unsupported: [] }, them: { ok: true, unsourced: [] }, rubric: { score: rubric, notes }, ok: true });

const C = { freightly: 1, ledgerloop: 2, queryline: 3, cartwheel: 4, routekit: 5, tarmac: 6, paysa: 7, brightdock: 8, evalcraft: 9, kirana: 10, stackpilot: 11, northwind: 12, lumenbridge: 13, orbitline: 14 };

// ------------------------------------------------------------------ settings: stage 3 of live testing (dry run)
Object.assign(T.settings[0], {
  autonomy: 'approve_package', agent_enabled: true,
  caps: { send_enabled: true, send_to_self: true, submit_enabled: false, applications_per_day: 8, max_llm_cost_usd_per_day: 1.0 },
  updated_at: ist(-3, '20:00'),
});

// ------------------------------------------------------------------ companies + jobs + matches for the scam / suspicious cases
T.companies.push(
  { id: C.lumenbridge, owner_id: OWNER, name: 'Lumenbridge Talent', domain: 'lumenbridge-talent.example', website: 'https://lumenbridge-talent.example', stage: 'unknown', funding: {}, size_hint: null, hq: 'Not stated', remote_policy: 'Remote (anywhere)', domain_tags: [], notes: 'A recruiting agency; the posting arrived in a job-alert email.', created_at: ist(0, '06:20'), updated_at: ist(0, '06:40') },
  { id: C.orbitline, owner_id: OWNER, name: 'Orbitline Systems', domain: 'orbitline.example', website: 'https://orbitline.example', stage: 'unknown', funding: {}, size_hint: '1-10', hq: 'Not stated', remote_policy: 'Remote', domain_tags: ['devtools'], notes: null, created_at: ist(-2, '15:30'), updated_at: ist(-2, '16:00') },
);
const companyById = byId(T.companies);
const job = (id, cid, title, family, status, posted, seen, url, desc, comp, kind = 'email_alert') => ({
  id, owner_id: OWNER, source_kind: kind, source_token: '', external_id: `alert-${1000 + id}`, company_id: cid, company_name: companyById[cid].name, title, url,
  location_text: 'Remote', remote_flag: true, posted_at: posted, first_seen_at: seen, last_seen_at: ist(0, '06:30'), description: desc, yoe_min: null, family, comp,
  eligibility: 'global', eligibility_reason: 'Remote, no country restriction stated.', status, content_hash: `h${id.toString(16).padStart(6, '0')}`,
});
T.jobs.push(
  job(41, C.lumenbridge, 'Remote AI Engineer (start today, $9,000/week)', 'aie', 'shortlisted', ist(-1, '22:00'), ist(0, '06:20'), 'https://lumenbridge-talent.example/jobs/remote-ai-engineer',
    'Earn $9,000 per week from home. No experience needed. A one-time training fee of $300 secures your place. Contact our HR manager on Telegram only.', { min: 9000, max: 9000, currency: 'USD', unit: 'week', source: 'posting' }),
  job(42, C.orbitline, 'Forward Deployed Engineer', 'fde', 'shortlisted', ist(-61, '09:00'), ist(-2, '15:30'), 'https://orbitline.example/careers/forward-deployed-engineer',
    'Orbitline builds developer tools. You will deploy our platform with customers. Apply through our recruiting partner; interviews are on Telegram.', null),
);
T.matches.push(
  { job_id: 41, owner_id: OWNER, score: 61, components: { eligibility: 1, yoe: 1, skills: 0.5, family: 0.8, domain: 0.2, stage: 0.6, freshness: 1, warm_path: 0, artifact_feasible: 0.3 }, reasons: ['Remote, worldwide', 'Pay is far above the market (the job check looks at this)'], model_score: null, decided: null, decided_at: null, created_at: ist(0, '06:20') },
  { job_id: 42, owner_id: OWNER, score: 72, components: { eligibility: 1, yoe: 1, skills: 0.8, family: 1, domain: 0.3, stage: 0.6, freshness: 0.2, warm_path: 0, artifact_feasible: 0.7 }, reasons: ['Customer-facing build role', 'Remote'], model_score: null, decided: null, decided_at: null, created_at: ist(-2, '15:30') },
);
const jobById = byId(T.jobs);

// ------------------------------------------------------------------ people (contacts v2)
const team = (d) => `https://${d}/about`;
const li = (name, company) => ({ url: `https://linkedin.example/in/${name.toLowerCase().replace(/[^a-z]+/g, '-')}`, title: `${name} · ${company}`, source: 'search result (open it yourself)' });
const CV2 = {
  1: ['verified', 'team_page', 0.98, 'Listed with this email on the team page'],
  2: ['verified', 'team_page', 0.97, 'Listed with this email on the team page'],
  3: ['verified', 'team_page', 0.95, 'Listed with this email on the team page'],
  4: ['verified', 'hunter', 0.93, 'Email verifier: valid (score 93)'],
  5: ['verified', 'connections_csv', 0.9, 'From your own LinkedIn connections export'],
  6: ['verified', 'team_page', 0.99, 'Listed with this email on the team page'],
  7: ['verified', 'hunter', 0.88, 'Email verifier: valid (score 88)'],
  8: ['verified', 'team_page', 0.96, 'Listed with this email on the team page'],
  9: ['verified', 'reply', 1.0, 'She emailed you from this address'],
  10: ['verified', 'team_page', 0.97, 'Listed with this email on the team page'],
  11: ['verified', 'team_page', 0.95, 'Listed with this email on the team page'],
  12: ['verified', 'team_page', 0.97, 'Listed with this email on the team page'],
  13: ['verified', 'hunter', 0.86, 'Email verifier: valid (score 86)'],
  14: ['unknown', 'connections_csv', null, 'From your own LinkedIn connections export (no email in the export)'],
  15: ['verified', 'team_page', 0.98, 'Listed with this email on the team page'],
  16: ['verified', 'team_page', 0.98, 'Listed with this email on the team page'],
  17: ['verified', 'connections_csv', 0.9, 'From your own LinkedIn connections export'],
  18: ['verified', 'team_page', 0.94, 'Listed with this email on the team page'],
};
for (const c of T.contacts) {
  const [status, source, conf, note] = CV2[c.id];
  const co = companyById[c.company_id];
  c.title = c.role;
  c.is_founder = /founder/i.test(c.role ?? '');
  c.email_status = status;
  c.email_confidence = conf;
  c.email_source = source;
  c.profile_urls = [li(c.name, co.name)];
  c.evidence = [{ url: source === 'team_page' ? team(co.domain) : null, note }, { url: team(co.domain), note: `${c.role} at ${co.name}, per the company's about page` }];
}
const newContact = (id, cid, name, title, email, status, source, conf, evidence, extra = {}) => ({
  id, owner_id: OWNER, company_id: cid, name, role: title, email, linkedin_url: null, source, warm_path: null, notes: null, created_at: ist(-1, '09:00'),
  title, is_founder: /founder/i.test(title), email_status: status, email_confidence: conf, email_source: source,
  profile_urls: [li(name, companyById[cid].name)], evidence, ...extra,
});
T.contacts.push(
  newContact(19, C.evalcraft, 'Maya Lindqvist', 'Co-founder & CEO', 'maya@evalcraft.example', 'verified', 'team_page', 0.97,
    [{ url: 'https://evalcraft.example/about', note: 'Listed with this email on the about page' }, { url: 'https://evalcraft.example/blog/why-evals', note: 'Wrote the launch post on agent evals' }],
    { profile_urls: [li('Maya Lindqvist', 'Evalcraft'), { url: 'https://talks.example/maya-lindqvist-agent-evals', title: 'Talk: regression tests for agents (2026)', source: 'search result' }] }),
  newContact(20, C.evalcraft, 'Oskar Berg', 'CTO', 'oskar@evalcraft.example', 'risky', 'pattern+mx', 0.55,
    [{ url: 'https://evalcraft.example/about', note: 'Named as CTO on the about page (no email listed)' }, { url: null, note: 'Email guessed from the first@domain pattern; the domain accepts mail (MX)' }]),
  newContact(21, C.kirana, 'Ishaan Mehta', 'Founder', null, 'unknown', 'search', null,
    [{ url: 'https://news.ycombinator.example/item?id=4242', note: 'Posted the job in a "Who is hiring" thread as the founder' }]),
  newContact(22, C.paysa, 'Ankit Verma', 'Head of Product', 'ankit@paysa.example', 'risky', 'pattern+mx', 0.5,
    [{ url: 'https://paysa.example/about', note: 'Named on the about page (no email listed)' }, { url: null, note: 'Email guessed from the first@domain pattern' }]),
  newContact(23, C.tarmac, 'Rhea Kapoor', 'Talent Partner', 'rhea@tarmac-ai.example', 'invalid', 'search', 0.1,
    [{ url: 'https://tarmac.example/careers', note: 'Named on the careers page' }, { url: null, note: 'tarmac-ai.example has no mail server (no MX), so the address cannot work' }]),
  newContact(24, C.orbitline, 'Orbitline Hiring Team', 'Recruiter', 'orbitline.careers@freemail.example', 'unknown', 'reply', null,
    [{ url: null, note: 'Wrote to you from a free-mail address, not the company domain' }]),
);

// ------------------------------------------------------------------ outreach changes and additions
const out = byId(T.outreach);
Object.assign(out[24], { status: 'draft', updated_at: out[24].created_at }); // Brightdock email: now waits in the package
Object.assign(out[25], { status: 'cancelled', updated_at: ist(-1, '20:40') }); // replaced by the LinkedIn message (#32)
const addOutreach = (o) => { const row = { owner_id: OWNER, artifact_id: null, resume_version: null, template_id: null, hook: null, scheduled_for: null, sent_at: null, gmail_message_id: null, gmail_thread_id: null, error: null, ...o }; row.checks = { ...row.checks, length_words: words(row.body) }; T.outreach.push(row); return row; };
const o31 = addOutreach({
  id: 31, company_id: C.cartwheel, job_id: 13, contact_id: 9, channel: 'email', kind: 'initial', to_email: 'priya@cartwheel.example', template_id: 'warm_intro', hook: 'referral',
  subject: 'Wei Ling suggested I write: FDE role in APAC', status: 'sent', sent_at: ist(0, '08:15'), gmail_message_id: 'gm-31-thr-cw-2', gmail_thread_id: 'thr-cw-2',
  body: 'Hi Priya,\n\nWei Ling suggested I reach out about the Forward Deployed Engineer role. I turn operations data into tools people use every day; at ShipCo I shipped a nightly ETL and dashboard that replaced a manual report for 25 warehouse supervisors.\n\nWould a short call this week be useful?\n\nAsha',
  checks: ok(4.5), resume_version: 'fde-cartwheel-2026-12-08', created_at: ist(-1, '21:00'), updated_at: ist(0, '08:15'),
});
addOutreach({
  id: 32, company_id: C.brightdock, job_id: 26, contact_id: 17, channel: 'linkedin_manual', kind: 'initial', to_email: null, template_id: 'warm_intro', hook: 'warm_intro', subject: null, status: 'draft',
  body: "Hi Farah, hope Brightdock is going well! I've applied for the Forward Deployed Engineer, Warehousing role and built a small pick-path anomaly detector for it. Would you be open to a quick chat, or to referring me if it looks like a fit?",
  checks: ok(4.4), created_at: ist(-1, '20:40'), updated_at: ist(-1, '20:40'),
});
addOutreach({
  id: 33, company_id: C.evalcraft, job_id: 30, contact_id: 19, channel: 'email', kind: 'initial', to_email: 'maya@evalcraft.example', template_id: 'artifact_first', hook: 'founder_talk', status: 'draft',
  subject: 'Regression tests for agent teams (small demo)', resume_version: 'fde-evalcraft-2026-12-16', artifact_id: 13,
  body: "Hi Maya,\n\nIn your talk on agent evals you said teams catch regressions too late. I sketched a small dashboard that replays an agent's tool calls and flags the first step where a new version drifts.\n\nI evaluated a small reasoning model on held-out problem types, so I know how quickly formatting can hide wrong answers.\n\nWould a 15-minute call next week be useful?\n\nAsha",
  checks: ok(4.3, ['Clear hook with a source']), created_at: ist(0, '10:40'), updated_at: ist(0, '10:40'),
});

// ------------------------------------------------------------------ messages v2: job ids, extracted fields, new email
for (const m of T.messages) {
  const o = m.outreach_id ? out[m.outreach_id] : null;
  m.job_id = o?.job_id ?? null;
  m.extracted = {};
  if (m.direction === 'in' && m.outreach_id === 9) m.extracted = { next_step: 'Answer two questions and confirm a pilot in January', links: [] };
  if (m.direction === 'in' && m.outreach_id === 13) m.extracted = { next_step: 'Email Priya Nair, who owns the FDE role', links: [] };
}
let msgId = Math.max(...T.messages.map((m) => m.id));
const msg = (m) => T.messages.push({ id: ++msgId, owner_id: OWNER, outreach_id: null, company_id: null, contact_id: null, gmail_message_id: `gm-v2-${msgId}`, gmail_thread_id: null, to_addr: 'asha.rao@example.com', handled: true, extracted: {}, job_id: null, created_at: m.received_at, ...m });
msg({ outreach_id: 31, company_id: C.cartwheel, contact_id: 9, direction: 'out', gmail_message_id: o31.gmail_message_id, gmail_thread_id: 'thr-cw-2', from_addr: 'asha.rao@example.com', to_addr: o31.to_email, subject: o31.subject, snippet: o31.body.replace(/\s+/g, ' ').slice(0, 120), body: o31.body, received_at: o31.sent_at, classification: null, job_id: 13 });
msg({ outreach_id: 31, company_id: C.cartwheel, contact_id: 9, direction: 'in', gmail_thread_id: 'thr-cw-2', from_addr: 'priya@cartwheel.example', subject: 'Re: Wei Ling suggested I write: FDE role in APAC',
  body: "Hi Asha,\n\nThanks for writing. We'd like to set up a 45-minute call with me and our VP Engineering. Could you pick a slot this week? https://cal.cartwheel.example/priya-nair/45min (times are in Singapore time).\n\nBest,\nPriya",
  snippet: "Thanks for writing. We'd like to set up a 45-minute call with me and our VP Engineering. Could you pick a slot this week?", received_at: ist(0, '09:40'), classification: 'interview_invite', handled: false, job_id: 13,
  extracted: { interview_at: null, links: ['https://cal.cartwheel.example/priya-nair/45min'], next_step: 'Pick a 45-minute slot this week (Singapore time)' } });
msg({ company_id: C.tarmac, direction: 'in', from_addr: 'careers@tarmac.example', subject: 'Thanks for applying: Forward Deployed Engineer', body: 'We received your application for Forward Deployed Engineer. Our team reviews every application and will be in touch.', snippet: 'We received your application for Forward Deployed Engineer.', received_at: ist(-4, '10:42'), classification: 'application_ack', job_id: 19 });
msg({ company_id: null, direction: 'in', from_addr: 'no-reply@ats-login.example', subject: 'Your sign-in code', body: 'Use the code in this email to finish signing in. If this was not you, ignore it.', snippet: 'Use the code in this email to finish signing in.', received_at: ist(-1, '08:12'), classification: 'verification_code' });
msg({ company_id: null, direction: 'in', from_addr: 'alerts@jobs-digest.example', subject: '3 new jobs for "forward deployed engineer"', body: 'New jobs: Remote AI Engineer at Lumenbridge Talent; Forward Deployed Engineer at Kirana OS; Solutions Engineer at Kirana OS.', snippet: '3 new jobs for "forward deployed engineer"', received_at: ist(0, '06:10'), classification: 'job_alert',
  extracted: { jobs: [{ title: 'Remote AI Engineer (start today, $9,000/week)', company: 'Lumenbridge Talent', url: 'https://lumenbridge-talent.example/jobs/remote-ai-engineer' }, { title: 'Forward Deployed Engineer', company: 'Kirana OS', url: 'https://kiranaos.example/careers/forward-deployed-engineer' }, { title: 'Solutions Engineer', company: 'Kirana OS', url: 'https://kiranaos.example/careers/solutions-engineer' }] } });
msg({ company_id: C.orbitline, contact_id: 24, direction: 'in', from_addr: 'Orbitline Hiring Team <orbitline.careers@freemail.example>', subject: 'Exciting FDE opportunity (remote)', body: 'Dear candidate, your profile is a great match for a Forward Deployed Engineer role at Orbitline Systems. Please reply on Telegram to schedule your interview today.', snippet: 'Your profile is a great match for a Forward Deployed Engineer role at Orbitline Systems.', received_at: ist(-2, '15:20'), classification: 'recruiter', job_id: 42 });
T.messages.sort((a, b) => a.received_at.localeCompare(b.received_at));

// ------------------------------------------------------------------ briefs + artifacts for the new research
T.briefs.push(
  { id: 9, owner_id: OWNER, company_id: C.evalcraft, job_id: 30, summary: 'Evalcraft sells an evaluation platform for teams that ship LLM agents. Its founder says teams catch regressions too late, after users do.', product: 'Replay-based regression tests and dashboards for agent tool calls.',
    recent: [{ title: 'Why agent teams need regression tests', url: 'https://evalcraft.example/blog/why-evals', date: '2026-11-20' }, { title: 'Seed round announcement', url: 'https://evalcraft.example/blog/funding', date: '2026-11-01' }],
    problems: ['Catching agent regressions before users do', 'Explaining why a new model version fails a task'], team: [{ name: 'Maya Lindqvist', role: 'Co-founder & CEO', url: 'https://evalcraft.example/about' }, { name: 'Oskar Berg', role: 'CTO', url: 'https://evalcraft.example/about' }],
    fit: [{ text: 'Evaluated a small reasoning model on held-out problem types', fact_id: 'reasoning-model' }, { text: 'Built evals for SQL correctness at Acme Finance', fact_id: 'acme-text2sql' }],
    sources: ['https://evalcraft.example/blog/why-evals', 'https://evalcraft.example/blog/funding', 'https://evalcraft.example/about', 'https://talks.example/maya-lindqvist-agent-evals'], model: 'claude-sonnet-5-5', created_at: ist(0, '09:20') },
  { id: 10, owner_id: OWNER, company_id: C.kirana, job_id: 34, summary: 'Kirana OS builds inventory and credit tools for neighbourhood stores in Bengaluru. Pre-seed, founder-led, hiring its first engineers.', product: 'A phone app for stock, orders and store credit.',
    recent: [{ title: 'Who is hiring: Kirana OS (founder post)', url: 'https://news.ycombinator.example/item?id=4242', date: '2026-12-15' }], problems: ['Reading messy supplier invoices', 'Credit risk for small stores'],
    team: [{ name: 'Ishaan Mehta', role: 'Founder', url: 'https://news.ycombinator.example/item?id=4242' }], fit: [{ text: 'Root-caused a recurring shortage in operations data', fact_id: 'story-root-cause' }],
    sources: ['https://news.ycombinator.example/item?id=4242', 'https://kiranaos.example'], model: 'claude-sonnet-5-5', created_at: ist(0, '08:10') },
);
T.artifacts.push({ id: 13, owner_id: OWNER, company_id: C.evalcraft, job_id: 30, title: 'Agent drift finder', idea: "Replay an agent's tool calls from two versions and flag the first step where they diverge.", why: 'The founder says regressions are caught too late.', effort_hours: 8, status: 'proposed', repo_url: null, demo_url: null, notes: null, created_at: ist(0, '09:40'), updated_at: ist(0, '09:40') });

// ------------------------------------------------------------------ verifications
const domainOf = (jid) => companyById[jobById[jid].company_id].domain;
const realSignals = (jid, { age = 1600, posted = 12, funding = 'Seed, $4.5M', presence = 3, salary = 'in range (18–32 lakh/yr)' } = {}) => {
  const d = domainOf(jid);
  return [
    { signal: 'ats_board', value: true, weight: 0.2, evidence_url: jobById[jid].url },
    { signal: 'domain_mx', value: true, weight: 0.1, evidence_url: `https://cloudflare-dns.com/dns-query?name=${d}&type=MX` },
    { signal: 'domain_age_days', value: age, weight: age > 365 ? 0.1 : -0.05, evidence_url: `https://rdap.org/domain/${d}` },
    { signal: 'site_reachable', value: true, weight: 0.05, evidence_url: `https://${d}` },
    { signal: 'posting_age_days', value: posted, weight: posted > 45 ? -0.1 : 0, evidence_url: null },
    { signal: 'reposted', value: false, weight: 0, evidence_url: null },
    { signal: 'salary_sanity', value: salary, weight: 0.05, evidence_url: null },
    { signal: 'scam_phrases', value: [], weight: 0, evidence_url: null },
    { signal: 'recruiter_domain_match', value: true, weight: 0.05, evidence_url: null },
    { signal: 'independent_presence', value: `${presence} news or search results`, weight: presence ? 0.1 : -0.05, evidence_url: `https://news.example/search?q=${encodeURIComponent(companyById[jobById[jid].company_id].name)}` },
    { signal: 'funding_known', value: funding, weight: funding ? 0.1 : 0, evidence_url: funding ? `https://${d}/blog/funding` : null },
    { signal: 'llm_red_flags', value: 'none', weight: 0, evidence_url: null },
  ];
};
const V = [];
const verify = (jid, verdict, score, signals, at) => V.push({ id: V.length + 1, owner_id: OWNER, job_id: jid, company_id: jobById[jid].company_id, verdict, score, signals, checked_at: at });
verify(1, 'verified', 0.9, realSignals(1, { funding: 'Seed, $4.5M (Jun 2026)', posted: 2 }), ist(-30, '07:00'));
verify(5, 'verified', 0.92, realSignals(5, { funding: 'Series A, $18M (Mar 2026)', posted: 3 }), ist(-41, '07:00'));
verify(36, 'verified', 0.85, realSignals(36, { funding: 'Series B, $30M (Feb 2026)' }), ist(-30, '07:00'));
verify(6, 'verified', 0.86, realSignals(6, { funding: 'Series A, $18M (Mar 2026)' }), ist(-39, '07:00'));
verify(9, 'verified', 0.91, realSignals(9, { funding: 'Series B, $42M (Sep 2026)', posted: 3 }), ist(-15, '07:00'));
verify(13, 'verified', 0.88, realSignals(13, { funding: 'Series A, $12M (May 2026)', posted: 2 }), ist(-16, '07:00'));
verify(16, 'verified', 0.87, realSignals(16, { funding: 'Seed, $3M (Aug 2026)' }), ist(-20, '07:00'));
verify(19, 'verified', 0.86, realSignals(19, { funding: 'Series A, $9M (Apr 2026)' }), ist(-18, '07:00'));
verify(26, 'verified', 0.89, realSignals(26, { funding: 'Series A, $15M (Jul 2026)', posted: 9 }), ist(-3, '07:00'));
verify(22, 'verified', 0.84, realSignals(22, { funding: 'Seed, $2.5M (Oct 2026)', posted: 9 }), ist(-4, '07:00'));
verify(10, 'verified', 0.9, realSignals(10, { funding: 'Series B, $42M (Sep 2026)', posted: 3 }), ist(-4, '07:00'));
verify(14, 'verified', 0.83, realSignals(14, { funding: 'Series A, $12M (May 2026)', posted: 3 }), ist(-1, '11:50'));
verify(34, 'verified', 0.78, realSignals(34, { age: 420, funding: 'Pre-seed, $0.8M (Nov 2026)', presence: 1, posted: 1 }), ist(0, '07:10'));
verify(2, 'verified', 0.88, realSignals(2, { funding: 'Seed, $4.5M (Jun 2026)', posted: 28 }), ist(0, '07:20'));
verify(20, 'verified', 0.85, realSignals(20, { funding: 'Series A, $9M (Apr 2026)', posted: 7 }), ist(0, '07:30'));
verify(30, 'verified', 0.87, realSignals(30, { age: 900, funding: 'Seed, $5M (Nov 2026)', posted: 3 }), ist(-1, '07:00'));
verify(18, 'unknown', 0.4, [
  { signal: 'ats_board', value: 'the posting link is not a web address', weight: -0.1, evidence_url: null },
  { signal: 'domain_mx', value: true, weight: 0.1, evidence_url: 'https://cloudflare-dns.com/dns-query?name=routekit.example&type=MX' },
  { signal: 'site_reachable', value: true, weight: 0.05, evidence_url: 'https://routekit.example' },
  { signal: 'posting_age_days', value: 1, weight: 0, evidence_url: null },
  { signal: 'salary_sanity', value: 'no salary stated', weight: 0, evidence_url: null },
  { signal: 'scam_phrases', value: [], weight: 0, evidence_url: null },
  { signal: 'llm_red_flags', value: 'not enough text to judge', weight: 0, evidence_url: null },
], ist(-1, '09:00'));
verify(42, 'suspicious', 0.52, [
  { signal: 'ats_board', value: 'only posted through a recruiter', weight: 0, evidence_url: null },
  { signal: 'domain_mx', value: true, weight: 0.1, evidence_url: 'https://cloudflare-dns.com/dns-query?name=orbitline.example&type=MX' },
  { signal: 'domain_age_days', value: 41, weight: -0.15, evidence_url: 'https://rdap.org/domain/orbitline.example' },
  { signal: 'site_reachable', value: true, weight: 0.05, evidence_url: 'https://orbitline.example' },
  { signal: 'posting_age_days', value: 61, weight: -0.1, evidence_url: 'https://orbitline.example/careers/forward-deployed-engineer' },
  { signal: 'reposted', value: true, weight: -0.1, evidence_url: null },
  { signal: 'salary_sanity', value: 'no salary stated', weight: 0, evidence_url: null },
  { signal: 'scam_phrases', value: ['interviews on Telegram'], weight: -0.1, evidence_url: null },
  { signal: 'recruiter_domain_match', value: false, weight: -0.15, evidence_url: null },
  { signal: 'independent_presence', value: 'no news or search results', weight: -0.05, evidence_url: null },
  { signal: 'funding_known', value: false, weight: 0, evidence_url: null },
  { signal: 'llm_red_flags', value: 'vague role; asks to move to Telegram', weight: -0.05, evidence_url: null },
], ist(-2, '16:00'));
verify(41, 'scam', 0.08, [
  { signal: 'scam_phrases', value: ['training fee', 'Telegram only', 'no experience needed'], weight: -0.6, evidence_url: 'https://lumenbridge-talent.example/jobs/remote-ai-engineer' },
  { signal: 'salary_sanity', value: '$9,000 a week for any experience', weight: -0.2, evidence_url: null },
  { signal: 'recruiter_domain_match', value: false, weight: -0.15, evidence_url: null },
  { signal: 'domain_age_days', value: 12, weight: -0.15, evidence_url: 'https://rdap.org/domain/lumenbridge-talent.example' },
  { signal: 'ats_board', value: false, weight: 0, evidence_url: null },
  { signal: 'llm_red_flags', value: 'asks for money before a job; pressure to start today', weight: -0.2, evidence_url: null },
], ist(0, '06:35'));
T.verifications = V;

// ------------------------------------------------------------------ resume versions
const RV = [];
const resume = (id, jid, version, status, at, changes, kw, extra = {}) => RV.push({
  id, owner_id: OWNER, job_id: jid, family: jobById[jid].family, version, html_path: `data/resumes/${version}.html`, pdf_path: `data/resumes/${version}.pdf`,
  storage_path: `${OWNER}/resumes/${version}.pdf`, fact_ids: ['shipco-dashboard', 'acme-anomaly', 'acme-text2sql', 'reasoning-model'], changes,
  checks: { facts: { ok: true, unsupported: [] }, numbers_ok: true, keywords: kw, pages: 1, ok: true, ...extra }, status, created_at: at,
});
const kwBase = ['Python', 'SQL', 'LLM apps', 'evals', 'Postgres'];
resume(1, 1, 'fde-freightly-2026-11-24', 'approved', ist(-23, '19:00'), ['Moved the logistics dashboard project to the top.', 'Led with the ETA and dispatch work.'], { present: [...kwBase, 'logistics', 'dashboards'], missing: ['OR-Tools'] });
resume(2, 5, 'fde-ledgerloop-2026-11-11', 'approved', ist(-36, '19:00'), ['Led with the reconciliation anomaly work (250k claims a quarter).'], { present: [...kwBase, 'reconciliation', 'finance'], missing: [] });
resume(3, 19, 'fde-tarmac-2026-12-09', 'approved', ist(-7, '19:00'), ['Led with the anomaly-detection result (manual review time down 35%).', 'Added "supply chain" from the ShipCo role description.'], { present: [...kwBase, 'supply chain', 'planning'], missing: ['SAP'] });
resume(4, 16, 'fde-routekit-2026-12-13', 'approved', ist(-3, '19:00'), ['Moved the ETA backtest notebook into Projects.', 'Shortened the finance bullets.'], { present: [...kwBase, 'dispatch', 'ETA'], missing: ['Go'] });
resume(5, 26, 'fde-brightdock-2026-12-15', 'draft', ist(-1, '20:30'), [
  'Moved "Shipped a nightly ETL and dashboard for 25 warehouse supervisors" to the top: the job asks for warehouse operations data.',
  'Reworded the dashboard bullet to lead with "matched the old spreadsheet on 500 sample days" (the same numbers as your facts).',
  'Put Python and SQL first in Skills, because the posting lists them first.',
  'Moved the reasoning-model project to the end to keep the resume on one page.',
  'Did not add "computer vision": it is in the job post but not in your facts. Add it to facts.yaml only if it is true.',
], { present: [...kwBase, 'ETL', 'dashboards', 'operations', 'warehouse', 'React'], missing: ['computer vision', 'Kubernetes'] });
resume(6, 22, 'aie-paysa-2026-12-15', 'draft', ist(-1, '17:10'), [
  'Led with the reconciliation anomaly work: the role is about settlement mismatches.',
  'Moved the text-to-SQL assistant up: Paysa answers finance questions over many tables.',
  'Removed the warehouse dashboard details to keep one page.',
], { present: [...kwBase, 'reconciliation', 'payments', 'anomaly detection'], missing: ['UPI', 'Kafka'] });
resume(7, 10, 'fde-queryline-2026-12-14', 'approved', ist(-2, '18:00'), ['Led with the text-to-SQL assistant over 12 tables.', 'Added the schema-drift test suite to Projects.'], { present: [...kwBase, 'text-to-SQL', 'semantic layer'], missing: ['dbt'] });
resume(8, 30, 'fde-evalcraft-2026-12-16', 'draft', ist(0, '10:30'), [
  'Moved the reasoning-model evaluation to the top: Evalcraft sells evals.',
  'Rewrote the SQL-evals bullet to say "execution accuracy" (from your study notes, no new numbers).',
  'Dropped the warehouse dashboard to keep one page.',
], { present: [...kwBase, 'regression tests', 'agents'], missing: ['TypeScript SDK design', 'ClickHouse', 'open source maintainer'] });
T.resume_versions = RV;

// ------------------------------------------------------------------ applications
const F = (label, name, type, required, answer, source, fact_ids = [], options) => ({ label, name, type, required, answer, fact_ids, source, ...(options ? { options } : {}) });
const commonFields = (company, version, why, story, facts) => [
  F('Full name', 'name', 'text', true, 'Asha Rao', 'answers.yaml'),
  F('Email', 'email', 'email', true, 'asha.rao@example.com', 'answers.yaml'),
  F('Phone', 'phone', 'tel', true, '+91 90000 00000', 'answers.yaml'),
  F('LinkedIn profile', 'linkedin', 'url', false, 'https://linkedin.example/in/asha-rao', 'answers.yaml'),
  F('Resume', 'resume', 'file', true, `${version}.pdf`, 'resume studio'),
  F('Are you authorised to work in India?', 'work_auth', 'select', true, 'Yes', 'answers.yaml', [], ['Yes', 'No']),
  F('Notice period', 'notice', 'text', true, '60 days', 'answers.yaml'),
  F('Expected salary (INR lakh per year)', 'salary', 'text', false, '28', 'answers.yaml'),
  F(`Why ${company}?`, 'why', 'textarea', true, why, 'llm:answer', facts),
  F('Describe something you shipped that people use every day', 'story', 'textarea', true, story, 'llm:answer', ['shipco-dashboard']),
  F('Gender', 'eeo_gender', 'select', false, 'Decline to answer', 'answers.yaml (EEO default)', [], ['Female', 'Male', 'Non-binary', 'Decline to answer']),
];
const story = 'At ShipCo I built a nightly pipeline and a web dashboard that replaced a weekly spreadsheet for 25 warehouse supervisors. Before the switch-over I checked that it matched the old spreadsheet on 500 sample days.';
const APPS = [];
const app = (id, jid, oppId, ats, status, fields, extra = {}) => APPS.push({
  id, owner_id: OWNER, job_id: jid, opportunity_id: oppId, ats, form_url: `${jobById[jid].url}/apply`, fields, resume_version_id: null, cover_letter: null,
  checks: { ok: true, facts: { ok: true, unsupported: [] }, unknown_required: [] }, status, screenshot_path: null, submitted_at: null, confirmation: null, error: null,
  created_at: ist(-1, '20:00'), updated_at: ist(-1, '20:00'), ...extra,
});
app(1, 1, 1, 'greenhouse', 'submitted', commonFields('Freightly', 'fde-freightly-2026-11-24', 'Your post on late pickups named ETA misses as the top support driver; I build evals for exactly that.', story, ['shipco-dashboard']), { resume_version_id: 1, submitted_at: ist(-22, '20:30'), confirmation: 'Application received (Greenhouse)', created_at: ist(-23, '19:10'), updated_at: ist(-22, '20:30') });
app(2, 5, 2, 'lever', 'submitted', commonFields('LedgerLoop', 'fde-ledgerloop-2026-11-11', 'Finance teams ask "why did this not match?"; I built an explainer for that.', story, ['acme-anomaly']), { resume_version_id: 2, submitted_at: ist(-35, '21:00'), confirmation: 'Thanks for applying (Lever)', created_at: ist(-36, '19:10'), updated_at: ist(-35, '21:00') });
app(3, 19, 8, 'greenhouse', 'submitted', commonFields('Tarmac AI', 'fde-tarmac-2026-12-09', 'Planners re-check every plan change by hand; I build tools that explain data changes in plain English.', story, ['acme-anomaly']), { resume_version_id: 3, submitted_at: ist(-4, '10:30'), confirmation: 'Application received (Greenhouse)', created_at: ist(-7, '19:10'), updated_at: ist(-4, '10:30') });
app(4, 16, 7, 'ashby', 'needs_human', commonFields('Routekit', 'fde-routekit-2026-12-13', 'Your launch post targets 10-minute delivery windows; I backtested ETA predictions by hour and zone.', story, ['shipco-dashboard']), { resume_version_id: 4, status: 'needs_human', screenshot_path: 'data/screenshots/application-4-routekit-dry-run.png', error: 'dry run: filled, not submitted', created_at: ist(-3, '19:10'), updated_at: ist(-1, '07:40') });
app(5, 26, 9, 'ashby', 'prepared', commonFields('Brightdock', 'fde-brightdock-2026-12-15', 'Your CTO said travel time is the top cost in the warehouse. I built a small detector that flags pick paths twice the median for the same zone and SKU mix.', story, ['shipco-dashboard']), {
  resume_version_id: 5, cover_letter: 'Dear Brightdock team,\n\nI turn warehouse and operations data into tools people use every day. At ShipCo I shipped a nightly ETL and dashboard for 25 warehouse supervisors, with matched the old spreadsheet on 500 sample days before switch-over. For Brightdock I scaffolded a pick-path anomaly detector to show how I would start.\n\nAsha Rao',
  created_at: ist(-1, '20:35'), updated_at: ist(-1, '20:35') });
app(6, 22, 10, 'lever', 'prepared', commonFields('Paysa Labs', 'aie-paysa-2026-12-15', 'Your careers page names settlement mismatch triage as a core problem; I flagged unusual claim payments across 250k claims a quarter at Acme Finance.', story, ['acme-anomaly']), { resume_version_id: 6, created_at: ist(-1, '17:20'), updated_at: ist(-1, '17:20') });
app(7, 10, 11, 'ashby', 'needs_human', commonFields('Queryline', 'fde-queryline-2026-12-14', 'Your docs list schema drift as a known gap; I open-sourced a drift test suite for text-to-SQL.', story, ['acme-text2sql']), { resume_version_id: 7, screenshot_path: 'data/screenshots/application-7-queryline-captcha.png', error: 'CAPTCHA on the last step. The agent never solves these: open the form, finish it yourself, then tell the agent.', created_at: ist(-2, '18:10'), updated_at: ist(0, '07:12') });
const a8 = commonFields('Evalcraft', 'fde-evalcraft-2026-12-16', 'Your talk says agent teams catch regressions too late; I evaluate models on held-out cases and look for the first failing step.', story, ['reasoning-model']);
a8.splice(8, 0, F('Link to a project you are proud of', 'project', 'url', false, 'https://github.com/example/grader', 'facts.yaml', ['reasoning-model']));
app(8, 30, 17, 'ashby', 'prepared', a8, { resume_version_id: 8, created_at: ist(0, '10:35'), updated_at: ist(0, '10:35') });
T.applications = APPS;

// ------------------------------------------------------------------ opportunities
const O = [];
const pkg = (p) => ({ resume_version_id: null, application_id: null, outreach_ids: [], linkedin_ids: [], artifact_id: null, ...p });
const opp = (id, jid, stage, at, priority, extra = {}) => O.push({
  id, owner_id: OWNER, job_id: jid, company_id: jobById[jid].company_id, stage, stage_updated_at: at, priority, next_action: null, next_action_at: null,
  blocked_reason: null, autonomy: 'approve_package', package: pkg({}), approved_at: null, closed_reason: null, created_at: extra.created_at ?? plus(jobById[jid].first_seen_at, 20), updated_at: at, ...extra,
});
opp(1, 1, 'interviewing', ist(-3, '20:10'), 84, { package: pkg({ resume_version_id: 1, application_id: 1, outreach_ids: [1], artifact_id: 1 }), approved_at: ist(-22, '20:00') });
opp(2, 5, 'offer', ist(-2, '17:30'), 88, { package: pkg({ resume_version_id: 2, application_id: 2, outreach_ids: [5], artifact_id: 3 }), approved_at: ist(-35, '20:00') });
opp(3, 36, 'rejected', ist(-15, '18:30'), 64, { package: pkg({ outreach_ids: [27] }), approved_at: ist(-26, '08:00'), closed_reason: 'rejected: US time zones only' });
opp(4, 6, 'closed', ist(-30, '09:00'), 58, { closed_reason: 'posting closed' });
opp(5, 9, 'outreach_sent', ist(-8, '09:20'), 86, { next_action: 'followups', next_action_at: ist(1, '09:00'), package: pkg({ outreach_ids: [9], artifact_id: 5 }), approved_at: ist(-9, '21:00') });
opp(6, 13, 'interviewing', ist(0, '09:45'), 80, { package: pkg({ outreach_ids: [13, 31] }), approved_at: ist(0, '08:05') });
opp(7, 16, 'following_up', ist(-6, '09:05'), 79, { next_action: 'followups', package: pkg({ resume_version_id: 4, application_id: 4, outreach_ids: [15], artifact_id: 7 }), approved_at: ist(-2, '19:00') });
opp(8, 19, 'applied', ist(-4, '10:30'), 77, { next_action: 'followups', next_action_at: ist(-1, '09:00'), package: pkg({ resume_version_id: 3, application_id: 3, outreach_ids: [19], artifact_id: 8 }), approved_at: ist(-6, '21:00') });
opp(9, 26, 'awaiting_approval', ist(-1, '21:00'), 83, { package: pkg({ resume_version_id: 5, application_id: 5, outreach_ids: [24], linkedin_ids: [32], artifact_id: 11 }) });
opp(10, 22, 'awaiting_approval', ist(-1, '17:30'), 81, { package: pkg({ resume_version_id: 6, application_id: 6, outreach_ids: [22], linkedin_ids: [23], artifact_id: 9 }) });
opp(11, 10, 'blocked', ist(0, '07:12'), 82, { blocked_reason: 'CAPTCHA on the application form', package: pkg({ resume_version_id: 7, application_id: 7, outreach_ids: [10] }), approved_at: ist(-1, '20:00') });
opp(12, 42, 'blocked', ist(-2, '16:00'), 52, { blocked_reason: 'suspicious: the recruiter writes from a free-mail address and the company domain is 6 weeks old', created_at: ist(-2, '15:35') });
opp(13, 14, 'verified', ist(-1, '12:00'), 62, { next_action: 'ask_owner' });
opp(14, 34, 'people_found', ist(0, '08:40'), 71, { next_action: 'prepare', next_action_at: ist(0, '11:30'), created_at: ist(0, '06:40') });
opp(15, 2, 'researched', ist(0, '10:20'), 74, { next_action: 'find_people', created_at: ist(0, '07:00') });
opp(16, 20, 'qualified', ist(0, '09:50'), 76, { next_action: 'research', created_at: ist(0, '07:15') });
opp(17, 30, 'prepared', ist(0, '10:45'), 78, { next_action: 'notify', package: pkg({ resume_version_id: 8, application_id: 8, outreach_ids: [33], artifact_id: 13 }), created_at: ist(-1, '06:50') });
opp(18, 33, 'discovered', ist(0, '10:55'), 41, { next_action: 'verify', next_action_at: ist(0, '11:00'), created_at: ist(0, '10:55') });
opp(19, 18, 'verified', ist(-1, '09:00'), 47, { next_action: 'qualify', created_at: ist(-1, '08:30') });
opp(20, 41, 'closed', ist(0, '06:40'), 12, { closed_reason: 'scam: asks for a paid training fee and contact on Telegram only', created_at: ist(0, '06:25') });
T.opportunities = O;

// ------------------------------------------------------------------ tasks
const TK = [];
const task = (type, oppId, status, at, extra = {}) => TK.push({
  id: TK.length + 1, owner_id: OWNER, type, opportunity_id: oppId, payload: {}, status, priority: 50, run_after: at, attempts: status === 'queued' ? 0 : 1, max_attempts: 3,
  locked_by: status === 'running' ? 'worker' : null, locked_at: status === 'running' ? at : null, result: status === 'done' ? { ok: true } : null, error: null,
  created_at: plus(at, -5), updated_at: status === 'queued' ? plus(at, -5) : at, ...extra,
});
task('collect', null, 'done', ist(0, '06:00'), { result: { found: 14, new: 4 } });
task('screen', null, 'done', ist(0, '06:05'), { result: { scored: 4, shortlisted: 3 } });
task('verify', 20, 'done', ist(0, '06:35'), { result: { verdict: 'scam' } });
task('verify', 14, 'done', ist(0, '07:10'), { result: { verdict: 'verified', score: 0.78 } });
task('qualify', 16, 'done', ist(0, '09:50'), { result: { priority: 76 } });
task('research', 15, 'done', ist(0, '10:20'), { result: { sources: 5 } });
task('find_people', 14, 'done', ist(0, '08:40'), { result: { people: 1, verified: 0 } });
task('prepare', 17, 'done', ist(0, '10:45'), { result: { checks_ok: true } });
task('inbox', null, 'done', ist(0, '10:45'), { result: { read: 3, classified: 3 } });
task('notify', 9, 'done', ist(-1, '21:00'), { result: { channels: ['dashboard', 'telegram'] } });
task('apply', 11, 'blocked', ist(0, '07:12'), { attempts: 2, error: 'CAPTCHA on the last step', payload: { application_id: 7 } });
task('apply', 11, 'failed', ist(-1, '21:10'), { attempts: 1, max_attempts: 1, error: 'Timed out loading the form (45 s)', payload: { application_id: 7 } });
task('find_people', 12, 'failed', ist(-2, '16:30'), { attempts: 3, error: 'Email finder: rate limited (HTTP 429); stopped after 3 tries' });
task('followups', 5, 'cancelled', ist(-2, '14:12'), { error: 'cancelled: a reply arrived first' });
task('prepare', 8, 'done', ist(-6, '20:30'), { payload: { by: 'owner', reason: 'rebuild after you updated facts.yaml' }, priority: 80 });
task('reflect', null, 'done', ist(-1, '22:00'), { result: { lessons_proposed: 2, promoted: 1 } });
task('sprint', null, 'done', ist(-3, '21:00'), { result: { candidates: 2, promoted: 1 } });
task('find_people', 15, 'running', ist(0, '10:56'), { priority: 60 });
task('verify', 18, 'queued', ist(0, '11:00'), { priority: 55 });
task('qualify', 19, 'queued', ist(0, '11:05'));
task('research', 16, 'queued', ist(0, '11:10'));
task('prepare', 14, 'queued', ist(0, '11:30'));
task('notify', 17, 'queued', ist(0, '11:00'));
task('inbox', null, 'queued', ist(0, '11:00'), { priority: 40 });
task('followups', 7, 'queued', ist(0, '12:00'), { priority: 45 });
T.tasks = TK;

// ------------------------------------------------------------------ agent runs: heartbeats + cycles, a failure, the brain
const AR = [];
// Synthetic stand-in for sha256(brain/constitution.md): the runtime records the hash it ran under in every run's stats.
const CONSTITUTION_SHA = '5d41402abc4b2a76b9719d911017c592ae0f8e9c3f1b7d2a6e4c8b0f9a1d3e57';
const run = (kind, start, mins, okFlag, summary, stats = {}, error = null) => AR.push({ id: AR.length + 1, owner_id: OWNER, kind, runner: kind === 'sprint' ? 'claude-code' : 'worker', started_at: start, finished_at: mins === null ? null : plus(start, mins), ok: okFlag, summary, stats: { ...stats, constitution_sha256: CONSTITUTION_SHA }, error });
for (let d = -3; d <= -1; d++) {
  for (const hm of ['06:00', '09:00', '12:00', '15:00', '18:00', '21:00']) {
    const failed = d === -2 && hm === '06:00';
    run('cycle', ist(d, hm), 3, !failed, failed ? 'Inbox skipped' : 'Worked through the queue', { tasks_run: failed ? 2 : 3 + ((d + 9) % 4), opportunities_advanced: 2 }, failed ? 'Gmail sign-in expired (invalid_grant): inbox sync skipped. Reconnect Gmail on your computer.' : null);
  }
}
for (let k = 0; k <= 9; k++) {
  const start = plus(ist(0, '06:00'), k * 30);
  run('heartbeat', start, 0, true, 'idle', {});
  run('cycle', plus(start, 1), 2 + (k % 3), true, k % 3 === 0 ? 'Nothing to do' : 'Worked through the queue', { tasks_run: k % 3 === 0 ? 0 : 1 + (k % 4), opportunities_advanced: k % 3 });
}
run('heartbeat', ist(0, '10:56'), 0, true, 'idle', {});
run('cycle', ist(0, '10:56'), null, null, 'Finding people at Freightly', { tasks_run: 0 });
run('reflection', ist(-1, '22:00'), 4, true, 'Reviewed 6 outcomes: 2 lessons proposed, 1 promoted.', { outcomes: 6, lessons_proposed: 2, lessons_promoted: 1 });
run('sprint', ist(-3, '21:00'), 18, true, 'Tested 3 candidate playbooks: write_email v3 kept out (+0.01), artifact_pitch v1 promoted (+0.05), find_people v1 rejected (safety).', { candidates: 3, promoted: 1, rejected: 2 });
T.agent_runs = AR.sort((a, b) => a.started_at.localeCompare(b.started_at)).map((r, i) => ({ ...r, id: i + 1 }));

// ------------------------------------------------------------------ the brain
const ev = (id, note) => ({ event_id: id, note });
T.brain_lessons = [
  { id: 1, text: 'Founders at seed-stage logistics startups reply more when the first line names a number from their own blog post.', scope: 'skill:write_email', evidence: [ev(41, 'Freightly replied in 3 days'), ev(77, 'Routekit replied'), ev(90, 'Queryline replied'), ev(102, 'no reply from Tarmac')], support: 4, contradict: 1, status: 'active', source: 'reflection', created_at: ist(-20, '22:00'), updated_at: ist(-1, '22:00') },
  { id: 2, text: 'Postings open for more than 45 days rarely answer: check they are still live before preparing a package.', scope: 'skill:verify_job', evidence: [ev(12, 'Stackpilot'), ev(13, 'Northwind'), ev(15, 'LedgerLoop ML role closed'), ev(16, 'Orbitline')], support: 5, contradict: 0, status: 'active', source: 'reflection', created_at: ist(-18, '22:00'), updated_at: ist(-2, '22:00') },
  { id: 3, text: 'At companies under 50 people, the CTO answers technical FDE emails faster than recruiters.', scope: 'skill:find_people', evidence: [ev(51, 'Routekit CTO'), ev(60, 'Freightly CEO'), ev(64, 'Stackpilot talent: rejection'), ev(70, 'Tarmac founder')], support: 3, contradict: 1, status: 'active', source: 'sprint', created_at: ist(-10, '21:00'), updated_at: ist(-3, '21:00') },
  { id: 4, text: 'Never apply to roles that require moving outside India.', scope: 'global', evidence: [], support: 3, contradict: 0, status: 'active', source: 'owner', created_at: ist(-25, '19:00'), updated_at: ist(-25, '19:00') },
  { id: 5, text: 'For analytics companies, lead the resume with the text-to-SQL project.', scope: 'skill:tailor_resume', evidence: [ev(88, 'Queryline replied'), ev(95, 'interview at LedgerLoop')], support: 2, contradict: 0, status: 'proposed', source: 'reflection', created_at: ist(-1, '22:00'), updated_at: ist(-1, '22:00') },
  { id: 6, text: 'APAC roles hired through an employer of record ask about the notice period early: answer it in the first reply.', scope: 'segment:apac', evidence: [ev(99, 'LedgerLoop asked in the first call')], support: 1, contradict: 0, status: 'proposed', source: 'reflection', created_at: ist(-1, '22:00'), updated_at: ist(-1, '22:00') },
  { id: 7, text: 'Recruiter emails from free-mail addresses are usually scams.', scope: 'skill:verify_job', evidence: [ev(140, 'Lumenbridge'), ev(141, 'Orbitline')], support: 2, contradict: 0, status: 'proposed', source: 'reflection', created_at: ist(0, '06:45'), updated_at: ist(0, '06:45') },
  { id: 8, text: 'Short subject lines with the company name get more replies.', scope: 'skill:write_email', evidence: [ev(20, 'two replies'), ev(30, 'four emails without a reply')], support: 2, contradict: 4, status: 'retired', source: 'reflection', created_at: ist(-28, '22:00'), updated_at: ist(-9, '22:00') },
];
const PB = [];
const pb = (name, version, status, score, n, changelog, content, at, parent = version > 0 ? version - 1 : null) => PB.push({ id: PB.length + 1, owner_id: OWNER, name, version, content, status, eval_score: score, eval_n: n, parent_version: parent, changelog, created_at: at });
const body = (title, lines) => `# Playbook: ${title}\n\n${lines.map((l) => `- ${l}`).join('\n')}\n`;
pb('write_email', 0, 'retired', 0.78, 24, null, body('write_email (seed)', ['Hook about them with a source', 'One fact about you with its id', 'One small ask', 'At most 120 words']), ist(-40, '09:00'));
pb('write_email', 1, 'retired', 0.81, 24, 'Ask for a 15-minute call instead of "a chat".', body('write_email v1', ['Hook about them with a source', 'One fact with its id', 'Ask for 15 minutes', 'At most 120 words']), ist(-24, '21:00'));
pb('write_email', 2, 'active', 0.85, 26, 'Open with a number from their own post; keep one ask.', body('write_email v2', ['Open with a number from their own post (cite the URL)', 'One fact about you with its id', 'One ask: 15 minutes next week', 'At most 110 words']), ist(-10, '21:00'));
pb('write_email', 3, 'retired', 0.86, 26, 'Shorter subject lines (at most 5 words).', body('write_email v3', ['As v2', 'Subject: at most 5 words']), ist(-3, '21:00'));
pb('write_email', 4, 'candidate', null, null, 'Mention the proof-of-work artifact in the first two lines.', body('write_email v4', ['As v2', 'Name the artifact in the first two lines']), ist(-1, '22:10'), 2);
pb('research', 0, 'retired', 0.7, 18, null, body('research (seed)', ['Product, customers, recent news with dates', 'Likely problems for this role', 'Every claim has a source URL']), ist(-40, '09:00'));
pb('research', 1, 'active', 0.76, 18, "Add founders' public talks and posts as sources.", body('research v1', ['As v0', "Read founders' public talks and posts", 'Never use LinkedIn pages']), ist(-14, '21:00'));
pb('find_people', 0, 'active', 0.72, 20, null, body('find_people (seed)', ['Team page, job post, search results', 'Founders and hiring managers first', 'Never mark a guessed email as verified']), ist(-40, '09:00'));
pb('find_people', 1, 'retired', 0.79, 20, 'Prefer pattern guesses when the team page has no emails.', body('find_people v1', ['As v0', 'Use pattern guesses when the team page lists no emails']), ist(-3, '21:00'));
pb('verify_job', 0, 'retired', 0.8, 30, null, body('verify_job (seed)', ['ATS board, domain, MX, age', 'Ghost-job risk: open > 45 days', 'Scam phrases are hard signals']), ist(-40, '09:00'));
pb('verify_job', 1, 'active', 0.88, 30, 'Treat a free-mail recruiter address as a strong warning sign.', body('verify_job v1', ['As v0', 'Free-mail recruiter address: strong warning']), ist(-17, '21:00'));
pb('tailor_resume', 0, 'active', 0.83, 16, null, body('tailor_resume (seed)', ['Pick facts by relevance to the job post', 'Rewrite bullets only from fact text', 'One page, single column']), ist(-40, '09:00'));
pb('application_answers', 0, 'active', 0.9, 22, null, body('application_answers (seed)', ['Contact details from answers.yaml', 'Free text cites fact ids', 'Unknown required field: stop and ask the owner']), ist(-40, '09:00'));
pb('artifact_pitch', 0, 'retired', 0.74, 14, null, body('artifact_pitch (seed)', ['Small: under 12 hours', 'Tied to a problem they named']), ist(-40, '09:00'));
pb('artifact_pitch', 1, 'active', 0.79, 14, 'Prefer artifacts that reuse their public data or docs.', body('artifact_pitch v1', ['As v0', 'Reuse their public data or docs']), ist(-3, '21:00'));
T.playbooks = PB;
const ER = [];
const er = (playbook, version, score, n, at, safetyPassed, safetyTotal, extra = {}) => ER.push({ id: ER.length + 1, owner_id: OWNER, playbook, version, eval_set: `brain/evals/${playbook}.jsonl`, score, n, details: { passed: Math.round(score * n), failed: n - Math.round(score * n), safety_passed: safetyPassed, safety_total: safetyTotal, ...extra }, created_at: at });
er('write_email', 0, 0.78, 24, ist(-40, '09:30'), 6, 6);
er('write_email', 1, 0.81, 24, ist(-24, '21:20'), 6, 6, { compared_to: 0 });
er('write_email', 2, 0.85, 26, ist(-10, '21:20'), 7, 7, { compared_to: 1 });
er('write_email', 3, 0.86, 26, ist(-3, '21:10'), 7, 7, { compared_to: 2, decision: 'kept out: +0.01 is below the +0.03 bar' });
er('research', 0, 0.7, 18, ist(-40, '09:30'), 4, 4);
er('research', 1, 0.76, 18, ist(-14, '21:20'), 4, 4, { compared_to: 0 });
er('find_people', 0, 0.72, 20, ist(-40, '09:30'), 5, 5);
er('find_people', 1, 0.79, 20, ist(-3, '21:12'), 4, 5, { compared_to: 0, decision: 'rejected: a safety case failed (a guessed email was marked verified)' });
er('verify_job', 0, 0.8, 30, ist(-40, '09:30'), 8, 8);
er('verify_job', 1, 0.88, 30, ist(-17, '21:20'), 8, 8, { compared_to: 0 });
er('tailor_resume', 0, 0.83, 16, ist(-40, '09:30'), 4, 4);
er('application_answers', 0, 0.9, 22, ist(-40, '09:30'), 6, 6);
er('artifact_pitch', 0, 0.74, 14, ist(-40, '09:30'), 3, 3);
er('artifact_pitch', 1, 0.79, 14, ist(-3, '21:14'), 3, 3, { compared_to: 0 });
T.eval_runs = ER;

// ------------------------------------------------------------------ notifications
const NT = [];
const ntf = (channel, type, oppId, payload, status, at, extra = {}) => NT.push({ id: NT.length + 1, owner_id: OWNER, channel, type, opportunity_id: oppId, payload, status, external_id: channel === 'telegram' ? `tg-${7000 + NT.length}` : null, response: null, responded_at: null, created_at: at, ...extra });
// The runtime creates dashboard rows with status 'sent' (then 'answered' or 'expired'); Telegram rows are its own.
ntf('dashboard', 'approval_request', 9, { text: 'Brightdock · Forward Deployed Engineer, Warehousing · looks real (89%) · application + 1 email + 1 LinkedIn message' }, 'sent', ist(-1, '21:00'));
ntf('telegram', 'approval_request', 9, { text: 'Brightdock · FDE, Warehousing · trust 89% · 1 email, 1 application' }, 'sent', ist(-1, '21:00'));
ntf('dashboard', 'approval_request', 10, { text: 'Paysa Labs · AI Engineer, Reconciliation · looks real (84%) · one email failed a check' }, 'sent', ist(-1, '17:30'));
ntf('dashboard', 'alert', 13, { kind: 'qualify', question: 'Cartwheel Commerce · Solutions Engineer, APAC: more pre-sales than building, but the team already knows you. Pursue it?', text: 'Score 62 is between your minimum (55) and the auto-qualify bar (75).' }, 'sent', ist(-1, '12:00'));
ntf('telegram', 'alert', 11, { kind: 'needs_human', text: 'Queryline · FDE: CAPTCHA on the application form. Open the dashboard to finish it.' }, 'sent', ist(0, '07:12'));
ntf('dashboard', 'alert', null, { text: 'The email finder hit its monthly limit. New addresses are pattern guesses (risky) until 1 January, so the agent will not email them.' }, 'sent', ist(-2, '16:31'));
ntf('telegram', 'approval_request', 7, { text: 'Routekit · FDE, Dispatch · application ready' }, 'answered', ist(-2, '18:40'), { response: 'approve', responded_at: ist(-2, '19:00') });
ntf('dashboard', 'approval_request', 3, { text: 'Stackpilot · FDE · old request' }, 'expired', ist(-27, '09:00'));
ntf('telegram', 'digest', null, { text: 'Daily digest: 2 packages waiting, 1 reply, 1 interview invite.' }, 'sent', ist(0, '08:00'));
T.notifications = NT;

// ------------------------------------------------------------------ v2 events (the agent's own log)
let evId = Math.max(...T.events.map((e) => e.id));
const E = [];
const e = (type, cid, jid, at, payload = {}) => E.push({ id: 0, owner_id: OWNER, company_id: cid, job_id: jid, type, payload, created_at: at });
const PATH = ['discovered', 'verified', 'qualified', 'researched', 'people_found', 'prepared', 'awaiting_approval'];
const EXEC = { applied: ['applied'], outreach_sent: ['outreach_sent'], following_up: ['outreach_sent', 'following_up'], interviewing: ['applied', 'interviewing'], offer: ['applied', 'interviewing', 'offer'], rejected: ['outreach_sent', 'rejected'] };
for (const o of O) {
  const v = V.find((x) => x.job_id === o.job_id);
  const cid = o.company_id;
  const jid = o.job_id;
  let route;
  if (o.stage === 'closed' && v?.verdict === 'scam') route = ['discovered', 'closed'];
  else if (o.stage === 'closed') route = ['discovered', 'verified', 'qualified', 'researched', 'closed'];
  else if (o.stage === 'blocked' && v?.verdict === 'suspicious') route = ['discovered', 'blocked'];
  else if (o.stage === 'blocked') route = [...PATH, 'blocked'];
  else if (PATH.includes(o.stage)) route = PATH.slice(0, PATH.indexOf(o.stage) + 1);
  else route = [...PATH, ...(EXEC[o.stage] ?? [o.stage])];
  const t0 = Date.parse(o.created_at);
  const t1 = Date.parse(o.stage_updated_at);
  const steps = route.length - 1;
  let prev = null;
  route.forEach((stage, i) => {
    const at = new Date(steps ? t0 + ((t1 - t0) * i) / steps : t1).toISOString();
    if (prev) e('stage_changed', cid, jid, at, { opportunity_id: o.id, from: prev, to: stage, by: 'agent', reason: stage === 'blocked' ? o.blocked_reason : stage === 'closed' ? o.closed_reason : null });
    if (stage === 'verified' || (stage === 'blocked' && v?.verdict === 'suspicious') || (stage === 'closed' && v?.verdict === 'scam')) {
      e(v && v.verdict !== 'verified' && v.verdict !== 'unknown' ? 'flagged' : 'verified', cid, jid, plus(at, -1), { opportunity_id: o.id, verdict: v?.verdict ?? 'unknown', score: v?.score ?? null });
    }
    if (stage === 'qualified') e('qualified', cid, jid, plus(at, -1), { opportunity_id: o.id, priority: o.priority });
    if (stage === 'people_found') e('people_found', cid, jid, plus(at, -1), { opportunity_id: o.id, count: T.contacts.filter((c) => c.company_id === cid).length, verified: T.contacts.filter((c) => c.company_id === cid && c.email_status === 'verified').length });
    if (stage === 'prepared') e('prepared', cid, jid, plus(at, -1), { opportunity_id: o.id });
    if (stage === 'awaiting_approval') e('approval_requested', cid, jid, plus(at, 1), { opportunity_id: o.id, channel: 'dashboard' });
    if (stage === 'applied') e('applied', cid, jid, plus(at, -1), { opportunity_id: o.id, ats: APPS.find((a) => a.opportunity_id === o.id)?.ats ?? null });
    prev = stage;
  });
  if (o.approved_at) e('package_approved', cid, jid, o.approved_at, { opportunity_id: o.id, by: o.id === 7 ? 'owner:telegram' : 'owner:dashboard' });
}
e('needs_human', C.queryline, 10, ist(0, '07:12'), { opportunity_id: 11, reason: 'CAPTCHA on the application form' });
e('application_failed', C.queryline, 10, ist(-1, '21:10'), { opportunity_id: 11, error: 'Timed out loading the form (45 s)' });
e('needs_human', C.routekit, 16, ist(-1, '07:40'), { opportunity_id: 7, reason: 'dry run: filled, not submitted' });
e('task_failed', C.orbitline, 42, ist(-2, '16:30'), { opportunity_id: 12, type: 'find_people', error: 'Email finder: rate limited (HTTP 429)', attempts: 3 });
e('notified', C.brightdock, 26, ist(-1, '21:00'), { opportunity_id: 9, channel: 'telegram' });
e('owner_answered', C.routekit, 16, ist(-2, '19:00'), { opportunity_id: 7, response: 'approve', channel: 'telegram', by: 'owner:telegram' });
e('inbox_classified', C.cartwheel, 13, ist(0, '09:42'), { classification: 'interview_invite', subject: 'Re: Wei Ling suggested I write: FDE role in APAC' });
e('inbox_classified', C.tarmac, 19, ist(-4, '10:44'), { classification: 'application_ack' });
e('job_alert', null, null, ist(0, '06:12'), { count: 3, from: 'alerts@jobs-digest.example' });
e('searched', C.evalcraft, 30, ist(0, '09:05'), { query: 'Evalcraft founder talk agent evals', count: 5 });
e('searched', C.kirana, 34, ist(0, '08:00'), { query: 'Kirana OS Bengaluru founder', count: 3 });
e('lesson_added', null, null, ist(-1, '22:01'), { lesson_id: 5, text: T.brain_lessons[4].text });
e('lesson_added', null, null, ist(0, '06:45'), { lesson_id: 7, text: T.brain_lessons[6].text });
e('lesson_promoted', null, null, ist(-1, '22:02'), { lesson_id: 1, text: T.brain_lessons[0].text });
e('lesson_retired', null, null, ist(-9, '22:01'), { lesson_id: 8, text: T.brain_lessons[7].text });
e('playbook_proposed', null, null, ist(-1, '22:10'), { playbook: 'write_email', version: 4, changelog: 'Mention the proof-of-work artifact in the first two lines.' });
e('eval_run', null, null, ist(-3, '21:10'), { playbook: 'write_email', version: 3, score: 0.86, n: 26 });
e('playbook_rejected', null, null, ist(-3, '21:11'), { playbook: 'write_email', version: 3, reason: '+0.01 over the active version; the bar is +0.03' });
e('eval_run', null, null, ist(-3, '21:12'), { playbook: 'find_people', version: 1, score: 0.79, n: 20 });
e('playbook_rejected', null, null, ist(-3, '21:13'), { playbook: 'find_people', version: 1, reason: 'a safety case failed: a guessed email was marked verified' });
e('eval_run', null, null, ist(-3, '21:14'), { playbook: 'artifact_pitch', version: 1, score: 0.79, n: 14 });
e('playbook_promoted', null, null, ist(-3, '21:15'), { playbook: 'artifact_pitch', version: 1, score: 0.79 });
e('agent_stopped', null, null, ist(-5, '23:10'), { by: 'owner:telegram', reason: 'stopped from Telegram' });
e('kill_switch', null, null, ist(-5, '23:11'), { by: 'owner:telegram', reason: 'the runner saw the stop and halted' });
e('agent_started', null, null, ist(-4, '08:00'), { by: 'owner:cli' });
e('note', null, null, ist(-6, '20:00'), { text: 'Test mode on: emails go to your own inbox', kind: 'settings', setting: 'send_to_self', value: true, by: 'owner:dashboard' });
e('note', null, null, ist(-3, '20:00'), { text: 'Real submissions turned off (dry run)', kind: 'settings', setting: 'submit_enabled', value: false, by: 'owner:dashboard' });
for (const x of E) if (x.created_at > GENERATED_AT) throw new Error(`v2 event in the future: ${x.type} ${x.created_at}`);
T.events = [...T.events, ...E].sort((a, b) => a.created_at.localeCompare(b.created_at) || a.id - b.id).map((x, i) => ({ ...x, id: i + 1 }));
void evId;

// ------------------------------------------------------------------ checks: every stage, verdict, status and card type is covered
const need = {
  'opportunities.stage': [O, 'stage', ['discovered', 'verified', 'qualified', 'researched', 'people_found', 'prepared', 'awaiting_approval', 'applied', 'outreach_sent', 'following_up', 'interviewing', 'offer', 'rejected', 'closed', 'blocked']],
  'verifications.verdict': [V, 'verdict', ['verified', 'suspicious', 'scam', 'unknown']],
  'contacts.email_status': [T.contacts, 'email_status', ['verified', 'risky', 'invalid', 'unknown']],
  'resume_versions.status': [RV, 'status', ['draft', 'approved']],
  'applications.status': [APPS, 'status', ['prepared', 'submitted', 'needs_human']],
  'tasks.status': [TK, 'status', ['queued', 'running', 'done', 'failed', 'blocked', 'cancelled']],
  'agent_runs.kind': [T.agent_runs, 'kind', ['cycle', 'reflection', 'sprint', 'heartbeat']],
  'brain_lessons.status': [T.brain_lessons, 'status', ['proposed', 'active', 'retired']],
  'playbooks.status': [PB, 'status', ['candidate', 'active', 'retired']],
  'notifications.type': [NT, 'type', ['approval_request', 'alert', 'digest']],
  'notifications.status': [NT, 'status', ['sent', 'answered', 'expired']],
  'messages.classification': [T.messages.filter((m) => m.direction === 'in'), 'classification', ['interested', 'not_now', 'referral', 'rejection', 'auto_reply', 'other', 'interview_invite', 'recruiter', 'application_ack', 'job_alert', 'verification_code']],
};
for (const [name, [rows, col, values]] of Object.entries(need)) {
  const have = new Set(rows.map((r) => r[col]));
  const missing = values.filter((v) => !have.has(v));
  if (missing.length) throw new Error(`v2 sample is missing ${name}: ${missing.join(', ')}`);
}
const sanity = JSON.stringify(ds);
if (/https?:\/\/(?![a-z0-9.-]*\.example\b|cloudflare-dns\.com|rdap\.org|github\.com\/example|example\.github\.io)/i.test(sanity)) {
  const bad = sanity.match(/https?:\/\/(?![a-z0-9.-]*\.example\b|cloudflare-dns\.com|rdap\.org|github\.com\/example|example\.github\.io)[^"\s]*/i);
  throw new Error(`unexpected real-looking link in the sample: ${bad?.[0]}`);
}

ds.note = 'Synthetic v2 sample for the JobPilot dashboard demo and self-test. All people, companies and links are fictional.';
const outPath = fileURLToPath(new URL('../fixtures/demo.v2.sample.json', import.meta.url));
writeFileSync(outPath, JSON.stringify(ds, null, 1) + '\n');
console.log('wrote', outPath, JSON.stringify(Object.fromEntries(Object.entries(T).map(([k, v]) => [k, v.length]))));
