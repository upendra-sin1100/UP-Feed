-- Run in the Supabase SQL editor. Safe to rerun.
begin;

create extension if not exists vector with schema extensions;

create table if not exists public.upfeed_articles (
  id text primary key check (id ~ '^[0-9a-f]{64}$'),
  title text not null,
  url text not null unique check (url ~ '^https?://'),
  source text not null,
  published_at timestamptz,
  text text not null default '',
  cluster_id uuid not null,
  embedding extensions.vector(384) not null,
  created_at timestamptz not null default now()
);

create index if not exists upfeed_articles_cluster_id
  on public.upfeed_articles (cluster_id);
create index if not exists upfeed_articles_embedding_hnsw
  on public.upfeed_articles using hnsw (embedding extensions.vector_cosine_ops);

alter table public.upfeed_articles enable row level security;
revoke all on public.upfeed_articles from public, anon, authenticated;
grant all on public.upfeed_articles to service_role;

create or replace function public.match_upfeed_article_clusters(
  query_embeddings jsonb,
  similarity_threshold real
)
returns table(query_index integer, cluster_id uuid, similarity real)
language sql
stable
security definer
set search_path = ''
as $$
  with inputs as (
    select
      (item ->> 'index')::integer as query_index,
      (item ->> 'embedding')::extensions.vector as embedding
    from jsonb_array_elements(query_embeddings) as items(item)
  )
  select
    input.query_index,
    nearest.cluster_id,
    nearest.similarity
  from inputs as input
  left join lateral (
    select
      article.cluster_id,
      (1 - (article.embedding OPERATOR(extensions.<=>) input.embedding))::real as similarity
    from public.upfeed_articles as article
    order by article.embedding OPERATOR(extensions.<=>) input.embedding
    limit 1
  ) as nearest on nearest.similarity >= similarity_threshold;
$$;

revoke all on function public.match_upfeed_article_clusters(jsonb, real)
  from public, anon, authenticated;
grant execute on function public.match_upfeed_article_clusters(jsonb, real)
  to service_role;

notify pgrst, 'reload schema';
commit;
