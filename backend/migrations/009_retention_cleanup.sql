-- Run in the Supabase SQL editor after 008_web_push.sql. Safe to rerun.
begin;

create or replace function public.upfeed_cleanup_old_articles(
  p_retention_days integer default 7
)
returns integer
language sql
security definer
set search_path = ''
as $function$
  with deleted as (
    delete from public.upfeed_articles as article
    where coalesce(article.published_at, article.created_at)
      < now() - make_interval(days => greatest(coalesce(p_retention_days, 7), 1))
      and not exists (
        select 1
        from public.upfeed_bookmarks as bookmark
        where bookmark.url = article.url
      )
    returning 1
  )
  select count(*)::integer from deleted;
$function$;

revoke all on function public.upfeed_cleanup_old_articles(integer)
  from public, anon, authenticated;
grant execute on function public.upfeed_cleanup_old_articles(integer)
  to service_role;

notify pgrst, 'reload schema';
commit;
