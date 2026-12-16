-- Run in the Supabase SQL editor after 006_user_interests.sql. Safe to rerun.
begin;

alter table public.upfeed_articles
  add column if not exists notification_title text,
  add column if not exists notification_body text;

alter table public.upfeed_articles
  drop constraint if exists upfeed_articles_notification_title_length,
  drop constraint if exists upfeed_articles_notification_body_length;

alter table public.upfeed_articles
  add constraint upfeed_articles_notification_title_length
    check (
      notification_title is null
      or length(trim(notification_title)) between 1 and 60
    ),
  add constraint upfeed_articles_notification_body_length
    check (
      notification_body is null
      or length(trim(notification_body)) between 1 and 100
    );

notify pgrst, 'reload schema';
commit;
