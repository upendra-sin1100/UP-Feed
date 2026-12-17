-- Run in the Supabase SQL editor after 015_reported_verdict.sql. Safe to rerun.
begin;

alter table public.upfeed_articles
  add column if not exists classification_version smallint;

drop index if exists public.upfeed_articles_unclassified_oldest;
drop index if exists public.upfeed_articles_unclassified_newest;

create index upfeed_articles_unclassified_newest
  on public.upfeed_articles (created_at desc, id desc)
  where category is null;

notify pgrst, 'reload schema';
commit;
