-- Run in the Supabase SQL editor after 007_notification_copy.sql. Safe to rerun.
begin;

create table if not exists public.upfeed_push_subscriptions (
  user_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
  endpoint text not null,
  p256dh text not null,
  auth text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (user_id, endpoint)
);

alter table public.upfeed_push_subscriptions enable row level security;
revoke all on public.upfeed_push_subscriptions from public, anon, authenticated;
grant select, insert, update, delete
  on public.upfeed_push_subscriptions to authenticated;

drop policy if exists upfeed_push_subscriptions_owner
  on public.upfeed_push_subscriptions;
create policy upfeed_push_subscriptions_owner
  on public.upfeed_push_subscriptions
  for all to authenticated
  using (user_id = (select auth.uid()))
  with check (user_id = (select auth.uid()));

create table if not exists public.upfeed_push_deliveries (
  user_id uuid not null references auth.users(id) on delete cascade,
  article_hash text not null references public.upfeed_articles(id) on delete cascade,
  created_at timestamptz not null default now(),
  primary key (user_id, article_hash)
);

create index if not exists upfeed_push_deliveries_daily_limit
  on public.upfeed_push_deliveries (user_id, created_at);

alter table public.upfeed_push_deliveries enable row level security;
revoke all on public.upfeed_push_deliveries from public, anon, authenticated;
grant all on public.upfeed_push_deliveries to service_role;

create or replace function public.upfeed_reserve_push_delivery(
  p_user_id uuid,
  p_article_hash text
)
returns boolean
language plpgsql
security definer
set search_path = ''
as $function$
declare
  utc_day_start timestamptz :=
    date_trunc('day', now() at time zone 'UTC') at time zone 'UTC';
  daily_count integer;
begin
  perform pg_advisory_xact_lock(hashtextextended(p_user_id::text, 0));

  if exists (
    select 1
    from public.upfeed_push_deliveries as delivery
    where delivery.user_id = p_user_id
      and delivery.article_hash = p_article_hash
  ) then
    return false;
  end if;

  select count(*) into daily_count
  from public.upfeed_push_deliveries as delivery
  where delivery.user_id = p_user_id
    and delivery.created_at >= utc_day_start;

  if daily_count >= 3 then
    return false;
  end if;

  insert into public.upfeed_push_deliveries (user_id, article_hash)
  values (p_user_id, p_article_hash);
  return true;
end;
$function$;

revoke all on function public.upfeed_reserve_push_delivery(uuid, text)
  from public, anon, authenticated;
grant execute on function public.upfeed_reserve_push_delivery(uuid, text)
  to service_role;

notify pgrst, 'reload schema';
commit;
