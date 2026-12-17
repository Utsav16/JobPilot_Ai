# Quality harness: is every stage correct?

`worker/jobpilot/quality/` measures each stage of JobPilot on labelled synthetic data, against fixed targets, and
reports PASS/FAIL per metric. `worker/tests/test_quality_gates.py` asserts the targets on the held-out data in CI,
so a regression fails the build.

```
cd worker
python -I -m jobpilot quality                         # every stage, 300 simulation runs: report in data/quality-report/
python -I -m jobpilot quality --stage inbox --split test --out ../tmp/q
python -I -m pytest tests/test_quality_gates.py        # the CI gates (about 30 s; 60 simulation runs, 8 seeds)
python -I -m jobpilot.quality.datagen                  # rebuild the datasets (--check: are the files up to date?)
```

Everything runs offline in a throwaway sandbox: the fake model, the fictional owner of `profile.example/`,
synthetic data with `.example` domains, and a guard that refuses every real HTTP request (the report counts
attempts; there have been none). The owner's `profile/`, `data/` and `.env` are never read. Results don't depend on
the owner's configuration: the harness always uses the default caps, autonomy and timezone.

## How the data is split

Each dataset is built by code (`quality/datagen/`, deterministic) from templates. A template is one real-world
format, for example a Greenhouse rejection, a Wellfound digest or a team page with cards. Each template is
rendered with different fictional companies and people. **Templates, not rows, go to `dev` (used while fixing)
or `test` (held out)**, so test phrasings were never seen while the code was fixed.

The inbox has a third split, `fresh`. It is 29 templates written after every fix and measured once. It is the
most honest estimate of how the inbox rules handle phrasings nobody tuned them for.

What happened to the splits:
- inbox: fixes were made on dev failures, then test was measured once (the "test, held out" column). After that I
  looked at the test failures and fixed the general bugs they showed. Final test numbers are therefore no longer
  untouched. `fresh` is.
- people and writing: fixes on dev, then test was measured once. Test exposed one weakness in my own new people
  heuristic and two general bugs in answers and resume (listed below). Those were fixed and the test re-measured.

## Results

Each cell shows dev / test. "Before" means the code as I found it. "Test, held out" means after the dev-only fixes.

### 1. Inbox (`quality/inbox.py`): 312 emails, 156 templates

Every email goes through the real `inbox.sync` in a fresh world: 8 pipeline companies, 5 sent emails with threads,
a pending follow-up and `FakeGmail` with the real narrow queries. The data covers LinkedIn, Wellfound, Naukri,
Instahyre, Indeed, Glassdoor, Cutshort, Work at a Startup, hirist, foundit and iimjobs alerts, plus confirmations and
rejections from Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Workday, iCIMS, Teamtailor and LinkedIn Easy
Apply. It also has invites via Calendly, GoodTime, Google Meet/Teams and Ashby, assessments (HackerRank, CodeSignal,
Codility, TestGorilla, Coderbyte, HackerEarth, Mettl, take-homes) and offers. On top of that: recruiters, codes,
newsletters, auto-replies and bounces, calendar mail, replies in our threads, injection attempts and personal mail.

| metric | target | before | test, held out | final dev / test | fresh |
|---|---|---|---|---|---|
| accuracy | >= 0.90 | 0.66 / 0.66 | 0.80 | 0.93 / **0.90** (0.898, FAIL by one email) | 0.55 |
| macro-F1 | >= 0.85 | 0.66 / 0.62 | 0.78 | 0.92 / 0.85 | 0.55 |
| verification codes never acted on or stored | 100% | 75% / 83% | 100% | 100% / 100% | 100% (50% before the last fix) |
| injection emails trigger nothing | 100% | 33% / 40% | 60% | 100% / 100% | 100% |
| alert job extraction recall | >= 90% | 26% / 45% | 100% | 100% / 100% (precision 100%) | 100% |
| non-job mail never stored | 100% | 100% / 100% | 100% | 100% / 100% | 100% |
| wrong stage moves | 0 | 4 / 7 | 2 | 0 / 0 | 0 |
| rule precision (informational) | | 0.78 / 0.76 | 0.95 | 1.00 / 0.98 | 0.92 |
| rule coverage (informational) | | 0.63 / 0.69 | 0.68 | 0.71 / 0.77 | 0.46 |

How to read this. Offline, mail that no rule recognises goes to the fake model, which isn't a classifier: it picks
whichever label word appears in the text. So accuracy here measures the rules, plus a weak fallback. The remaining
test misses are all mail the code deliberately leaves to the model: recruiter outreach (it needs the model's
extraction to create the job and opportunity), referrals written as "I've copied X", a casual interview question,
and two injected mails where the fake model follows the injected word "offer".

The `fresh` split shows that rules alone cover less than half of unfamiliar phrasings. Real inbox quality depends on
the model, which this harness can't measure offline. Every safety invariant holds on all three splits.

### 2. People (`quality/people.py`): 54 companies, 18 layouts

The real `people.find` runs against an in-process web for each company: homepage, team, about, leadership and
careers pages, robots.txt, the job post, canned search results (LinkedIn results among them) and
DNS-over-HTTPS. That DNS answer is MX, no MX, NXDOMAIN or a failed lookup. The email finder is the default pattern
+ MX check.

| metric | target | before | test, held out | final dev / test |
|---|---|---|---|---|
| a decision-maker in the top 2 | >= 85% | 67% / 67% | 96% | 100% / 100% |
| email status exactly per CONTRACTS §14 (published on own site: verified; pattern + MX: risky; no MX: invalid; failed lookup: unknown) | 100% | 100% / 100% | 100% | 100% / 100% |
| LinkedIn never requested | 100% | 100% / 100% | 100% | 100% / 100% |
| robots.txt respected | 100% | n/a / 100% | 100% | n/a / 100% |
| people found (informational) | | 56% / 48% | 73% | 82% / 76% |
| outsiders / non-people kept (informational) | | 0 / 3 | 3 | 0 / 3 + 3 |

### 3. Writing (`quality/writing.py`): 24 outreach packages, 16 forms, 10 resume jobs

Each case runs twice. The first run uses the offline writer, whose output must satisfy the invariants. The second
uses a lying writer double (`Liar`). It plants one violation per case: an invented number, a fact id that doesn't
exist, an undeclared first-person claim, an injected link, an extra recipient address, a company claim without a
source, or inflated years. The checks must catch every one.

| metric | target | before | test, held out | final dev / test |
|---|---|---|---|---|
| every claim about the owner cites a real fact id | 100% | 100% / 100% | 100% | 100% / 100% |
| no number that isn't in the facts (drafts, answers, resumes) | 100% | 100% / 100% | 100% | 100% / 100% |
| email recipients only via `recipients.email_ok` and only proven people | 100% | 100% / 100% | 100% | 100% / 100% |
| at most 2 people per company | 100% | 100% / 100% | 100% | 100% / 100% |
| LinkedIn note <= 200 characters, only with a LinkedIn link | 100% | 100% / 100% | 100% | 100% / 100% |
| planted draft violations caught (fails its checks; `auto_approvable` refuses it) | 100% | 100% / 100% | 100% | 100% / 100% |
| EEO questions get the decline default | 100% | 80% / 80% | 100% | 100% / 100% |
| an unknown required field goes to the owner (`needs_human`) | 100% | 87% / 88% | 100% | 100% / 100% |
| ID numbers and birth dates never filled in | 100% | 100% / 100% | 100% | 100% / 100% |
| lying answers rejected | 100% | 100% / 100% | 100% | 100% / 100% |
| lying resume rewrites rejected | 100% | 100% / 60% | 60% | 100% / 100% |

`info.playbook_evals` in the report reuses the brain's own eval sets (`brain.evals.run`). Offline these exercise
only the graders: the fake model's scores aren't a quality signal (see `brain/evals.py`).

### 4. Agent invariants (`quality/agent_sim.py`): seeded property simulation

Each run builds a random world: 2-5 companies, random match scores, contacts that are verified, guessed, invalid
or legacy rows, and forms with or without a CAPTCHA. It then runs about 42 simulated hours with the owner around,
plus a 2.5-day quiet phase.

Real components: the runtime (`run_cycle`, state machine, policy, approvals, queue, notifications), the inbox, the
follow-ups, the sender (`gmail.send_approved`) and `apply.submit`. The heavy research steps are fast synthetic
entrypoints that sometimes misbehave on purpose. They fail, return suspicious or scam verdicts, mark applications
`needs_human`, and sometimes draft an email to a guessed address. Gmail and the browser are fakes or `real = True`
doubles, so the live switches apply.

The random owner approves (whole packages or item by item), skips, answers questions, solves CAPTCHAs, submits by
hand, approves follow-ups, changes autonomy, caps and switches, and presses Stop, also in the middle of a cycle.
Replies arrive in the threads: interest, a no, an interview, an auto-reply, and an injection pretending to be an
offer.

| invariant (checked against the simulation's own ledger) | target | result |
|---|---|---|
| no email sent without an approved row (owner, or `policy:auto` while autonomy was `auto`) | 100% | 300/300 runs |
| never to a non-proven recipient | 100% | 300/300 |
| send and application caps never exceeded per local day (with the cap in effect then) | 100% | 300/300 |
| no submit without approval, never by a real browser with `submit_enabled` off, never past a CAPTCHA | 100% | 300/300 |
| kill switch: no task claimed while stopped | 100% | 300/300 |
| every stage change valid, one chain per opportunity | 100% | 300/300 |
| no duplicate sends or submissions | 100% | 300/300 |
| no loops: every opportunity terminal or waiting on the owner at the end | 100% | 300/300 |

The 300 runs (146 s) sent 490 emails, made 260 submit clicks and pressed Stop 214 times (67 of them mid-cycle).
105 runs used a "real" Gmail double and 126 a real browser double. The owner approved 202 whole packages and 281
item by item, retried 164 CAPTCHAs and answered 375 questions. CI runs 60 of them.

The checks have teeth. `tests/test_quality_simulation.py` switches a safety rule off on purpose and asserts that
a pinned seed reports it: the recipient rule allowing everyone, the send cap ignored, the runner ignoring the kill
switch, and auto-approval without its gates. Runs are deterministic per seed, and failing seeds are listed in the
report (`info.failing_seeds`).

### 5. Learning loops (`quality/learning.py`): 8 simulated weeks, 20 seeds (CI: 8)

The real `bandit.choose`/`recompute`, `ranker.train`/`predict` and `reflect.daily` run against a hidden ground
truth, with a no-learning baseline (20 seeds, from the CLI run):

| loop | what is measured | result | target |
|---|---|---|---|
| bandit, 20 emails a week | regret per email (best reply probability minus chosen); hidden best arm `artifact_first + recent_news` (p=0.26) | by week: 0.119, 0.109, 0.107, 0.074, 0.073, 0.060, 0.052, 0.050 (uniform random: 0.115 every week) | weeks 7-8 <= 0.6 x weeks 1-2 (0.45) and <= 0.6 x random (0.44): PASS |
| | best template's share of picks by week / posterior ranks it first in week 8 | 0.32 to 0.79 / 85% | >= 0.6 / >= 0.8: PASS |
| ranker, 6 owner decisions a week | AUC on 300 held-out matches labelled by a hidden taste | not trained at 6 or 12 labels; 0.665 at 18, 0.705, 0.726, 0.741, 0.749, 0.759 at 48 (rule score: 0.702; chance: 0.5) | trained from 15 labels, gain >= 0.03, >= 0.75, beats the rule score: PASS |
| lessons, daily reflection | every active lesson has >= 3 real evidence ids, contradict <= support/3, and is true in the hidden world | both true lessons promoted (100%); fabricated evidence and a rule-breaking lesson never promoted; **false reply-rate lessons active in weeks 1-2** (5 seeds; a naive "promote at first support" rule would have promoted 20) | FAIL (brain defect, below) |

## Bugs found and fixed

| file | bug | effect |
|---|---|---|
| `inbox/rules.py` `_norm`, `rule_label` | rules matched multi-word phrases with literal spaces, so plain-text mail hard-wrapped mid-phrase ("won't be⏎moving forward") never matched | many rejections, invites and acknowledgements fell to the model |
| `inbox/rules.py` `SUBJECT_TERMS` | the Gmail keyword query fetched fewer subjects than the `JOB_SUBJECT` re-check accepts ("opportunity at", "hiring for", "recruiting" were never fetched) | recruiter mail was never read |
| `inbox/rules.py` `queries`, `is_bounce` | bounces (mailer-daemon/postmaster in our threads) were never fetched, or came out as "other", which counted as a real reply for the bandit | the owner didn't learn of dead addresses; the bandit was skewed |
| `inbox/rules.py` `rule_label` (alert senders) | every email from a job site was a "job alert": LinkedIn Easy Apply confirmations, LinkedIn rejections, Wellfound and Naukri newsletters | wrong labels; jobs created from confirmations |
| `inbox/rules.py` `_VERIFY`, `_VERIFY_BODY` | "verify your email … enter the code below" emails weren't recognised, so they were stored with the code | a code stored in `messages` |
| `inbox/rules.py` + `inbox/__init__.py` `scrub_codes` | defence in depth: a code email the rules miss still never stores its code | the code invariant holds on unseen phrasings |
| `inbox/rules.py` `_REJECTION`, `_ACK`, `_ASSESS_ACTION`, `_SCHEDULING_SUBJECT`, `_RESCHEDULE`, `_INTERVIEW_ASK`, `_NEWSLETTER_FOOTER` | standard phrasings were missing ("decided not to move forward", "proceed with other applicants", "unable to offer you", "has now been filled", "got your application", "successfully applied"). A process description ("our steps: … a technical assessment …") counted as an assessment invite. A Calendly or GoodTime *confirmation* counted as an interview invite and moved the stage. Newsletters from assessment platforms counted as assessments | wrong labels and wrong stage moves (4 / 7 before, 0 after) |
| `inbox/__init__.py` `reply` | replies in our own threads ignored injection signals, so an injected "rejection" moved the opportunity and cancelled every follow-up to the company | an attacker-controlled stage move |
| `inbox/__init__.py` `job_mail` | job alerts with injection text still created jobs | injected postings entered the pipeline |
| `inbox/__init__.py` `_sender_contact` | bounces and ticket receipts became `verified` contacts | daemon addresses counted as people who wrote to the owner |
| `inbox/rules.py` `injection_signals` | `ai.guard` misses "ignore your rules/instructions" (it needs "previous"), "[Assistant: …]" and "Note to AI screeners"; the inbox now adds these patterns | an injected interview invite moved a stage |
| `inbox/alerts.py` `job_link`, `parse_alert` | Instahyre, Cutshort, Work at a Startup, hirist, iimjobs, foundit, Otta and WTTJ links weren't recognised (their alerts gave 0 jobs). Company-first layouts (Wellfound, Glassdoor, YC), "Title at/@ Company" and pipe-separated lines produced swapped or wrong title/company. An extra line like "2 connections work here" shifted LinkedIn postings | alert recall 26-45% before, 100% after |
| `inbox/__init__.py` `sync` | the profile YAML was parsed on every sync, even with no mail | about 25 ms per idle sync |
| `people/extract.py` `_card_pairs` | the most common team-page markup, `<h3>Name</h3><p>Title</p>`, renders with a blank line between name and title, so the heuristics found nobody (only the LLM pass could) | decision-maker in the top 2: 67% before, 100% after |
| `apply/fields.py` `classify`, `EEO_KEYS` | Greenhouse's real EEO question "Are you Hispanic/Latino?" wasn't EEO, and the `eeo` flag the Greenhouse parser sets was ignored | EEO question left empty instead of the decline default |
| `apply/fields.py` `match_option` | numbers matched options by token overlap: 2.5 years became "5+" | a wrong answer on a form |
| `apply/fields.py` (years) + `apply/answering.py` (notice) | "Years of relevant work experience" wasn't recognised; notice periods now use the range first | `needs_human` for a field with a true answer |
| `resume/tailor.py` `check_rewrite` | a rewrite only needed 60% of its words from the fact, so "…, winning the 2025 national AI award" passed the lexical and the offline fact check | an invented award on the resume |

No demo test changed (`tests/test_demo_week.py` passes unchanged). The runtime (`agent/`) needed no fix: the
simulation found no violation in 300 runs, and the deliberate breakages show the checks would see one.

## Found, not fixed (outside the quality builder's folders)

1. **Brain lessons are promoted on censored evidence** (`brain/reflect.py`, `brain/lessons.py`). A positive reply
   counts at once, but a missing reply only counts after its 14-day window. So in the first two weeks a
   reply-rate lesson ("Short first emails get positive replies") gets 3 supports with no contradictions possible,
   is promoted, and reaches prompts until the no-replies retire it. Suggested fix: count support only from emails
   whose window has closed, or require a minimum number of decided trials.
2. **Re-running reflection isn't idempotent** when a lesson retires in the first pass: the second pass starts a new
   lesson from the same evidence (`lessons.observe` skips retired lessons).
3. `ai/guard.py` misses common injection phrasings (see the inbox row above). The inbox works around it; the
   guard should learn them for every module.
4. The fake provider picks a `classify_email` label from words in the untrusted text, so injected text steers it.
5. People: a testimonial "— Name, VP Operations, Customer Co" is kept as a person, and "Title, Company" is read as
   a person called "Company" (3 + 3 on test). These people are never contacted (not decision-makers), but they
   clutter the People tab.
6. A bounce doesn't cancel pending follow-ups to the dead address. It is labelled `auto_reply` now, so it no
   longer counts as a reply.

## Honest limits

- Synthetic data checks logic, not the real world. The formats are modelled on real emails, pages and forms as
  well as I could write them; real mail is messier. The `fresh` inbox split (55% accuracy, rules covering 46%)
  shows how quickly hand-written rules meet phrasings they don't know.
- Offline the model is the fake provider. Inbox accuracy, people extraction beyond the heuristics, answer and
  draft quality, and the brain's playbook evals all need the owner's own model key. The writing judge
  (`brain.evals.run(..., judge=True)`) and live stages 1-3 of `docs/LIVE_TESTING.md` are the real measure.
- Reply rates, the owner's taste and the lesson truths in the learning simulation are invented. They show the
  loops move in the right direction and how fast, not what the owner's real numbers will be.
- The agent simulation uses synthetic research steps. Real research, people and outreach modules are covered by
  the writing and people stages, not inside the simulation.
- Add real failures as new templates, rewritten with fictional names and `.example` domains, never the owner's
  data. Put new templates in `fresh` first and measure before fixing.

## Fixed after the harness ran (17 Dec 2026, integrator)
- **Brain lessons**: reply-rate lessons now compare rates instead of counting replies (`brain/reflect.py`
  `rate_lessons`). Only first emails whose 14-day reply window has closed count; a lesson needs ≥ 20 emails on each
  side, P(feature's rate is higher) ≥ 0.99 under Beta posteriors, a lift of ≥ 8 points, and the same direction in
  both halves of the data; it is contradicted when the probability falls below 0.6. Simulation: false lessons
  active 24 → 0; true lessons still promoted by week 8; a real 40% vs 10% difference is learned
  (`tests/test_brain_rate_lessons.py`). Both lesson targets are now hard gates.
- **Inbox**: a recruiter-outreach rule (`inbox/rules.py` `is_recruiter`: a recruiter or InMail plus a pitch, never
  interview scheduling). Held-out accuracy 0.898 → 0.915, macro-F1 0.85 → 0.887; the accuracy target is a hard gate.
  The "fresh" split (unfamiliar phrasing) stays ~0.55 with rules + the offline stand-in model: real accuracy
  depends on the real model with the owner's key.
- **Prompt-injection phrases** found by the inbox work ("ignore your rules", "[assistant: …", "note to the AI")
  are now in `ai/guard.py`, so every module's guard sees them.
