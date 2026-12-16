-- Run in the Supabase SQL editor after 010_articles_image_url.sql. Safe to rerun.
begin;

alter table public.upfeed_bookmarks
  add column if not exists verdict text;

alter table public.upfeed_bookmarks
  drop constraint if exists upfeed_bookmarks_verdict_check;

alter table public.upfeed_bookmarks
  add constraint upfeed_bookmarks_verdict_check
    check (verdict is null or verdict in ('verified', 'unverified', 'disputed'));

notify pgrst, 'reload schema';
commit;
