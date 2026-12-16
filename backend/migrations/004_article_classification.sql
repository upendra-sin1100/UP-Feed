-- Run in the Supabase SQL editor after 003_ingested_articles.sql. Safe to rerun.
begin;

alter table public.upfeed_articles
  add column if not exists category text,
  add column if not exists tags jsonb not null default '[]'::jsonb,
  add column if not exists summary_2_lines text;

create index if not exists upfeed_articles_unclassified
  on public.upfeed_articles (id)
  where category is null;

notify pgrst, 'reload schema';
commit;
