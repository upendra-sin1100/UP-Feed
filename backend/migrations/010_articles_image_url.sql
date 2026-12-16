-- Run in the Supabase SQL editor after 009_retention_cleanup.sql. Safe to rerun.
begin;

alter table public.upfeed_articles
  add column if not exists image_url text;

drop function if exists public.upfeed_rank_articles(text[], boolean, integer, integer);

create function public.upfeed_rank_articles(
  p_categories text[],
  p_include_trending boolean,
  p_offset integer,
  p_limit integer
)
returns table (
  id text,
  title text,
  url text,
  image_url text,
  source text,
  published_at timestamptz,
  category text,
  tags jsonb,
  summary_2_lines text,
  cluster_id uuid
)
language sql
stable
security definer
set search_path = ''
as $function$
  with classified as (
    select
      article.id,
      article.title,
      article.url,
      article.image_url,
      article.source,
      article.published_at,
      article.category,
      article.tags,
      article.summary_2_lines,
      article.cluster_id,
      count(*) filter (
        where article.published_at >= now() - interval '24 hours'
      ) over (partition by article.cluster_id) as recent_cluster_size
    from public.upfeed_articles as article
    where article.summary_2_lines is not null
  )
  select
    classified.id,
    classified.title,
    classified.url,
    classified.image_url,
    classified.source,
    classified.published_at,
    classified.category,
    classified.tags,
    classified.summary_2_lines,
    classified.cluster_id
  from classified
  order by
    case
      when classified.category = any(coalesce(p_categories, array[]::text[]))
        or (
          coalesce(p_include_trending, false)
          and classified.recent_cluster_size > 1
        )
      then 0 else 1
    end,
    classified.published_at desc nulls last,
    classified.id
  offset greatest(coalesce(p_offset, 0), 0)
  limit least(greatest(coalesce(p_limit, 1), 1), 101);
$function$;

revoke all on function public.upfeed_rank_articles(text[], boolean, integer, integer)
  from public, anon, authenticated;
grant execute on function public.upfeed_rank_articles(text[], boolean, integer, integer)
  to service_role;

notify pgrst, 'reload schema';
commit;
