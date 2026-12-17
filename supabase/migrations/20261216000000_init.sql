-- JobPilot schema (Supabase / Postgres 15+).
-- Single-user by design: every row has owner_id; row-level security lets a signed-in user see only their own rows.
-- The worker and Edge Functions use the service-role key (bypasses RLS) and always write owner_id explicitly.

create extension if not exists vector;

-- ------------------------------------------------------------------ helpers
create or replace function public.set_updated_at() returns trigger language plpgsql as $$
begin
  new.updated_at = now();
  return new;
end $$;

-- ------------------------------------------------------------------ settings
create table public.settings (
  owner_id        uuid primary key default auth.uid() references auth.users (id) on delete cascade,
  daily_send_cap  int  not null default 12 check (daily_send_cap between 0 and 50),
  quiet_hours     jsonb not null default '{"start": "21:00", "end": "08:00", "tz": "Asia/Kolkata"}',
  scoring_weights jsonb not null default '{}',
  preferences     jsonb not null default '{}',   -- roles, countries, remote, salary floor, notice period …
  updated_at      timestamptz not null default now()
);

-- ------------------------------------------------------------------ sources & jobs
create table public.sources (
  id           bigint generated always as identity primary key,
  owner_id     uuid not null default auth.uid() references auth.users (id) on delete cascade,
  kind         text not null check (kind in ('greenhouse','lever','ashby','workable','smartrecruiters','hn','remoteok','remotive','email_alert','manual')),
  token        text not null default '',
  company_name text,
  enabled      boolean not null default true,
  last_run_at  timestamptz,
  last_status  text,
  unique (owner_id, kind, token)
);

create table public.companies (
  id            bigint generated always as identity primary key,
  owner_id      uuid not null default auth.uid() references auth.users (id) on delete cascade,
  name          text not null,
  domain        text,
  website       text,
  stage         text check (stage in ('pre_seed','seed','series_a','series_b','series_c','growth','public','unknown')),
  funding       jsonb not null default '{}',
  size_hint     text,
  hq            text,
  remote_policy text,
  domain_tags   text[] not null default '{}',     -- e.g. {logistics, fintech, devtools}
  notes         text,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now(),
  unique (owner_id, name)
);

create table public.jobs (
  id                 bigint generated always as identity primary key,
  owner_id           uuid not null default auth.uid() references auth.users (id) on delete cascade,
  source_kind        text not null,
  source_token       text not null default '',
  external_id        text not null,
  company_id         bigint references public.companies (id) on delete set null,
  company_name       text not null,
  title              text not null,
  url                text not null,
  location_text      text,
  remote_flag        boolean,
  posted_at          timestamptz,
  first_seen_at      timestamptz not null default now(),
  last_seen_at       timestamptz not null default now(),
  description        text,
  yoe_min            numeric,
  family             text check (family in ('fde','aie','sol','mle','ds','other')),
  comp               jsonb,
  eligibility        text not null default 'unclear'
                     check (eligibility in ('india_ok','global','apac','us_only','eu_only','onsite_other','unclear')),
  eligibility_reason text,
  status             text not null default 'new'
                     check (status in ('new','filtered_out','shortlisted','pursuing','skipped','applied','closed')),
  content_hash       text,
  unique (owner_id, source_kind, external_id)
);
create index jobs_owner_status_idx on public.jobs (owner_id, status);
create index jobs_company_idx on public.jobs (company_id);

create table public.matches (
  job_id      bigint primary key references public.jobs (id) on delete cascade,
  owner_id    uuid not null default auth.uid() references auth.users (id) on delete cascade,
  score       numeric not null,                 -- 0–100, rules + model
  components  jsonb not null default '{}',      -- {"eligibility":1,"yoe":0.8,"skills":0.6,…}
  reasons     jsonb not null default '[]',      -- ["evals + text-to-SQL match", …]
  model_score numeric,                          -- learned ranker probability (0–1)
  decided     text check (decided in ('pursue','skip')),
  decided_at  timestamptz,
  created_at  timestamptz not null default now()
);
create index matches_owner_score_idx on public.matches (owner_id, score desc);

-- ------------------------------------------------------------------ people, research, artifacts
create table public.contacts (
  id            bigint generated always as identity primary key,
  owner_id      uuid not null default auth.uid() references auth.users (id) on delete cascade,
  company_id    bigint references public.companies (id) on delete cascade,
  name          text,
  role          text,
  email         text,
  linkedin_url  text,
  source        text,              -- 'team_page' | 'connections_csv' | 'reply' | 'manual' …
  warm_path     text,              -- e.g. 'direct connection' | 'CMRIT alumni' | 'ex-colleague'
  notes         text,
  created_at    timestamptz not null default now(),
  unique (owner_id, company_id, email)
);

create table public.briefs (
  id          bigint generated always as identity primary key,
  owner_id    uuid not null default auth.uid() references auth.users (id) on delete cascade,
  company_id  bigint not null references public.companies (id) on delete cascade,
  job_id      bigint references public.jobs (id) on delete set null,
  summary     text not null,
  product     text,
  recent      jsonb not null default '[]',   -- [{"title","url","date"}]
  problems    jsonb not null default '[]',   -- likely problems this role would solve
  team        jsonb not null default '[]',
  fit         jsonb not null default '[]',   -- why you fit, each item tied to a fact id
  sources     jsonb not null default '[]',   -- every URL the brief used
  model       text,
  created_at  timestamptz not null default now()
);

create table public.artifacts (
  id            bigint generated always as identity primary key,
  owner_id      uuid not null default auth.uid() references auth.users (id) on delete cascade,
  company_id    bigint not null references public.companies (id) on delete cascade,
  job_id        bigint references public.jobs (id) on delete set null,
  title         text not null,
  idea          text not null,
  why           text,
  effort_hours  numeric,
  status        text not null default 'proposed' check (status in ('proposed','chosen','scaffolded','built','shared','dropped')),
  repo_url      text,
  demo_url      text,
  notes         text,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now()
);

-- ------------------------------------------------------------------ outreach & inbox
create table public.outreach (
  id                bigint generated always as identity primary key,
  owner_id          uuid not null default auth.uid() references auth.users (id) on delete cascade,
  company_id        bigint references public.companies (id) on delete cascade,
  job_id            bigint references public.jobs (id) on delete set null,
  contact_id        bigint references public.contacts (id) on delete set null,
  artifact_id       bigint references public.artifacts (id) on delete set null,
  channel           text not null check (channel in ('email','referral','application','linkedin_manual')),
  kind              text not null check (kind in ('initial','followup1','followup2','reply','thankyou','closeout')),
  to_email          text,
  subject           text,
  body              text not null,
  resume_version    text,
  template_id       text,
  hook              text,
  checks            jsonb not null default '{}',   -- {"facts":{"ok":true,"unsupported":[]},"rubric":{"score":4.5,…}}
  status            text not null default 'draft' check (status in ('draft','approved','sent','skipped','failed','cancelled')),
  scheduled_for     timestamptz,
  sent_at           timestamptz,
  gmail_message_id  text,
  gmail_thread_id   text,
  error             text,
  created_at        timestamptz not null default now(),
  updated_at        timestamptz not null default now()
);
create index outreach_owner_status_idx on public.outreach (owner_id, status);

create table public.messages (
  id                bigint generated always as identity primary key,
  owner_id          uuid not null default auth.uid() references auth.users (id) on delete cascade,
  outreach_id       bigint references public.outreach (id) on delete set null,
  company_id        bigint references public.companies (id) on delete set null,
  contact_id        bigint references public.contacts (id) on delete set null,
  direction         text not null check (direction in ('in','out')),
  gmail_message_id  text,
  gmail_thread_id   text,
  from_addr         text,
  to_addr           text,
  subject           text,
  snippet           text,
  body              text,
  received_at       timestamptz,
  classification    text check (classification in ('interested','not_now','referral','rejection','auto_reply','other')),
  handled           boolean not null default false,
  created_at        timestamptz not null default now(),
  unique (owner_id, gmail_message_id)
);

create table public.events (
  id          bigint generated always as identity primary key,
  owner_id    uuid not null default auth.uid() references auth.users (id) on delete cascade,
  company_id  bigint references public.companies (id) on delete cascade,
  job_id      bigint references public.jobs (id) on delete set null,
  type        text not null,        -- 'found','scored','researched','artifact_chosen','sent','replied','interview','offer','closed','note',…
  payload     jsonb not null default '{}',
  created_at  timestamptz not null default now()
);
create index events_owner_created_idx on public.events (owner_id, created_at desc);

-- ------------------------------------------------------------------ RAG
create table public.documents (
  id          bigint generated always as identity primary key,
  owner_id    uuid not null default auth.uid() references auth.users (id) on delete cascade,
  kind        text not null check (kind in ('fact_sheet','resume','project','story','job_description','brief','company_page','note','email','study')),
  title       text not null,
  source_url  text,
  company_id  bigint references public.companies (id) on delete cascade,
  content     text not null,
  meta        jsonb not null default '{}',
  content_hash text,
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now(),
  unique (owner_id, kind, title)
);

create table public.chunks (
  id           bigint generated always as identity primary key,
  owner_id     uuid not null default auth.uid() references auth.users (id) on delete cascade,
  document_id  bigint not null references public.documents (id) on delete cascade,
  ordinal      int not null,
  content      text not null,
  embedding    vector(768),
  embed_model  text,
  tsv          tsvector generated always as (to_tsvector('english', content)) stored,
  created_at   timestamptz not null default now(),
  unique (document_id, ordinal)
);
create index chunks_embedding_idx on public.chunks using hnsw (embedding vector_cosine_ops);
create index chunks_tsv_idx on public.chunks using gin (tsv);

-- Hybrid search: vector similarity + full-text, merged with reciprocal rank fusion (k = 60).
create or replace function public.match_chunks(
  query_embedding vector(768),
  query_text      text,
  match_count     int default 8,
  filter_kinds    text[] default null,
  filter_company  bigint default null,
  p_owner         uuid default auth.uid()
) returns table (chunk_id bigint, document_id bigint, kind text, title text, content text, score double precision)
language sql stable as $$
  with base as (
    select c.id, c.document_id, d.kind, d.title, c.content, c.embedding, c.tsv
    from public.chunks c join public.documents d on d.id = c.document_id
    where c.owner_id = p_owner
      and (filter_kinds is null or d.kind = any (filter_kinds))
      and (filter_company is null or d.company_id = filter_company)
  ),
  v as (select id, row_number() over (order by embedding <=> query_embedding) as r
        from base where embedding is not null order by embedding <=> query_embedding limit 50),
  t as (select id, row_number() over (order by ts_rank(tsv, websearch_to_tsquery('english', query_text)) desc) as r
        from base where tsv @@ websearch_to_tsquery('english', query_text) limit 50)
  select b.id, b.document_id, b.kind, b.title, b.content,
         coalesce(1.0 / (60 + v.r), 0) + coalesce(1.0 / (60 + t.r), 0) as score
  from base b left join v on v.id = b.id left join t on t.id = b.id
  where v.id is not null or t.id is not null
  order by score desc
  limit match_count
$$;

-- ------------------------------------------------------------------ AI runs (evals, cost) & learning
create table public.ai_runs (
  id              bigint generated always as identity primary key,
  owner_id        uuid not null default auth.uid() references auth.users (id) on delete cascade,
  task            text not null,         -- 'score','research','ideas','write','critic','check','classify_reply','embed',…
  model           text not null,
  prompt_version  text,
  input_tokens    int,
  output_tokens   int,
  cost_usd        numeric,
  latency_ms      int,
  ok              boolean not null default true,
  error           text,
  score           numeric,               -- e.g. critic rubric score
  meta            jsonb not null default '{}',
  created_at      timestamptz not null default now()
);
create index ai_runs_owner_created_idx on public.ai_runs (owner_id, created_at desc);

create table public.bandit_arms (
  owner_id   uuid not null default auth.uid() references auth.users (id) on delete cascade,
  arm        text not null,              -- e.g. 'template:artifact_first' | 'hook:product_specific'
  alpha      numeric not null default 1,  -- successes + 1 (reply)
  beta       numeric not null default 1,  -- failures + 1 (no reply after 14 days)
  updated_at timestamptz not null default now(),
  primary key (owner_id, arm)
);

-- ------------------------------------------------------------------ triggers
create trigger companies_updated before update on public.companies for each row execute function public.set_updated_at();
create trigger artifacts_updated before update on public.artifacts for each row execute function public.set_updated_at();
create trigger outreach_updated  before update on public.outreach  for each row execute function public.set_updated_at();
create trigger documents_updated before update on public.documents for each row execute function public.set_updated_at();
create trigger settings_updated  before update on public.settings  for each row execute function public.set_updated_at();

-- ------------------------------------------------------------------ row-level security (owner only)
do $$
declare t text;
begin
  foreach t in array array['settings','sources','companies','jobs','matches','contacts','briefs','artifacts',
                           'outreach','messages','events','documents','chunks','ai_runs','bandit_arms'] loop
    execute format('alter table public.%I enable row level security', t);
    execute format('create policy %I on public.%I for all to authenticated using (owner_id = auth.uid()) with check (owner_id = auth.uid())',
                   t || '_owner_all', t);
  end loop;
end $$;

-- The dashboard may only move outreach through safe states; sending happens in the send-approved Edge Function.
create or replace function public.guard_outreach_update() returns trigger language plpgsql as $$
begin
  if auth.role() = 'authenticated' then
    if new.status in ('sent','failed') and old.status <> new.status then
      raise exception 'status % can only be set by the sender', new.status;
    end if;
    if old.status = 'sent' and (new.body is distinct from old.body or new.subject is distinct from old.subject) then
      raise exception 'sent messages are read-only';
    end if;
  end if;
  return new;
end $$;
create trigger outreach_guard before update on public.outreach for each row execute function public.guard_outreach_update();

-- ------------------------------------------------------------------ realtime (live dashboard)
alter publication supabase_realtime add table public.outreach, public.messages, public.matches, public.events, public.jobs, public.artifacts;

-- ------------------------------------------------------------------ storage: private bucket for resumes and artifact files
insert into storage.buckets (id, name, public) values ('files', 'files', false) on conflict (id) do nothing;
create policy files_owner_rw on storage.objects for all to authenticated
  using (bucket_id = 'files' and (storage.foldername(name))[1] = auth.uid()::text)
  with check (bucket_id = 'files' and (storage.foldername(name))[1] = auth.uid()::text);
