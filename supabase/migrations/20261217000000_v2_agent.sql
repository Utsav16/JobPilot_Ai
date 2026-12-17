-- JobPilot v2: the always-on agent.
-- Adds: opportunity state machine, job verification (real / scam / ghost), people with verified emails,
-- resume versions, applications (form auto-fill), a task queue, agent runs, the "brain" (lessons, playbooks,
-- eval runs) and notifications (Telegram / email / dashboard approvals).

-- ------------------------------------------------------------------ settings: autonomy, kill switch, caps
alter table public.settings
  add column autonomy      text not null default 'approve_package'
                           check (autonomy in ('approve_each','approve_package','auto')),
  add column agent_enabled boolean not null default true,          -- kill switch: false stops every runner
  add column caps          jsonb not null default '{}';            -- {"send_enabled":false,"send_to_self":true,"submit_enabled":false,"applications_per_day":8,"max_llm_cost_usd_per_day":1.0,…} (keys as in config.py Caps/LiveConfig; the send cap stays daily_send_cap)

-- ------------------------------------------------------------------ people (founders, hiring managers, recruiters)
alter table public.contacts
  add column title            text,
  add column is_founder       boolean not null default false,
  add column email_status     text not null default 'unknown'
                              check (email_status in ('verified','risky','invalid','unknown')),
  add column email_confidence numeric,
  add column email_source     text,                                 -- 'team_page','hunter','pattern+mx','reply','connections_csv',…
  add column profile_urls     jsonb not null default '[]',          -- public pages about the person (never scraped from LinkedIn)
  add column evidence         jsonb not null default '[]';          -- [{"url","note"}] why we believe the role/email

-- ------------------------------------------------------------------ inbox v2: every job-related email is classified
alter table public.messages
  drop constraint if exists messages_classification_check,
  add constraint messages_classification_check
      check (classification in ('interested','not_now','referral','rejection','auto_reply','other',
                                'interview_invite','assessment','offer','recruiter','application_ack','job_alert',
                                'scheduling','verification_code','newsletter')),
  add column job_id          bigint references public.jobs (id) on delete set null,
  add column extracted       jsonb not null default '{}';   -- {"interview_at","links":[],"jobs":[{"title","company","url"}],"next_step"}

-- ------------------------------------------------------------------ opportunities: one per job the agent works on
create table public.opportunities (
  id                bigint generated always as identity primary key,
  owner_id          uuid not null default auth.uid() references auth.users (id) on delete cascade,
  job_id            bigint not null references public.jobs (id) on delete cascade,
  company_id        bigint references public.companies (id) on delete cascade,
  stage             text not null default 'discovered'
                    check (stage in ('discovered','verified','qualified','researched','people_found','prepared',
                                     'awaiting_approval','applied','outreach_sent','following_up','interviewing',
                                     'offer','rejected','closed','blocked')),
  stage_updated_at  timestamptz not null default now(),
  priority          numeric not null default 0,
  next_action       text,
  next_action_at    timestamptz,
  blocked_reason    text,
  autonomy          text not null default 'approve_package'
                    check (autonomy in ('approve_each','approve_package','auto')),
  package           jsonb not null default '{}',   -- {"resume_version_id","application_id","outreach_ids":[],"artifact_id"}
  approved_at       timestamptz,
  closed_reason     text,
  created_at        timestamptz not null default now(),
  updated_at        timestamptz not null default now(),
  unique (owner_id, job_id)
);
create index opportunities_owner_stage_idx on public.opportunities (owner_id, stage, priority desc);

-- ------------------------------------------------------------------ verification: is the job real?
create table public.verifications (
  id          bigint generated always as identity primary key,
  owner_id    uuid not null default auth.uid() references auth.users (id) on delete cascade,
  job_id      bigint not null references public.jobs (id) on delete cascade,
  company_id  bigint references public.companies (id) on delete cascade,
  verdict     text not null check (verdict in ('verified','suspicious','scam','unknown')),
  score       numeric not null,                     -- 0..1 trust
  signals     jsonb not null default '[]',          -- [{"signal","value","weight","evidence_url"}]
  checked_at  timestamptz not null default now(),
  unique (owner_id, job_id)
);

-- ------------------------------------------------------------------ resume versions (the resume studio)
create table public.resume_versions (
  id           bigint generated always as identity primary key,
  owner_id     uuid not null default auth.uid() references auth.users (id) on delete cascade,
  job_id       bigint references public.jobs (id) on delete set null,
  family       text,
  version      text not null,
  html_path    text,
  pdf_path     text,
  storage_path text,                                -- files bucket path when uploaded
  fact_ids     jsonb not null default '[]',
  changes      jsonb not null default '[]',         -- what changed vs the base resume, in plain words
  checks       jsonb not null default '{}',
  status       text not null default 'draft' check (status in ('draft','approved','rejected')),
  created_at   timestamptz not null default now(),
  unique (owner_id, version)
);

-- ------------------------------------------------------------------ applications (form auto-fill)
create table public.applications (
  id                 bigint generated always as identity primary key,
  owner_id           uuid not null default auth.uid() references auth.users (id) on delete cascade,
  job_id             bigint not null references public.jobs (id) on delete cascade,
  opportunity_id     bigint references public.opportunities (id) on delete cascade,
  ats                text not null check (ats in ('greenhouse','lever','ashby','workable','smartrecruiters','other')),
  form_url           text not null,
  fields             jsonb not null default '[]',   -- [{"label","name","type","required","answer","fact_ids","source"}]
  resume_version_id  bigint references public.resume_versions (id) on delete set null,
  cover_letter       text,
  checks             jsonb not null default '{}',
  status             text not null default 'prepared'
                     check (status in ('prepared','approved','submitting','submitted','needs_human','failed','withdrawn')),
  screenshot_path    text,
  submitted_at       timestamptz,
  confirmation       text,
  error              text,
  created_at         timestamptz not null default now(),
  updated_at         timestamptz not null default now(),
  unique (owner_id, job_id)
);

-- ------------------------------------------------------------------ task queue (the 24/7 runtime)
create table public.tasks (
  id              bigint generated always as identity primary key,
  owner_id        uuid not null default auth.uid() references auth.users (id) on delete cascade,
  type            text not null check (type in ('collect','screen','verify','qualify','research','find_people','prepare',
                                                'apply','send','inbox','followups','reflect','sprint','notify','report')),
  opportunity_id  bigint references public.opportunities (id) on delete cascade,
  payload         jsonb not null default '{}',
  status          text not null default 'queued' check (status in ('queued','running','done','failed','blocked','cancelled')),
  priority        int not null default 50,
  run_after       timestamptz not null default now(),
  attempts        int not null default 0,
  max_attempts    int not null default 3,
  locked_by       text,
  locked_at       timestamptz,
  result          jsonb,
  error           text,
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now()
);
create index tasks_ready_idx on public.tasks (owner_id, status, run_after, priority desc);

create table public.agent_runs (
  id           bigint generated always as identity primary key,
  owner_id     uuid not null default auth.uid() references auth.users (id) on delete cascade,
  kind         text not null check (kind in ('cycle','reflection','sprint','heartbeat')),
  runner       text,                                 -- 'worker' | 'claude-code' | 'github-actions'
  started_at   timestamptz not null default now(),
  finished_at  timestamptz,
  ok           boolean,
  summary      text,
  stats        jsonb not null default '{}',
  error        text
);
create index agent_runs_owner_started_idx on public.agent_runs (owner_id, started_at desc);

-- ------------------------------------------------------------------ the brain
create table public.brain_lessons (
  id          bigint generated always as identity primary key,
  owner_id    uuid not null default auth.uid() references auth.users (id) on delete cascade,
  text        text not null,
  scope       text not null default 'global',       -- 'global' | 'skill:<playbook>' | 'segment:<label>'
  evidence    jsonb not null default '[]',
  support     int not null default 1,
  contradict  int not null default 0,
  status      text not null default 'proposed' check (status in ('proposed','active','retired')),
  source      text not null default 'reflection' check (source in ('reflection','sprint','owner')),
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now()
);

create table public.playbooks (
  id              bigint generated always as identity primary key,
  owner_id        uuid not null default auth.uid() references auth.users (id) on delete cascade,
  name            text not null,                     -- 'research','find_people','verify_job','write_email','application_answers','artifact_pitch'
  version         int not null,
  content         text not null,                     -- markdown the agent follows; can never override brain/constitution.md
  status          text not null default 'candidate' check (status in ('candidate','active','retired')),
  eval_score      numeric,
  eval_n          int,
  parent_version  int,
  changelog       text,
  created_at      timestamptz not null default now(),
  unique (owner_id, name, version)
);

create table public.eval_runs (
  id          bigint generated always as identity primary key,
  owner_id    uuid not null default auth.uid() references auth.users (id) on delete cascade,
  playbook    text not null,
  version     int not null,
  eval_set    text not null,
  score       numeric not null,
  n           int not null,
  details     jsonb not null default '{}',
  created_at  timestamptz not null default now()
);

-- ------------------------------------------------------------------ notifications / approvals from the phone
create table public.notifications (
  id              bigint generated always as identity primary key,
  owner_id        uuid not null default auth.uid() references auth.users (id) on delete cascade,
  channel         text not null check (channel in ('telegram','email','dashboard')),
  type            text not null check (type in ('approval_request','alert','digest')),
  opportunity_id  bigint references public.opportunities (id) on delete cascade,
  payload         jsonb not null default '{}',
  status          text not null default 'pending' check (status in ('pending','sent','answered','expired','failed')),
  external_id     text,
  response        text check (response in ('approve','skip','edit','stop')),
  responded_at    timestamptz,
  created_at      timestamptz not null default now()
);

-- ------------------------------------------------------------------ triggers
create trigger opportunities_updated before update on public.opportunities for each row execute function public.set_updated_at();
create trigger applications_updated  before update on public.applications  for each row execute function public.set_updated_at();
create trigger tasks_updated         before update on public.tasks         for each row execute function public.set_updated_at();
create trigger brain_lessons_updated before update on public.brain_lessons for each row execute function public.set_updated_at();

-- ------------------------------------------------------------------ row-level security (owner only)
do $$
declare t text;
begin
  foreach t in array array['opportunities','verifications','resume_versions','applications','tasks','agent_runs',
                           'brain_lessons','playbooks','eval_runs','notifications'] loop
    execute format('alter table public.%I enable row level security', t);
    execute format('create policy %I on public.%I for all to authenticated using (owner_id = auth.uid()) with check (owner_id = auth.uid())',
                   t || '_owner_all', t);
  end loop;
end $$;

-- The dashboard may approve or withdraw an application; only the agent (service role) submits.
create or replace function public.guard_application_update() returns trigger language plpgsql as $$
begin
  if auth.role() = 'authenticated' and new.status is distinct from old.status
     and new.status in ('submitting','submitted','failed','needs_human') then
    raise exception 'status % can only be set by the agent', new.status;
  end if;
  return new;
end $$;
create trigger applications_guard before update on public.applications for each row execute function public.guard_application_update();

-- The dashboard may move an opportunity only to owner decisions; the agent moves everything else.
create or replace function public.guard_opportunity_update() returns trigger language plpgsql as $$
begin
  if auth.role() = 'authenticated' and new.stage is distinct from old.stage
     and new.stage not in ('interviewing','offer','rejected','closed','blocked') then
    raise exception 'stage % is set by the agent; approve the package instead', new.stage;
  end if;
  return new;
end $$;
create trigger opportunities_guard before update on public.opportunities for each row execute function public.guard_opportunity_update();

-- ------------------------------------------------------------------ realtime
alter publication supabase_realtime add table public.opportunities, public.applications, public.tasks,
  public.agent_runs, public.notifications, public.brain_lessons, public.verifications, public.resume_versions,
  public.contacts;
