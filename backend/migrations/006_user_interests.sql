-- Apply after migrations 001-005 in the Supabase SQL Editor. Safe to rerun.
begin;

create table if not exists public.upfeed_user_preferences (
  user_id uuid primary key default auth.uid() references auth.users(id) on delete cascade,
  interests text[] not null default '{}'::text[],
  allow_unverified_push boolean not null default false,
  onboarding_complete boolean not null default false,
  created_at timestamptz not null default now(),
  constraint upfeed_user_preferences_allowed_interests check (
    interests <@ array[
      'technology', 'world', 'science', 'business', 'health', 'sports',
      'entertainment', 'politics', 'india', 'stock-market', 'gaming',
      'environment', 'cryptocurrency', 'automobile', 'trending'
    ]::text[]
  ),
  constraint upfeed_user_preferences_interest_count check (cardinality(interests) <= 15)
);

alter table public.upfeed_user_preferences enable row level security;
revoke all on public.upfeed_user_preferences from public, anon, authenticated;
grant select, insert, update on public.upfeed_user_preferences to authenticated;

drop policy if exists upfeed_user_preferences_owner on public.upfeed_user_preferences;
create policy upfeed_user_preferences_owner on public.upfeed_user_preferences
  for all to authenticated
  using (user_id = (select auth.uid()))
  with check (user_id = (select auth.uid()));

create or replace function public.upfeed_rank_articles(
  p_categories text[],
  p_include_trending boolean,
  p_offset integer,
  p_limit integer
)
returns table (
  id text,
  title text,
  url text,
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
