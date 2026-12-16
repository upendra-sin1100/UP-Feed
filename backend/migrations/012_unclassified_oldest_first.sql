-- Run in the Supabase SQL editor after 011_saved_verdict_snapshot.sql. Safe to rerun.
begin;

drop index if exists public.upfeed_articles_unclassified;

create index if not exists upfeed_articles_unclassified_oldest
  on public.upfeed_articles (created_at asc, id asc)
  where category is null;

notify pgrst, 'reload schema';
commit;
