-- Run after deploying the hashing-vector implementation.
-- Clear only incompatible vectors; preserve articles, clusters, and saved stories.
begin;

alter table public.upfeed_articles
  alter column embedding drop not null;

update public.upfeed_articles
set embedding = null
where embedding is not null;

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
    where article.embedding is not null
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
