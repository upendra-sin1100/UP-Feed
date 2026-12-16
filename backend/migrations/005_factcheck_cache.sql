-- Run in the Supabase SQL editor after 003_ingested_articles.sql.
begin;

create table if not exists public.upfeed_factchecks (
  article_hash text primary key check (article_hash ~ '^[0-9a-f]{64}$'),
  result jsonb not null,
  created_at timestamptz not null default now()
);

alter table public.upfeed_factchecks enable row level security;
revoke all on public.upfeed_factchecks from public, anon, authenticated;
grant all on public.upfeed_factchecks to service_role;

notify pgrst, 'reload schema';
commit;
