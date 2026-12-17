// Builds fixtures/demo.sample.json: a synthetic, deterministic JobPilot dataset for the demo and the self-test.
// Every company, person, address and link is made up; domains use the reserved .example TLD.
// The owner is the fictional "Asha Rao" from profile.example/facts.yaml.
// Run: node scripts/make-sample.mjs   (no dependencies, no network)
import { writeFileSync, mkdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const OWNER = '00000000-0000-4000-8000-00000000a5a0';
const TODAY = '2026-12-16'; // IST date of GENERATED_AT
const GENERATED_AT = '2026-12-16T05:30:00.000Z'; // 11:00 IST, outside quiet hours

// IST wall-clock time on TODAY + dayOffset, as an ISO-8601 UTC string.
function ist(dayOffset, hm = '10:00') {
  const [h, m] = hm.split(':').map(Number);
  const base = Date.UTC(2026, 11, 16, h, m) - 330 * 60 * 1000; // IST = UTC+05:30
  return new Date(base + dayOffset * 86400000).toISOString();
}

// Small seeded PRNG so the file is identical on every run.
function mulberry32(seed) {
  return () => {
    seed |= 0; seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
const rnd = mulberry32(20261216);
const words = (s) => (s.trim().match(/\S+/g) || []).length;

// ------------------------------------------------------------------ companies
const C = {
  freightly: 1, ledgerloop: 2, queryline: 3, cartwheel: 4, routekit: 5, tarmac: 6,
  paysa: 7, brightdock: 8, evalcraft: 9, kirana: 10, stackpilot: 11, northwind: 12,
};
const companyRows = [
  [C.freightly, 'Freightly', 'freightly.example', 'seed', { round: 'seed', amount_usd: 4500000, date: '2026-06-10' }, '11-50', 'Bengaluru, India', 'Remote in India', ['logistics', 'supply chain'], 'Dispatch agents for mid-size 3PLs.', -30],
  [C.ledgerloop, 'LedgerLoop', 'ledgerloop.example', 'series_a', { round: 'series_a', amount_usd: 18000000, date: '2026-03-02' }, '51-200', 'Singapore', 'Remote across APAC', ['fintech', 'operations'], 'Reconciliation agents for finance ops teams.', -40],
  [C.queryline, 'Queryline', 'queryline.example', 'series_b', { round: 'series_b', amount_usd: 42000000, date: '2026-09-18' }, '51-200', 'San Francisco, USA', 'Remote (global)', ['devtools', 'analytics'], 'Text-to-SQL analytics agent with a semantic layer.', -14],
  [C.cartwheel, 'Cartwheel Commerce', 'cartwheel.example', 'series_a', { round: 'series_a', amount_usd: 12000000, date: '2026-05-20' }, '51-200', 'Singapore', 'Remote across APAC', ['e-commerce', 'operations'], 'Ops copilot for D2C brands: returns, inventory, support.', -16],
  [C.routekit, 'Routekit', 'routekit.example', 'seed', { round: 'seed', amount_usd: 3000000, date: '2026-08-01' }, '11-50', 'Pune, India', 'Hybrid Pune / remote India', ['ride-hailing', 'logistics'], 'Dispatch optimisation for ride-hailing and quick commerce fleets.', -20],
  [C.tarmac, 'Tarmac AI', 'tarmac.example', 'series_a', { round: 'series_a', amount_usd: 9000000, date: '2026-04-14' }, '11-50', 'Hyderabad, India', 'Remote in India', ['supply chain'], 'Supply-planning agents for manufacturers.', -18],
  [C.paysa, 'Paysa Labs', 'paysa.example', 'seed', { round: 'seed', amount_usd: 2500000, date: '2026-10-05' }, '11-50', 'Mumbai, India', 'Mumbai or remote India', ['fintech'], 'UPI and card reconciliation for marketplaces.', -10],
  [C.brightdock, 'Brightdock', 'brightdock.example', 'series_a', { round: 'series_a', amount_usd: 15000000, date: '2026-07-22' }, '51-200', 'Bengaluru, India', 'Remote in India', ['logistics', 'operations'], 'Warehouse operations automation (pick paths, dock scheduling).', -9],
  [C.evalcraft, 'Evalcraft', 'evalcraft.example', 'seed', { round: 'seed', amount_usd: 5000000, date: '2026-11-01' }, '1-10', 'London, UK', 'Remote (global)', ['devtools'], 'LLM evaluation platform for agent teams.', -3],
  [C.kirana, 'Kirana OS', 'kiranaos.example', 'pre_seed', { round: 'pre_seed', amount_usd: 800000, date: '2026-11-20' }, '1-10', 'Bengaluru, India', 'Bengaluru office', ['e-commerce', 'operations'], 'Inventory and credit tools for neighbourhood stores.', -1],
  [C.stackpilot, 'Stackpilot', 'stackpilot.example', 'series_b', { round: 'series_b', amount_usd: 30000000, date: '2026-02-11' }, '201-500', 'Austin, USA', 'Remote (US time zones)', ['devtools'], 'Coding agents for platform teams.', -30],
  [C.northwind, 'Northwind Health AI', 'northwind-health.example', 'series_c', { round: 'series_c', amount_usd: 80000000, date: '2025-12-01' }, '201-500', 'New York, USA', 'On-site NYC', ['healthcare'], null, -6],
];
const companies = companyRows.map(([id, name, domain, stage, funding, size, hq, remote, tags, notes, seen]) => ({
  id, owner_id: OWNER, name, domain, website: `https://${domain}`, stage,
  funding: { ...funding, source: `https://${domain}/blog/funding` }, size_hint: size, hq, remote_policy: remote,
  domain_tags: tags, notes, created_at: ist(seen, '07:00'), updated_at: ist(Math.min(0, seen + 2), '07:00'),
}));
const companyById = Object.fromEntries(companies.map((c) => [c.id, c]));

// ------------------------------------------------------------------ jobs (40)
// [id, company, title, family, eligibility, status, posted (day offset), yoe_min, location, remote, eligibility_reason]
const J = [
  [1, C.freightly, 'Forward Deployed Engineer', 'fde', 'india_ok', 'applied', -32, 2, 'Bengaluru or remote (India)', true, 'Posting says "remote within India".'],
  [2, C.freightly, 'AI Engineer, Agents', 'aie', 'global', 'pursuing', -28, 2, 'Remote', true, 'Remote, no country restriction stated.'],
  [3, C.freightly, 'Solutions Engineer', 'sol', 'apac', 'skipped', -27, 3, 'Remote (APAC)', true, 'APAC time zones.'],
  [4, C.freightly, 'Senior Data Scientist', 'ds', 'india_ok', 'filtered_out', -26, 6, 'Bengaluru', false, 'India-based, but needs 6+ years.'],
  [5, C.ledgerloop, 'Forward Deployed AI Engineer', 'fde', 'apac', 'applied', -42, 2, 'Remote (APAC)', true, 'Hires across APAC via employer of record.'],
  [6, C.ledgerloop, 'ML Engineer, Risk', 'mle', 'global', 'closed', -40, 3, 'Remote', true, 'Remote, worldwide.'],
  [7, C.ledgerloop, 'AI Engineer', 'aie', 'india_ok', 'shortlisted', -6, 2, 'Remote (India)', true, 'Lists India explicitly.'],
  [8, C.ledgerloop, 'Finance Operations Analyst', 'other', 'india_ok', 'filtered_out', -20, 1, 'Remote (India)', true, 'Not an engineering role.'],
  [9, C.queryline, 'AI Engineer, Text-to-SQL', 'aie', 'global', 'pursuing', -16, 2, 'Remote', true, 'Remote, worldwide; pays in USD.'],
  [10, C.queryline, 'Forward Deployed Engineer', 'fde', 'global', 'shortlisted', -5, 2, 'Remote', true, 'Remote, worldwide.'],
  [11, C.queryline, 'Solutions Architect (Berlin)', 'sol', 'eu_only', 'filtered_out', -15, 4, 'Berlin, Germany', false, 'Requires EU work authorisation.'],
  [12, C.queryline, 'Senior ML Engineer', 'mle', 'global', 'filtered_out', -15, 7, 'Remote', true, 'Needs 7+ years.'],
  [13, C.cartwheel, 'Forward Deployed Engineer', 'fde', 'apac', 'pursuing', -17, 2, 'Remote (APAC)', true, 'APAC time zones, contractor OK.'],
  [14, C.cartwheel, 'Solutions Engineer, APAC', 'sol', 'apac', 'shortlisted', -4, 2, 'Remote (APAC)', true, 'APAC time zones.'],
  [15, C.cartwheel, 'AI Engineer (Singapore on-site)', 'aie', 'onsite_other', 'filtered_out', -16, 2, 'Singapore (on-site)', false, 'On-site in Singapore only.'],
  [16, C.routekit, 'Forward Deployed Engineer, Dispatch', 'fde', 'india_ok', 'pursuing', -21, 2, 'Pune or remote (India)', true, 'India-based team.'],
  [17, C.routekit, 'ML Engineer, ETA', 'mle', 'india_ok', 'skipped', -21, 3, 'Pune', false, 'India-based team.'],
  [18, C.routekit, 'AI Engineer', 'aie', 'unclear', 'new', -1, null, 'Not stated', null, null],
  [19, C.tarmac, 'Forward Deployed Engineer', 'fde', 'india_ok', 'pursuing', -19, 2, 'Remote (India)', true, 'Remote within India.'],
  [20, C.tarmac, 'Solutions Engineer', 'sol', 'india_ok', 'shortlisted', -7, 2, 'Hyderabad or remote', true, 'India-based.'],
  [21, C.tarmac, 'AI Engineer, Planning', 'aie', 'india_ok', 'closed', -19, 3, 'Hyderabad', false, 'India-based.'],
  [22, C.paysa, 'AI Engineer, Reconciliation', 'aie', 'india_ok', 'pursuing', -11, 2, 'Mumbai or remote (India)', true, 'India-based.'],
  [23, C.paysa, 'Forward Deployed Engineer', 'fde', 'india_ok', 'shortlisted', -3, 1, 'Mumbai or remote (India)', true, 'India-based.'],
  [24, C.paysa, 'Data Scientist, Credit', 'ds', 'india_ok', 'skipped', -11, 2, 'Mumbai', false, 'India-based.'],
  [25, C.paysa, 'Backend Engineer (Go)', 'other', 'india_ok', 'filtered_out', -11, 3, 'Mumbai', false, 'Not an AI role.'],
  [26, C.brightdock, 'Forward Deployed Engineer, Warehousing', 'fde', 'india_ok', 'pursuing', -10, 2, 'Remote (India)', true, 'Remote within India.'],
  [27, C.brightdock, 'Solutions Engineer', 'sol', 'india_ok', 'shortlisted', -8, 3, 'Bengaluru', false, 'India-based.'],
  [28, C.brightdock, 'ML Engineer, Vision', 'mle', 'unclear', 'new', -2, 3, 'Not stated', null, null],
  [29, C.evalcraft, 'AI Engineer, Evals', 'aie', 'global', 'shortlisted', -3, 2, 'Remote', true, 'Remote, worldwide.'],
  [30, C.evalcraft, 'Forward Deployed Engineer', 'fde', 'global', 'shortlisted', -3, 2, 'Remote', true, 'Remote, worldwide.'],
  [31, C.evalcraft, 'Developer Advocate', 'other', 'global', 'filtered_out', -3, 2, 'Remote', true, 'Not an engineering role.'],
  [32, C.evalcraft, 'ML Engineer', 'mle', 'global', 'shortlisted', -3, 4, 'Remote', true, 'Remote, worldwide.'],
  [33, C.kirana, 'Forward Deployed Engineer', 'fde', 'india_ok', 'new', -1, 1, 'Bengaluru', false, null],
  [34, C.kirana, 'AI Engineer', 'aie', 'india_ok', 'new', -1, 2, 'Bengaluru', false, null],
  [35, C.kirana, 'Solutions Engineer', 'sol', 'india_ok', 'new', 0, 1, 'Bengaluru', false, null],
  [36, C.stackpilot, 'Forward Deployed Engineer', 'fde', 'global', 'closed', -31, 2, 'Remote', true, 'Remote; later said US time zones only.'],
  [37, C.stackpilot, 'AI Engineer, Agents', 'aie', 'global', 'skipped', -30, 3, 'Remote', true, 'Remote.'],
  [38, C.stackpilot, 'Solutions Engineer (US)', 'sol', 'us_only', 'filtered_out', -30, 3, 'Remote (US only)', true, 'US work authorisation required.'],
  [39, C.northwind, 'Forward Deployed Engineer (NYC on-site)', 'fde', 'us_only', 'filtered_out', -6, 3, 'New York, USA', false, 'US work authorisation, on-site.'],
  [40, C.northwind, 'AI Engineer', 'aie', 'onsite_other', 'filtered_out', -6, 2, 'New York, USA (on-site)', false, 'On-site in New York.'],
];
const SOURCE_OF = {
  [C.freightly]: ['greenhouse', 'freightly'], [C.ledgerloop]: ['lever', 'ledgerloop'], [C.queryline]: ['ashby', 'queryline'],
  [C.cartwheel]: ['workable', 'cartwheel'], [C.routekit]: ['ashby', 'routekit'], [C.tarmac]: ['greenhouse', 'tarmacai'],
  [C.paysa]: ['lever', 'paysa'], [C.brightdock]: ['ashby', 'brightdock'], [C.evalcraft]: ['ashby', 'evalcraft'],
  [C.kirana]: ['hn', 'whoishiring'], [C.stackpilot]: ['greenhouse', 'stackpilot'], [C.northwind]: ['remoteok', ''],
};
const slug = (s) => s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
const jobs = J.map(([id, cid, title, family, elig, status, posted, yoe, loc, remote, reason]) => {
  const co = companyById[cid];
  const [kind, token] = SOURCE_OF[cid];
  return {
    id, owner_id: OWNER, source_kind: kind, source_token: token, external_id: `${token || 'ro'}-${1000 + id}`,
    company_id: cid, company_name: co.name, title,
    url: `https://${co.domain}/careers/${slug(title)}`,
    location_text: loc, remote_flag: remote, posted_at: ist(posted, '09:00'),
    first_seen_at: ist(Math.min(0, posted + 1), '06:30'), last_seen_at: ist(status === 'closed' ? posted + 9 : 0, '06:30'),
    description: `${co.name} is hiring a ${title}. ${co.notes ?? ''} You will work with customers to ship LLM features, write evals and own integrations end to end.`,
    yoe_min: yoe, family, comp: family === 'other' ? null : { min: 18, max: 32, currency: 'INR', unit: 'lakh/yr', source: 'posting' },
    eligibility: elig, eligibility_reason: reason, status, content_hash: `h${id.toString(16).padStart(6, '0')}`,
  };
});
// Untrusted-data probe: one posting URL that must never become a link.
jobs[17].url = "javascript:alert('posting')";

// ------------------------------------------------------------------ matches (scored jobs only)
const W = { yoe: 0.2, skills: 0.25, family: 0.1, domain: 0.15, stage: 0.1, freshness: 0.1, warm_path: 0.05, artifact_feasible: 0.05 };
// [job, yoe, skills, family, domain, stage, freshness, warm, artifact, model_score, decided, decided_day, reasons]
const M = [
  [1, 1, 0.9, 1, 1, 1, 0.3, 0, 1, 0.71, 'pursue', -26, ['Dispatch + ETA work matches the logistics edge', 'Evals and agent experience', 'Seed stage, remote in India']],
  [2, 1, 0.8, 0.8, 1, 1, 0.4, 0, 0.8, 0.64, 'pursue', -25, ['Agent tooling in a logistics product', 'Remote, worldwide']],
  [3, 0.8, 0.5, 0.6, 1, 1, 0.4, 0, 0.5, 0.38, 'skip', -25, ['Pre-sales heavy; fewer build tasks']],
  [5, 1, 0.9, 1, 0.9, 1, 0.2, 0.6, 1, 0.77, 'pursue', -37, ['Reconciliation + anomaly detection matches acme-anomaly', 'Warm path: ex-colleague at LedgerLoop', 'APAC remote via EOR']],
  [6, 0.8, 0.6, 0.6, 0.9, 1, 0.2, 0.6, 0.6, 0.41, 'pursue', -37, ['Risk models; fewer customer-facing tasks']],
  [7, 1, 0.8, 0.8, 0.9, 1, 0.9, 0.6, 0.6, null, null, null, ['Same team as the FDE role you are interviewing for', 'India listed explicitly']],
  [9, 1, 1, 0.8, 0.6, 0.6, 0.6, 0, 1, 0.82, 'pursue', -12, ['Text-to-SQL matches acme-text2sql directly', 'Evals for SQL correctness', 'Series B, remote']],
  [10, 1, 0.9, 1, 0.6, 0.6, 1, 0, 0.9, null, null, null, ['Customer-facing build role on a text-to-SQL product', 'Posted 5 days ago', 'Remote, worldwide']],
  [13, 1, 0.8, 1, 1, 1, 0.5, 0, 0.8, 0.66, 'pursue', -10, ['E-commerce ops copilot fits the operations edge', 'APAC remote, contractor OK']],
  [14, 0.9, 0.7, 0.6, 1, 1, 1, 0, 0.6, null, null, null, ['Solutions work with ops-heavy D2C brands', 'Posted 4 days ago']],
  [16, 1, 0.8, 1, 1, 1, 0.4, 0, 0.9, 0.69, 'pursue', -15, ['Dispatch optimisation matches ride-hailing edge', 'India-based team']],
  [17, 0.8, 0.6, 0.6, 1, 1, 0.4, 0, 0.5, 0.33, 'skip', -15, ['ETA modelling is research-heavy']],
  [19, 1, 0.8, 1, 0.9, 1, 0.4, 0, 0.8, 0.62, 'pursue', -9, ['Supply planning + agents', 'Remote in India']],
  [20, 0.9, 0.6, 0.6, 0.9, 1, 0.8, 0, 0.5, null, null, null, ['Solutions role in supply chain', 'Posted a week ago']],
  [21, 0.8, 0.7, 0.8, 0.9, 1, 0.4, 0, 0.6, 0.45, 'pursue', -9, ['Planning models; posting closed later']],
  [22, 1, 0.9, 0.8, 1, 1, 0.7, 0.6, 0.9, 0.74, 'pursue', -4, ['UPI reconciliation matches finance experience', 'Warm path: CMRIT alumni at Paysa']],
  [23, 1, 0.8, 1, 1, 1, 1, 0.6, 0.8, null, null, null, ['FDE at a fintech seed startup', 'Warm path: CMRIT alumni', 'Posted 3 days ago']],
  [24, 1, 0.4, 0.2, 1, 1, 0.7, 0.6, 0.3, 0.22, 'skip', -4, ['Credit modelling, little LLM work']],
  [26, 1, 0.8, 1, 1, 1, 0.8, 0.6, 1, 0.79, 'pursue', -5, ['Warehouse ops matches shipco-dashboard', 'Warm path: ex-colleague', 'Remote in India']],
  [27, 0.3, 0.4, 0.6, 0.6, 0.6, 0.8, 0.6, 0.4, null, null, null, ['Needs 3 years of pre-sales']],
  [29, 1, 0.9, 0.8, 0.3, 1, 1, 0, 1, null, null, null, ['Evals are the product; matches reasoning-model evals', 'Posted 3 days ago', 'Remote, worldwide']],
  [30, 1, 0.8, 1, 0.3, 1, 1, 0, 0.9, null, null, null, ['Customer-facing evals work', 'Remote, worldwide']],
  [32, 0.5, 0.4, 0.6, 0.3, 1, 1, 0, 0.4, null, null, null, ['Needs 4 years; research focus']],
  [36, 1, 0.7, 1, 0.3, 0.6, 0.3, 0, 0.7, 0.4, 'pursue', -27, ['Agent tooling; remote']],
  [37, 0.8, 0.6, 0.8, 0.3, 0.6, 0.3, 0, 0.5, 0.3, 'skip', -27, ['Overlaps with the FDE role; skip one']],
];
const matches = M.map(([job_id, yoe, skills, family, domain, stage, fresh, warm, art, model, decided, dday, reasons]) => {
  const components = { eligibility: 1, yoe, skills, family, domain, stage, freshness: fresh, warm_path: warm, artifact_feasible: art };
  const score = Math.round(100 * Object.entries(W).reduce((s, [k, w]) => s + w * components[k], 0) * 10) / 10;
  const job = jobs[job_id - 1];
  return {
    job_id, owner_id: OWNER, score, components, reasons, model_score: model, decided,
    decided_at: decided ? ist(dday, '20:15') : null, created_at: job.first_seen_at,
  };
});

// ------------------------------------------------------------------ contacts
const contactRows = [
  [1, C.freightly, 'Meera Iyer', 'Co-founder & CEO', 'meera@freightly.example', 'team_page', null],
  [2, C.freightly, 'Arjun Menon', 'Head of Engineering', 'arjun@freightly.example', 'team_page', null],
  [3, C.freightly, 'Kavya Pillai', 'Operations Lead', 'kavya@freightly.example', 'team_page', null],
  [4, C.ledgerloop, 'Daniel Okafor', 'CTO', 'daniel@ledgerloop.example', 'team_page', null],
  [5, C.ledgerloop, 'Sana Qureshi', 'Head of Solutions', 'sana@ledgerloop.example', 'connections_csv', 'ex-colleague'],
  [6, C.queryline, 'Lena Fischer', 'Founder & CEO', 'lena@queryline.example', 'team_page', null],
  [7, C.queryline, 'Tom Becker', 'Engineering Manager', 'tom@queryline.example', 'team_page', null],
  [8, C.cartwheel, 'Wei Ling Tan', 'VP Engineering', 'weiling@cartwheel.example', 'team_page', null],
  [9, C.cartwheel, 'Priya Nair', 'Head of Solutions', 'priya@cartwheel.example', 'reply', null],
  [10, C.routekit, 'Rohan Desai', 'Co-founder & CTO', 'rohan@routekit.example', 'team_page', null],
  [11, C.routekit, 'Neha Kulkarni', 'ML Lead', 'neha@routekit.example', 'team_page', null],
  [12, C.tarmac, 'Vikram Shah', 'Founder', 'vikram@tarmac.example', 'team_page', null],
  [13, C.tarmac, 'Aisha Khan', 'Engineering Lead', 'aisha@tarmac.example', 'team_page', null],
  [14, C.paysa, 'Karthik Subramanian', 'Staff Engineer', null, 'connections_csv', 'CMRIT alumni'],
  [15, C.paysa, 'Ritu Agarwal', 'CTO', 'ritu@paysa.example', 'team_page', null],
  [16, C.brightdock, 'Sameer Joshi', 'Co-founder', 'sameer@brightdock.example', 'team_page', null],
  [17, C.brightdock, 'Farah Siddiqui', 'Engineering Manager', 'farah@brightdock.example', 'connections_csv', 'ex-colleague'],
  [18, C.stackpilot, 'Jordan Lee', 'Head of Talent', 'jordan@stackpilot.example', 'team_page', null],
];
const contacts = contactRows.map(([id, cid, name, role, email, source, warm]) => ({
  id, owner_id: OWNER, company_id: cid, name, role, email,
  linkedin_url: `https://linkedin.example/in/${slug(name)}`, source, warm_path: warm,
  notes: warm ? `Knows Asha (${warm}).` : null, created_at: companyById[cid].created_at,
}));
const contactById = Object.fromEntries(contacts.map((c) => [c.id, c]));

// ------------------------------------------------------------------ artifacts
// [id, company, job, title, idea, why, hours, status, repo, demo, proposedDay, chosenDay, builtDay]
const artifactRows = [
  [1, C.freightly, 1, 'ETA-error eval harness for dispatch agents', 'Replay 2 weeks of synthetic dispatch logs and score the agent on late-pickup predictions.', 'Their blog says ETA misses drive most support tickets.', 10, 'shared', 'https://github.com/example/freightly-eta-evals', 'https://example.github.io/freightly-eta-evals', -24, -24, -23],
  [2, C.freightly, 2, 'Exception-triage agent prototype', 'Classify dispatch exceptions and suggest the next action.', 'Overlaps with their own roadmap item.', 16, 'dropped', null, null, -24, null, null],
  [3, C.ledgerloop, 5, 'Reconciliation anomaly explainer', 'Explain why a ledger line failed to match, with the rule that fired.', 'Finance ops teams ask "why" before they trust automation.', 12, 'shared', 'https://github.com/example/recon-explainer', null, -36, -36, -35],
  [4, C.ledgerloop, 5, 'Month-end close checklist agent', 'Track close tasks and flag blockers from the ledger.', 'Customer quotes mention close delays.', 14, 'proposed', null, null, -36, null, null],
  [5, C.queryline, 9, 'Schema-drift test suite for text-to-SQL', 'Golden questions that break when a column is renamed; run against any semantic layer.', 'Their docs list schema drift as a known gap.', 8, 'shared', 'https://github.com/example/sql-drift-suite', null, -11, -11, -10],
  [6, C.queryline, 9, 'Query-cost guardrail', 'Estimate warehouse cost before running generated SQL.', 'Large customers complain about runaway queries.', 6, 'proposed', null, null, -11, null, null],
  [7, C.routekit, 16, 'Dispatch ETA backtest notebook', 'Backtest ETA predictions against synthetic trip logs by hour and zone.', 'Their launch post targets 10-minute delivery windows.', 6, 'shared', 'https://github.com/example/eta-backtest', null, -14, -14, -13],
  [8, C.tarmac, 19, 'Supply-plan explainer for planners', 'Turn a plan diff into a plain-English summary with the drivers.', 'Planners re-check every plan change by hand today.', 9, 'built', 'https://github.com/example/plan-explainer', null, -8, -4, -3],
  [9, C.paysa, 22, 'UPI reconciliation mismatch classifier', 'Classify UPI settlement mismatches into 6 causes with examples.', 'Their careers page names mismatch triage as a core problem.', 8, 'chosen', null, null, -3, -2, null],
  [10, C.paysa, 22, 'Chargeback evidence summarizer', 'Summarise order history into a chargeback response draft.', 'Mentioned in a customer case study.', 12, 'proposed', null, null, -3, null, null],
  [11, C.brightdock, 26, 'Pick-path anomaly detector', 'Flag pick paths that are 2x the median for the same zone and SKU mix.', 'Their CTO talk mentions travel time as the top cost.', 10, 'scaffolded', 'https://github.com/example/brightdock-pickpath', null, -4, -3, null],
  [12, C.brightdock, 26, 'Dock-door scheduling copilot', 'Suggest dock-door slots from inbound ASN data.', 'Inbound congestion is in their recent blog post.', 14, 'proposed', null, null, -4, null, null],
];
const artifacts = artifactRows.map(([id, cid, job, title, idea, why, hours, status, repo, demo, pDay, cDay, bDay]) => ({
  id, owner_id: OWNER, company_id: cid, job_id: job, title, idea, why, effort_hours: hours, status,
  repo_url: repo, demo_url: demo, notes: status === 'dropped' ? 'Too close to what their team already ships.' : null,
  created_at: ist(pDay, '07:45'), updated_at: ist(bDay ?? cDay ?? pDay, bDay != null ? '21:30' : cDay != null ? '21:00' : '07:45'),
  _chosen: cDay, _built: bDay,
}));

// ------------------------------------------------------------------ outreach
const ok = (rubric, notes = []) => ({ facts: { ok: true, unsupported: [] }, them: { ok: true, unsourced: [] }, rubric: { score: rubric, notes }, ok: true });
const outreachDefs = [
  // id, company, job, contact, artifact, channel, kind, template, hook, status, created, sent/scheduled, thread, subject, body, checks
  [1, C.freightly, 1, 1, 1, 'email', 'initial', 'artifact_first', 'domain_edge', 'sent', [-22, '18:00'], [-21, '09:10'], 'thr-fr-1',
    'ETA-error evals for Freightly dispatch (small demo inside)',
    "Hi Meera,\n\nYour post on late pickups said ETA misses drive most support tickets. I built a small eval harness that replays two weeks of synthetic dispatch logs and scores an agent's late-pickup predictions: https://example.github.io/freightly-eta-evals\n\nAt ShipCo I shipped a nightly ETL and dashboard that replaced a manual report for 25 warehouse supervisors, so I know how ops teams read these numbers.\n\nWould a 20-minute call next week be useful?\n\nAsha", ok(4.6)],
  [2, C.freightly, 2, 2, null, 'email', 'initial', 'problem_first', 'product_specific', 'skipped', [-22, '18:10'], null, null,
    'Exception triage at Freightly',
    'Hi Arjun,\n\nI noticed dispatch exceptions are triaged by hand. I have built LLM classifiers with evals for finance data and could help.\n\nAsha', ok(3.4, ['Generic; similar to the email to Meera'])],
  [3, C.freightly, 1, 1, null, 'email', 'reply', 'reply_v1', null, 'sent', [-17, '09:30'], [-17, '10:00'], 'thr-fr-1',
    'Re: ETA-error evals for Freightly dispatch (small demo inside)',
    'Hi Meera,\n\nThursday 3pm IST works. I will bring the harness and two ideas for scoring partial deliveries.\n\nAsha', ok(4.8)],
  [4, C.freightly, 2, 3, null, 'email', 'initial', 'artifact_first', 'product_specific', 'sent', [-21, '08:30'], [-20, '09:30'], 'thr-fr-2',
    'A replay harness for Freightly exception handling',
    'Hi Kavya,\n\nI built a replay harness for dispatch logs (https://example.github.io/freightly-eta-evals). If exception handling sits with ops, it might save your team a few manual checks each morning.\n\nAsha', ok(4.1)],
  [5, C.ledgerloop, 5, 4, 3, 'email', 'initial', 'artifact_first', 'metric', 'sent', [-35, '19:00'], [-34, '09:05'], 'thr-ll-1',
    'Explaining reconciliation misses (built a small tool)',
    'Hi Daniel,\n\nFinance teams ask "why did this not match?" before they trust automation. I built a small explainer that names the rule that fired for each unmatched line: https://github.com/example/recon-explainer\n\nAt Acme Finance I flagged unusual claim payments across 250k claims a quarter before payout, which cut manual review time by 35%.\n\nOpen to a short call?\n\nAsha', ok(4.7)],
  [6, C.ledgerloop, 5, 4, null, 'email', 'followup1', 'followup_v1', null, 'sent', [-31, '08:00'], [-30, '09:00'], 'thr-ll-1',
    'Re: Explaining reconciliation misses (built a small tool)',
    'Hi Daniel,\n\nFollowing up in case this got buried. Happy to walk through the explainer in 15 minutes.\n\nAsha', ok(4.2)],
  [7, C.ledgerloop, 5, 5, null, 'referral', 'initial', 'referral_ask', 'warm_intro', 'sent', [-34, '19:30'], [-33, '09:15'], 'thr-ll-2',
    'Quick favour: FDE role at LedgerLoop',
    'Hi Sana,\n\nGreat to see you at LedgerLoop. I applied for the Forward Deployed AI Engineer role; would you be comfortable referring me, or telling me who owns the hiring?\n\nAsha', ok(4.3)],
  [8, C.ledgerloop, 5, 4, null, 'email', 'thankyou', 'thankyou_v1', null, 'sent', [-10, '18:00'], [-9, '09:20'], 'thr-ll-1',
    'Thank you for the interviews',
    'Hi Daniel,\n\nThank you and the team for the conversations this week. I enjoyed the close-checklist problem and sketched two approaches I can share.\n\nAsha', ok(4.5)],
  [9, C.queryline, 9, 6, 5, 'email', 'initial', 'problem_first', 'product_specific', 'sent', [-9, '19:00'], [-8, '09:20'], 'thr-ql-1',
    'Schema drift tests for Queryline (open source)',
    'Hi Lena,\n\nYour docs list schema drift as a known gap for the semantic layer. I wrote a small suite of golden questions that fail loudly when a column is renamed: https://github.com/example/sql-drift-suite\n\nAt Acme Finance I built an LLM assistant that answers plain-English insurance-claims questions in SQL over 12 tables and cut turnaround by 70%.\n\nWould it help to run it against your demo warehouse?\n\nAsha', ok(4.6)],
  [10, C.queryline, 10, 7, null, 'email', 'initial', 'short_direct', 'open_source', 'sent', [-9, '19:10'], [-8, '09:40'], 'thr-ql-2',
    'FDE role: text-to-SQL evals',
    'Hi Tom,\n\nI build text-to-SQL systems with evals (12 tables, 70% faster turnaround at Acme Finance) and just open-sourced a schema-drift suite. Is the FDE role still open?\n\nAsha', ok(4.0)],
  [11, C.queryline, 9, 6, null, 'email', 'followup1', 'followup_v1', null, 'cancelled', [-8, '09:25'], null, 'thr-ql-1',
    'Re: Schema drift tests for Queryline (open source)',
    'Hi Lena,\n\nFollowing up on the drift suite. Happy to adapt it to your semantic layer.\n\nAsha', ok(4.0)],
  [12, C.queryline, 9, 6, 5, 'email', 'reply', 'reply_v1', null, 'draft', [-1, '18:40'], null, 'thr-ql-1',
    'Re: Schema drift tests for Queryline (open source)',
    "Hi Lena,\n\nThank you. For schema drift I would (1) snapshot the semantic layer nightly, (2) diff column names and types, and (3) re-run only the golden questions that touch changed columns, so a rename shows up as a failing test instead of a wrong answer.\n\nA paid two-week pilot sounds good. I could start on 4 January and share a written plan before then.\n\nAsha", ok(4.6)],
  [13, C.cartwheel, 13, 8, null, 'email', 'initial', 'short_direct', 'recent_launch', 'sent', [-8, '20:00'], [-7, '09:15'], 'thr-cw-1',
    'Returns copilot launch: an FDE who has done ops data',
    'Hi Wei Ling,\n\nCongrats on the returns copilot launch. I have spent two years turning operations data into tools people use daily, including a dashboard that replaced a manual report for 25 warehouse supervisors. Is there room for an FDE in APAC?\n\nAsha', ok(4.2)],
  [14, C.cartwheel, 13, 8, null, 'email', 'followup1', 'followup_v1', null, 'cancelled', [-7, '09:20'], null, 'thr-cw-1',
    'Re: Returns copilot launch: an FDE who has done ops data',
    'Hi Wei Ling,\n\nQuick follow-up in case this is useful.\n\nAsha', ok(3.8)],
  [15, C.routekit, 16, 10, 7, 'email', 'initial', 'artifact_first', 'domain_edge', 'sent', [-13, '19:00'], [-12, '09:00'], 'thr-rk-1',
    'ETA backtests for 10-minute windows',
    'Hi Rohan,\n\nYour launch post targets 10-minute delivery windows. I put together a notebook that backtests ETA predictions by hour and zone on synthetic trips: https://github.com/example/eta-backtest\n\nI work on logistics data at ShipCo and would love to help Routekit ship this to fleets.\n\nAsha', ok(4.4)],
  [16, C.routekit, 16, 10, null, 'email', 'followup1', 'followup_v1', null, 'sent', [-7, '08:00'], [-6, '09:05'], 'thr-rk-1',
    'Re: ETA backtests for 10-minute windows',
    'Hi Rohan,\n\nFollowing up with one result: the backtest shows most misses cluster in two evening hours. Happy to share the notebook in a call.\n\nAsha', ok(4.3)],
  [17, C.routekit, 16, 10, 7, 'email', 'followup2', 'followup_v2', null, 'draft', [-1, '20:00'], [0, '09:00'], 'thr-rk-1',
    'Re: ETA backtests for 10-minute windows',
    'Hi Rohan,\n\nLast note from me on this. If dispatch is not a priority right now, I will leave the notebook public for your team to use.\n\nAsha', ok(4.1)],
  [18, C.routekit, 16, 11, null, 'email', 'initial', 'problem_first', 'recent_launch', 'sent', [-12, '19:00'], [-11, '09:10'], 'thr-rk-2',
    'ETA modelling for quick commerce',
    'Hi Neha,\n\nSaw the quick-commerce launch. I have built evaluation pipelines for prediction models and could help measure ETA quality by zone.\n\nAsha', ok(3.9)],
  [19, C.tarmac, 19, 12, null, 'email', 'initial', 'problem_first', 'metric', 'sent', [-6, '19:00'], [-5, '09:10'], 'thr-tm-1',
    'Plan changes planners can read',
    'Hi Vikram,\n\nPlanners at manufacturers re-check every plan change by hand. I have built LLM tools that explain data changes in plain English, and at Acme Finance cut review time by 60%.\n\nWould a short call help?\n\nAsha', ok(4.0)],
  [20, C.tarmac, 19, 12, 8, 'email', 'followup1', 'followup_v1', null, 'draft', [-2, '19:00'], [-1, '09:00'], 'thr-tm-1',
    'Re: Plan changes planners can read',
    'Hi Vikram,\n\nSince my last note I built a small plan-diff explainer: https://github.com/example/plan-explainer. It turns two plan versions into a summary with the main drivers.\n\nAsha', ok(3.9, ['Could name one planner pain point'])],
  [21, C.tarmac, 19, 13, null, 'email', 'initial', 'artifact_first', 'domain_edge', 'sent', [-1, '19:30'], [0, '08:20'], 'thr-tm-2',
    'Supply-plan explainer (built for Tarmac)',
    'Hi Aisha,\n\nI built a small supply-plan explainer for planners (https://github.com/example/plan-explainer) and would love feedback from an engineering lead.\n\nAsha', ok(4.2)],
  [22, C.paysa, 22, 15, 9, 'email', 'initial', 'artifact_first', 'metric', 'draft', [-1, '17:00'], null, null,
    'UPI mismatch triage for Paysa',
    'Hi Ritu,\n\nYour careers page names settlement mismatch triage as a core problem. I am building a classifier that sorts UPI mismatches into six causes with examples.\n\nI led a team of 10 engineers that automated reconciliation at Acme Finance, and flagged unusual claim payments across 250k claims a quarter before payout.\n\nCould I share the first version next week?\n\nAsha',
    { facts: { ok: false, unsupported: ['led a team of 10 engineers'] }, them: { ok: true, unsourced: [] }, rubric: { score: 3.2, notes: ['Unsupported claim about team size', 'Strong problem framing'] }, ok: false }],
  [23, C.paysa, 22, 14, null, 'linkedin_manual', 'initial', 'referral_ask', 'warm_intro', 'draft', [-1, '17:20'], null, null,
    null,
    'Hi Karthik, fellow CMRIT alum here! I am applying for the AI Engineer (Reconciliation) role at Paysa. Would you be open to a 10-minute chat about the team, or to referring me if it seems a fit?',
    ok(4.4)],
  [24, C.brightdock, 26, 16, 11, 'email', 'initial', 'artifact_first', 'product_specific', 'approved', [-2, '18:00'], null, null,
    'Pick-path anomalies at Brightdock (repo inside)',
    'Hi Sameer,\n\nIn your talk you said travel time is the top cost in the warehouse. I scaffolded a detector that flags pick paths twice the median for the same zone and SKU mix: https://github.com/example/brightdock-pickpath\n\nAt ShipCo I shipped a nightly ETL and dashboard for 25 warehouse supervisors and verified matched the old spreadsheet on 500 sample days before switch-over.\n\nWould a 20-minute walkthrough help?\n\nAsha', ok(4.4)],
  [25, C.brightdock, 26, 17, null, 'referral', 'initial', 'referral_ask', 'warm_intro', 'draft', [0, '07:10'], null, null,
    'FDE role at Brightdock',
    "Hi Farah,\n\nHope Brightdock is treating you well! I saw you're expanding to 12 new warehouses this quarter. I applied for the FDE, Warehousing role; would you be comfortable referring me?\n\nAsha",
    { facts: { ok: true, unsupported: [] }, them: { ok: false, unsourced: ["you're expanding to 12 new warehouses this quarter"] }, rubric: { score: 3.6, notes: ['Claim about Brightdock has no source'] }, ok: false }],
  [26, C.brightdock, 27, 16, null, 'email', 'initial', 'short_direct', 'recent_launch', 'failed', [-3, '18:00'], null, null,
    'Solutions Engineer role',
    'Hi Sameer,\n\nI help operations teams adopt data tools. Is the Solutions Engineer role open to someone with two years of experience?\n\nAsha', ok(3.5)],
  [27, C.stackpilot, 36, 18, null, 'email', 'initial', 'short_direct', 'open_source', 'sent', [-26, '19:00'], [-25, '09:00'], 'thr-sp-1',
    'FDE role: agent evals experience',
    'Hi Jordan,\n\nI build LLM agents with evals and would love to talk about the Forward Deployed Engineer role. I am in Bengaluru and work remotely across time zones.\n\nAsha', ok(4.0)],
  [28, C.stackpilot, 36, 18, null, 'email', 'followup1', 'followup_v1', null, 'failed', [-20, '08:00'], null, 'thr-sp-1',
    'Re: FDE role: agent evals experience',
    'Hi Jordan,\n\nFollowing up on my note about the FDE role.\n\nAsha', ok(3.8)],
  [29, C.stackpilot, 36, 18, null, 'email', 'followup1', 'followup_v1', null, 'sent', [-19, '08:00'], [-18, '09:05'], 'thr-sp-1',
    'Re: FDE role: agent evals experience',
    'Hi Jordan,\n\nFollowing up on my note about the FDE role.\n\nAsha', ok(3.8)],
  [30, C.stackpilot, 36, 18, null, 'email', 'closeout', 'closeout_v1', null, 'sent', [-15, '19:00'], [-14, '10:00'], 'thr-sp-1',
    'Re: FDE role: agent evals experience',
    'Hi Jordan,\n\nThanks for letting me know. If you open roles in APAC time zones I would love to hear about them.\n\nAsha', ok(4.5)],
];
const outreach = outreachDefs.map(([id, cid, job, contact, artifact, channel, kind, template, hook, status, created, sentOrSched, thread, subject, body, checks]) => {
  const c = contact ? contactById[contact] : null;
  const sent = status === 'sent' ? ist(...sentOrSched) : null;
  const sched = status !== 'sent' && sentOrSched ? ist(...sentOrSched) : null;
  const createdAt = ist(...created);
  return {
    id, owner_id: OWNER, company_id: cid, job_id: job, contact_id: contact, artifact_id: artifact, channel, kind,
    to_email: channel === 'linkedin_manual' ? null : (id === 26 ? 'sameer@brightdock' : c?.email ?? null),
    subject, body, resume_version: kind === 'initial' ? 'fde-2026-12' : null, template_id: template, hook,
    checks: { ...checks, length_words: words(body) }, status, scheduled_for: sched, sent_at: sent,
    gmail_message_id: sent ? `gm-${id}-${thread}` : null, gmail_thread_id: thread ?? null,
    error: id === 26 ? 'Gmail API 400: Invalid To header (address has no domain)' : id === 28 ? 'Gmail API 429: rate limited; not retried automatically' : null,
    created_at: createdAt, updated_at: sent ?? (status === 'approved' ? ist(-1, '21:00') : status === 'failed' ? ist(created[0] + 1, '09:00') : createdAt),
  };
});
const outreachById = Object.fromEntries(outreach.map((o) => [o.id, o]));

// ------------------------------------------------------------------ messages (outbound copies + replies)
let msgId = 0;
const messages = [];
for (const o of outreach.filter((x) => x.status === 'sent')) {
  messages.push({
    id: ++msgId, owner_id: OWNER, outreach_id: o.id, company_id: o.company_id, contact_id: o.contact_id, direction: 'out',
    gmail_message_id: o.gmail_message_id, gmail_thread_id: o.gmail_thread_id, from_addr: 'asha.rao@example.com', to_addr: o.to_email,
    subject: o.subject, snippet: o.body.replace(/\s+/g, ' ').slice(0, 120), body: o.body, received_at: o.sent_at,
    classification: null, handled: true, created_at: o.sent_at,
  });
}
const replyDefs = [
  // outreach, contact, day, time, classification, handled, subject, body
  [1, 1, -18, '18:20', 'interested', true, 'Re: ETA-error evals for Freightly dispatch (small demo inside)', 'Thanks Asha, this is useful. The partial-delivery case is exactly where we struggle. Could we do a 30-minute call this week? Thursday 3pm IST?'],
  [4, 3, -19, '11:05', 'not_now', true, 'Re: A replay harness for Freightly exception handling', "I'm heads-down on peak season until January. Meera is the right person for this."],
  [6, 4, -28, '16:40', 'interested', true, 'Re: Explaining reconciliation misses (built a small tool)', 'Sorry for the slow reply. The explainer is close to something on our roadmap. Can you do a screen with our hiring manager next week?'],
  [7, 5, -20, '13:10', 'other', true, 'Re: Quick favour: FDE role at LedgerLoop', 'Referred you internally. The take-home brief is here: https://ledgerloop.example/take-home (internal link, ask Daniel for access).'],
  [9, 6, -2, '14:10', 'interested', false, 'Re: Schema drift tests for Queryline (open source)', 'Hi Asha, the drift suite is neat and we ran it on our demo warehouse. Two questions: how would you handle schema drift in customer warehouses we cannot snapshot, and would you be open to a paid two-week pilot in January?'],
  [13, 8, -1, '19:30', 'referral', false, 'Re: Returns copilot launch: an FDE who has done ops data', "Thanks Asha! I'm not on the hiring side for FDEs; looping in Priya Nair (priya@cartwheel.example), who runs Solutions and owns that role. <img src=x onerror=alert('xss')> Best, Wei Ling"],
  [15, 10, -12, '09:01', 'auto_reply', true, 'Automatic reply: ETA backtests for 10-minute windows', 'I am out of office until 14 December with limited access to email.'],
  [27, 18, -15, '17:45', 'rejection', true, 'Re: FDE role: agent evals experience', "Thanks for your interest. We've decided to move forward with candidates in US time zones for this role."],
];
for (const [oid, contact, day, hm, cls, handled, subject, body] of replyDefs) {
  const o = outreachById[oid];
  const at = ist(day, hm);
  messages.push({
    id: ++msgId, owner_id: OWNER, outreach_id: oid, company_id: o.company_id, contact_id: contact, direction: 'in',
    gmail_message_id: `gm-in-${msgId}`, gmail_thread_id: o.gmail_thread_id, from_addr: contactById[contact].email, to_addr: 'asha.rao@example.com',
    subject, snippet: body.slice(0, 120), body, received_at: at, classification: cls, handled, created_at: at,
  });
}
messages.sort((a, b) => a.received_at.localeCompare(b.received_at));
messages.forEach((m, i) => { m.id = i + 1; });

// ------------------------------------------------------------------ briefs
const src = (d, p) => `https://${d}/${p}`;
const RESEARCH_DAY = { [C.freightly]: -24, [C.ledgerloop]: -36, [C.queryline]: -11, [C.cartwheel]: -9, [C.routekit]: -14, [C.tarmac]: -8, [C.paysa]: -3, [C.brightdock]: -4 };
const briefDefs = [
  [C.freightly, 1, 'Freightly sells dispatch agents to mid-size 3PLs in India. The agent plans pickups and handles exceptions; ETA misses drive most support tickets.', 'Dispatch agent with an exceptions inbox and ETA predictions.',
    [['Late pickups and what we learned', 'blog/late-pickups', -40], ['Seed round led by a logistics fund', 'blog/funding', -190]],
    ['Scoring ETA predictions on partial deliveries', 'Turning exceptions into structured tasks', 'Onboarding new 3PL customers quickly'],
    [['Meera Iyer', 'Co-founder & CEO'], ['Arjun Menon', 'Head of Engineering']],
    [['Shipped an ETL and dashboard for 25 warehouse supervisors', 'shipco-dashboard'], ['Root-caused a recurring shortage in logistics data', 'story-root-cause']],
    ['blog/late-pickups', 'blog/funding', 'careers/forward-deployed-engineer', 'about']],
  [C.ledgerloop, 5, 'LedgerLoop builds reconciliation agents for finance ops teams across APAC. Customers ask for explanations before they trust auto-matching.', 'Auto-matching for bank, ledger and payout data.',
    [['Why explainability matters in reconciliation', 'blog/explainability', -50]], ['Explaining unmatched lines', 'Month-end close delays'],
    [['Daniel Okafor', 'CTO'], ['Sana Qureshi', 'Head of Solutions']],
    [['Flagged unusual claim payments across 250k claims a quarter', 'acme-anomaly']], ['blog/explainability', 'customers', 'careers']],
  [C.queryline, 9, 'Queryline is a text-to-SQL analytics agent with a semantic layer. Its docs list schema drift as a known gap.', 'Natural-language analytics on top of the warehouse.',
    [['Series B announcement', 'blog/series-b', -89], ['Semantic layer docs', 'docs/semantic-layer', -20]], ['Schema drift breaks golden questions', 'Runaway query cost'],
    [['Lena Fischer', 'Founder & CEO'], ['Tom Becker', 'Engineering Manager']],
    [['Built an LLM text-to-SQL assistant over 12 tables', 'acme-text2sql'], ['Evals for a small reasoning model', 'reasoning-model']], ['docs/semantic-layer', 'blog/series-b', 'careers']],
  [C.cartwheel, 13, 'Cartwheel Commerce runs an ops copilot for D2C brands: returns, inventory and support. It launched a returns copilot this month.', 'Ops copilot for D2C brands.',
    [['Introducing the returns copilot', 'blog/returns-copilot', -12], ['A post with a hostile link', null, -10]], ['Returns triage at scale', 'Inventory sync errors'],
    [['Wei Ling Tan', 'VP Engineering'], ['Priya Nair', 'Head of Solutions']],
    [['Shipped a daily-report replacement used by 25 warehouse supervisors', 'shipco-dashboard']], ['blog/returns-copilot', 'careers', 'data:text/html,<script>alert(1)</script>']],
  [C.routekit, 16, 'Routekit optimises dispatch for ride-hailing and quick-commerce fleets. Its launch post targets 10-minute delivery windows.', 'Dispatch optimiser with ETA predictions.',
    [['10-minute windows, explained', 'blog/ten-minute-windows', -25]], ['ETA quality by zone and hour'], [['Rohan Desai', 'Co-founder & CTO']],
    [['Logistics data work at ShipCo', 'shipco-dashboard']], ['blog/ten-minute-windows', 'careers']],
  [C.tarmac, 19, 'Tarmac AI builds supply-planning agents for manufacturers; planners re-check every plan change by hand.', 'Supply-planning agent.',
    [['What planners told us', 'blog/planner-interviews', -30]], ['Explaining plan changes', 'Data quality in ERP exports'], [['Vikram Shah', 'Founder']],
    [['Cut finance review time by 60% with anomaly detection', 'acme-anomaly']], ['blog/planner-interviews', 'careers']],
  [C.paysa, 22, 'Paysa Labs reconciles UPI and card payments for marketplaces; mismatch triage is a core problem on its careers page.', 'Payment reconciliation for marketplaces.',
    [['Hiring our first AI engineer', 'careers/ai-engineer-reconciliation', -11]], ['UPI settlement mismatches', 'Chargeback evidence'], [['Ritu Agarwal', 'CTO']],
    [['Finance anomaly detection at Acme', 'acme-anomaly'], ['Text-to-SQL for finance questions', 'acme-text2sql']], ['careers/ai-engineer-reconciliation', 'about']],
  [C.brightdock, 26, 'Brightdock automates warehouse operations; its CTO says travel time is the top cost.', 'Pick-path optimisation and dock scheduling.',
    [['CTO talk: travel time is the cost', 'blog/cto-talk', -15], ['Inbound congestion notes', 'blog/inbound', -6]], ['Pick-path anomalies', 'Dock-door congestion'],
    [['Sameer Joshi', 'Co-founder'], ['Farah Siddiqui', 'Engineering Manager']],
    [['Matched the old spreadsheet on 500 sample days before switch-over', 'shipco-dashboard']], ['blog/cto-talk', 'blog/inbound', 'careers']],
];
const briefs = briefDefs.map(([cid, job, summary, product, recent, problems, team, fit, sources], i) => {
  const d = companyById[cid].domain;
  return {
    id: i + 1, owner_id: OWNER, company_id: cid, job_id: job, summary, product,
    recent: recent.map(([title, path, day]) => ({ title, url: path ? src(d, path) : "javascript:alert('brief')", date: ist(day, '09:00').slice(0, 10) })),
    problems, team: team.map(([name, role]) => ({ name, role, url: src(d, 'about') })),
    fit: fit.map(([text, fact_id]) => ({ text, fact_id })),
    sources: sources.map((p) => (p.startsWith('data:') ? p : src(d, p))),
    model: 'gemini-2.5-pro', created_at: ist(RESEARCH_DAY[cid], '07:30'),
  };
});

// ------------------------------------------------------------------ events
const events = [];
const plus = (iso, minutes) => new Date(Date.parse(iso) + minutes * 60000).toISOString();
const evAt = (type, cid, job, at, payload = {}) => events.push({ id: 0, owner_id: OWNER, company_id: cid, job_id: job, type, payload, created_at: at });
for (const j of jobs) {
  evAt('found', j.company_id, j.id, j.first_seen_at, { source: j.source_kind });
  if (j.status === 'filtered_out') evAt('filtered_out', j.company_id, j.id, plus(j.first_seen_at, 5), { reason: j.eligibility_reason ?? 'filtered' });
}
for (const m of matches) {
  const job = jobs[m.job_id - 1];
  evAt('scored', job.company_id, m.job_id, plus(m.created_at, 10), { score: m.score });
  if (m.decided) evAt(m.decided === 'pursue' ? 'pursued' : 'skipped', job.company_id, m.job_id, m.decided_at);
}
for (const b of briefs) {
  evAt('researched', b.company_id, b.job_id, b.created_at, { pages: 5, brief_id: b.id });
  evAt('ideas_proposed', b.company_id, b.job_id, plus(b.created_at, 15), { count: artifacts.filter((a) => a.company_id === b.company_id).length });
}
for (const a of artifacts) {
  if (a._chosen != null) evAt('artifact_chosen', a.company_id, a.job_id, ist(a._chosen, '21:00'), { artifact_id: a.id });
  if (a._built != null) evAt('artifact_built', a.company_id, a.job_id, ist(a._built, '21:30'), { artifact_id: a.id, repo_url: a.repo_url });
  delete a._chosen; delete a._built;
}
for (const o of outreach) {
  evAt('drafted', o.company_id, o.job_id, o.created_at, { outreach_id: o.id, kind: o.kind });
  const approvedAt = o.sent_at ? plus(o.sent_at, o.id === 21 ? -30 : -13 * 60) : o.status === 'approved' ? o.updated_at : o.status === 'failed' ? plus(o.created_at, 120) : null;
  if (approvedAt) evAt('approved', o.company_id, o.job_id, approvedAt, { outreach_id: o.id });
  if (o.status === 'sent') {
    evAt('sent', o.company_id, o.job_id, o.sent_at, { outreach_id: o.id, kind: o.kind });
    if (o.kind === 'initial' && o.channel === 'email') evAt('followup_scheduled', o.company_id, o.job_id, plus(o.sent_at, 5), { outreach_id: o.id, after_days: 5 });
  }
  if (o.status === 'failed') evAt('error', o.company_id, o.job_id, o.updated_at, { message: `send failed: ${o.error}`, outreach_id: o.id });
}
for (const m of messages.filter((x) => x.direction === 'in' && x.classification !== 'auto_reply')) {
  evAt('replied', m.company_id, outreachById[m.outreach_id].job_id, plus(m.received_at, 3), { message_id: m.id, classification: m.classification });
}
evAt('note', C.freightly, 1, ist(-12, '19:00'), { text: 'Intro call went well. They use OR-Tools plus an LLM agent for dispatch exceptions.' });
evAt('interview', C.ledgerloop, 5, ist(-21, '18:00'), { text: 'Hiring manager screen with Daniel.', at: ist(-20, '16:00') });
evAt('interview', C.ledgerloop, 5, ist(-12, '18:00'), { text: 'Three virtual rounds: system design, pairing, customer case.', at: ist(-11, '14:00') });
evAt('offer', C.ledgerloop, 5, ist(-2, '17:30'), { text: 'Offer for the FDE role, remote from Bengaluru via employer of record. Details by email.' });
evAt('interview', C.freightly, 1, ist(-3, '20:10'), { text: 'Technical round with Arjun.', at: ist(2, '15:00') });
evAt('rejected', C.stackpilot, 36, ist(-15, '18:30'), { text: 'US time zones only.' });
evAt('closed', C.stackpilot, 36, ist(-14, '10:05'), { text: 'Sent a close-out note.' });
evAt('note', C.queryline, 9, ist(-1, '21:15'), { text: 'Pilot could start 4 Jan. Prepare a one-page plan.' });
evAt('error', null, null, ist(-11, '19:40'), { message: 'BudgetExceeded: daily LLM cost cap reached; ideas step skipped', task: 'ideas' });
events.sort((a, b) => a.created_at.localeCompare(b.created_at));
events.forEach((e, i) => { e.id = i + 1; });
for (const e of events) if (e.created_at > GENERATED_AT) throw new Error(`event in the future: ${e.type} ${e.created_at}`);

// ------------------------------------------------------------------ documents + chunks
const docDefs = [
  ['fact_sheet', 'facts.yaml (Asha Rao)', null, null,
    'Asha Rao, Bengaluru. Forward-deployed AI engineer for operations-heavy businesses, 2.5 years of experience.\n\nacme-text2sql: Built an LLM assistant that answers plain-English insurance-claims questions in SQL over 12 tables; answer time down 55%.\n\nacme-anomaly: Flagged unusual claim payments across 250k claims a quarter before payout; manual review time down 35%.\n\nshipco-dashboard: Built a nightly pipeline and web dashboard that replaced a weekly spreadsheet for 25 warehouse supervisors; matched the old spreadsheet on 500 sample days before switch-over.'],
  ['resume', 'Resume: FDE (December 2026)', null, null,
    'Experience: ShipCo Logistics, Operations Data Analyst (2025 to now): nightly ETL and React dashboard for 25 warehouse supervisors. Acme Finance, Data Analyst (2024 to 2025): text-to-SQL assistant over 12 tables, anomaly checks on 250k claims a quarter.\n\nSkills: Python, SQL, TypeScript, LLM apps, evals, RAG, agents, Postgres, FastAPI, React, Supabase.'],
  ['project', 'Grader model with GRPO + LoRA', null, 'https://github.com/example/grader',
    'Trained a 1B model with GRPO and LoRA to grade short math explanations and evaluated it on held-out problem types. Result: 61% agreement with human graders on held-out problems. Lessons: reward hacking shows up first in formatting; evals must check the answer, not the shape.'],
  ['story', 'STAR: Monday ETA root cause', null, null,
    'Situation: delivery time estimates looked wrong every Monday. Action: traced the pipeline end to end and found a time-zone bug in the weekend batch, not a model problem; fixed the batch and added a check. Result: Monday estimates went back to normal for all three regions.'],
  ['job_description', 'Queryline: AI Engineer, Text-to-SQL', C.queryline, 'https://queryline.example/careers/ai-engineer-text-to-sql',
    'You will own text-to-SQL quality for enterprise customers: build evals, golden question sets and guardrails for generated SQL. You will work with customers on semantic layer design and schema drift. Remote, worldwide.'],
  ['job_description', 'Brightdock: Forward Deployed Engineer, Warehousing', C.brightdock, 'https://brightdock.example/careers/forward-deployed-engineer-warehousing',
    'Work on-site (virtually) with warehouse customers to deploy pick-path optimisation and dock scheduling. Python, SQL and a bias for shipping. Remote within India.'],
  ['job_description', 'Evalcraft: AI Engineer, Evals', C.evalcraft, 'https://evalcraft.example/careers/ai-engineer-evals',
    'Design evaluation suites for agent teams: task success, tool-call accuracy and regression tracking. Experience with RL or reasoning models is a plus. Remote, worldwide.'],
  ['brief', 'Brief: Freightly', C.freightly, 'https://freightly.example/blog/late-pickups',
    'Freightly sells dispatch agents to mid-size 3PLs in India. ETA misses drive most support tickets. Likely problems: scoring ETA predictions on partial deliveries; turning exceptions into structured tasks.'],
  ['company_page', 'Queryline docs: semantic layer', C.queryline, 'https://queryline.example/docs/semantic-layer',
    'The semantic layer maps business terms to warehouse columns. Known limitation: when a column is renamed, saved questions can silently return wrong answers until the mapping is refreshed (schema drift).'],
  ['note', 'Call notes: Freightly intro', C.freightly, null,
    'Meera: dispatch exceptions are triaged by hand each morning. They use OR-Tools for routing and an LLM agent for exceptions. Interested in evals for partial deliveries. Next: technical round with Arjun.'],
  ['email', 'Email: Queryline reply (14 Dec)', C.queryline, null,
    'Lena asked how to handle schema drift in customer warehouses that cannot be snapshotted, and whether a paid two-week pilot in January works.'],
  ['study', 'Study notes: evaluating text-to-SQL', null, null,
    'Execution accuracy beats exact-match: compare result sets, not SQL strings. Keep a golden set per customer schema. Track drift by re-running only questions that touch changed columns. Cost guardrails: EXPLAIN before running.'],
];
const documents = docDefs.map(([kind, title, cid, url, content], i) => ({
  id: i + 1, owner_id: OWNER, kind, title, source_url: url, company_id: cid, content, meta: { chars: content.length },
  content_hash: `d${i + 1}`, created_at: ist(-20 + i, '08:00'), updated_at: ist(Math.min(0, -18 + i), '08:00'),
}));
const chunks = [];
for (const d of documents) {
  d.content.split(/\n\n+/).forEach((part, ordinal) => {
    chunks.push({ id: chunks.length + 1, owner_id: OWNER, document_id: d.id, ordinal, content: part, embedding: null, embed_model: 'hash-768', created_at: d.created_at });
  });
}

// ------------------------------------------------------------------ ai_runs (30 days)
const TASKS = [
  ['score', 'gemini-2.5-flash', 0.0003, 0.0009, 6],
  ['research', 'gemini-2.5-pro', 0.04, 0.12, 1.2],
  ['ideas', 'gemini-2.5-pro', 0.02, 0.06, 1],
  ['write', 'gemini-2.5-pro', 0.02, 0.06, 1.5],
  ['critic', 'gemini-2.5-flash', 0.002, 0.008, 1.5],
  ['check', 'gemini-2.5-flash', 0.001, 0.003, 1.5],
  ['classify_reply', 'gemini-2.5-flash', 0.0003, 0.001, 0.4],
  ['embed', 'gemini-embedding-001', 0.00005, 0.0002, 3],
];
const aiRuns = [];
for (let day = -29; day <= 0; day++) {
  const busy = day === -11 ? 4.2 : 0.4 + rnd() * 1.6; // one heavy research day near the cap
  const hoursToday = day === 0 ? ['07:05', '07:40', '09:10', '10:20'] : null;
  for (const [task, model, lo, hi, rate] of TASKS) {
    const n = Math.max(0, Math.round(rate * busy * (0.5 + rnd())));
    for (let k = 0; k < n; k++) {
      const hm = hoursToday ? hoursToday[k % hoursToday.length] : `${String(6 + Math.floor(rnd() * 15)).padStart(2, '0')}:${String(Math.floor(rnd() * 60)).padStart(2, '0')}`;
      const cost = lo + rnd() * (hi - lo);
      const inTok = Math.round(cost * 2.5e6 * (0.6 + rnd() * 0.4));
      aiRuns.push({
        id: 0, owner_id: OWNER, task, model, prompt_version: 'v1', input_tokens: inTok, output_tokens: Math.round(inTok * (0.1 + rnd() * 0.2)),
        cost_usd: Math.round(cost * 1e6) / 1e6, latency_ms: Math.round(400 + rnd() * (task === 'research' ? 9000 : 2500)), ok: true, error: null,
        score: task === 'critic' ? Math.round((3 + rnd() * 2) * 10) / 10 : null, meta: {}, created_at: ist(day, hm),
      });
    }
  }
}
// Scale the heavy day to just under the $1.00 cap, then log the refused call that would have crossed it.
{
  const heavy = aiRuns.filter((r) => r.created_at.slice(0, 10) === ist(-11, '12:00').slice(0, 10));
  const total = heavy.reduce((s, r) => s + r.cost_usd, 0);
  for (const r of heavy) r.cost_usd = Math.round((r.cost_usd * 0.968) / total * 1e6) / 1e6;
  aiRuns.push({ id: 0, owner_id: OWNER, task: 'ideas', model: 'gemini-2.5-pro', prompt_version: 'v1', input_tokens: 0, output_tokens: 0, cost_usd: 0, latency_ms: 0, ok: false, error: 'BudgetExceeded: would exceed $1.00 today', score: null, meta: {}, created_at: ist(-11, '19:40') });
}
aiRuns.sort((a, b) => a.created_at.localeCompare(b.created_at));
aiRuns.forEach((r, i) => { r.id = i + 1; });

// ------------------------------------------------------------------ bandit arms, settings, sources
const arms = [
  ['template:artifact_first', 4, 3], ['template:problem_first', 2, 3], ['template:short_direct', 3, 2], ['template:referral_ask', 1, 2],
  ['hook:domain_edge', 2, 3], ['hook:product_specific', 3, 1], ['hook:metric', 2, 2], ['hook:warm_intro', 1, 2], ['hook:open_source', 2, 2], ['hook:recent_launch', 2, 2],
];
const bandit_arms = arms.map(([arm, alpha, beta]) => ({ owner_id: OWNER, arm, alpha, beta, updated_at: ist(0, '06:00') }));
const settings = [{
  owner_id: OWNER, daily_send_cap: 12, quiet_hours: { start: '21:00', end: '08:00', tz: 'Asia/Kolkata' },
  scoring_weights: { ...W },
  preferences: {
    families: ['fde', 'aie', 'sol'], eligible: ['india_ok', 'global', 'apac'], max_yoe_required: 4, your_yoe: 2.3, min_score: 55,
    preferred_stages: ['seed', 'series_a', 'series_b'], domain_edge: ['logistics', 'supply chain', 'e-commerce', 'fintech', 'operations', 'ride-hailing'],
    must_be_remote_or_india: true, fresh_days: 14, salary_floor_inr_lpa: null, notice_period_days: 60,
  },
  updated_at: ist(-5, '20:00'),
}];
const sources = Object.entries(SOURCE_OF).map(([cid, [kind, token]], i) => ({
  id: i + 1, owner_id: OWNER, kind, token, company_name: companyById[cid].name, enabled: true, last_run_at: ist(0, '06:30'), last_status: 'ok',
}));

const dataset = {
  generated_at: GENERATED_AT,
  owner_id: OWNER,
  note: 'Synthetic sample for the JobPilot dashboard demo and self-test. All people, companies and links are fictional.',
  tables: { settings, sources, companies, jobs, matches, contacts, briefs, artifacts, outreach, messages, events, documents, chunks, ai_runs: aiRuns, bandit_arms },
};

// Sanity checks: the sample must cover every status the dashboard handles.
const need = {
  'jobs.status': [jobs, 'status', ['new', 'filtered_out', 'shortlisted', 'pursuing', 'skipped', 'applied', 'closed']],
  'jobs.eligibility': [jobs, 'eligibility', ['india_ok', 'global', 'apac', 'us_only', 'eu_only', 'onsite_other', 'unclear']],
  'jobs.family': [jobs, 'family', ['fde', 'aie', 'sol', 'mle', 'ds', 'other']],
  'artifacts.status': [artifacts, 'status', ['proposed', 'chosen', 'scaffolded', 'built', 'shared', 'dropped']],
  'outreach.status': [outreach, 'status', ['draft', 'approved', 'sent', 'skipped', 'failed', 'cancelled']],
  'messages.classification': [messages.filter((m) => m.direction === 'in'), 'classification', ['interested', 'not_now', 'referral', 'rejection', 'auto_reply', 'other']],
  'events.type': [events, 'type', ['found', 'filtered_out', 'scored', 'pursued', 'skipped', 'researched', 'ideas_proposed', 'artifact_chosen', 'artifact_built', 'drafted', 'approved', 'sent', 'followup_scheduled', 'replied', 'interview', 'offer', 'rejected', 'closed', 'note', 'error']],
  'documents.kind': [documents, 'kind', ['fact_sheet', 'resume', 'project', 'story', 'job_description', 'brief', 'company_page', 'note', 'email', 'study']],
};
for (const [name, [rows, col, values]] of Object.entries(need)) {
  const have = new Set(rows.map((r) => r[col]));
  const missing = values.filter((v) => !have.has(v));
  if (missing.length) throw new Error(`sample is missing ${name}: ${missing.join(', ')}`);
}
if (jobs.length !== 40) throw new Error(`expected 40 jobs, got ${jobs.length}`);

const out = fileURLToPath(new URL('../fixtures/demo.sample.json', import.meta.url));
mkdirSync(fileURLToPath(new URL('../fixtures/', import.meta.url)), { recursive: true });
writeFileSync(out, JSON.stringify(dataset, null, 1) + '\n');
const counts = Object.fromEntries(Object.entries(dataset.tables).map(([k, v]) => [k, v.length]));
console.log('wrote', out, JSON.stringify(counts));
