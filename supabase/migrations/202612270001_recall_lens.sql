-- Keep the case data outside the exposed PostgREST schemas.
create schema if not exists recall_lens;
revoke all on schema recall_lens from public, anon, authenticated;

create table if not exists recall_lens.cases (
    id text primary key,
    owner_id uuid not null,
    definition jsonb not null check (jsonb_typeof(definition) = 'object'),
    revision integer not null default 0 check (revision >= 0),
    created_at timestamptz not null default now()
);

create table if not exists recall_lens.events (
    case_id text not null references recall_lens.cases(id),
    revision integer not null check (revision > 0),
    event jsonb not null check (jsonb_typeof(event) = 'object'),
    primary key (case_id, revision)
);

create index if not exists cases_owner_created
    on recall_lens.cases (owner_id, created_at desc);

alter table recall_lens.cases enable row level security;
alter table recall_lens.events enable row level security;
revoke all on all tables in schema recall_lens from public, anon, authenticated;

-- The application sets this value only for the lifetime of the transaction.
-- The backend also filters by owner explicitly for privileged database roles.
drop policy if exists owner_cases on recall_lens.cases;
create policy owner_cases on recall_lens.cases
    using (owner_id = nullif(current_setting('recall_lens.owner_id', true), '')::uuid)
    with check (owner_id = nullif(current_setting('recall_lens.owner_id', true), '')::uuid);

drop policy if exists owner_events on recall_lens.events;
create policy owner_events on recall_lens.events
    using (exists (select 1 from recall_lens.cases where id = case_id))
    with check (exists (select 1 from recall_lens.cases where id = case_id));
