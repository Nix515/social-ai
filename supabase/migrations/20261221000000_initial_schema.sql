begin;

create extension if not exists pgcrypto;
create extension if not exists vector with schema extensions;

create type public.social_platform as enum ('instagram', 'whatsapp', 'tiktok');
create type public.asset_kind as enum ('video', 'image', 'audio', 'text');
create type public.queue_status as enum (
    'queued', 'processing', 'published', 'failed', 'retry', 'dead_letter'
);
create type public.draft_status as enum ('draft', 'approved', 'queued', 'published', 'failed');
create type public.connection_status as enum ('connected', 'needs_reauth', 'disconnected');

create or replace function public.set_updated_at()
returns trigger language plpgsql
set search_path = public, pg_temp
as $$
begin
    new.updated_at = now();
    return new;
end;
$$;

create table public.profiles (
    id uuid primary key references auth.users(id) on delete cascade,
    display_name text,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create table public.workspaces (
    id uuid primary key default gen_random_uuid(),
    name text not null check (length(trim(name)) between 1 and 160),
    created_by uuid not null references auth.users(id),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create table public.workspace_members (
    id uuid primary key default gen_random_uuid(),
    workspace_id uuid not null references public.workspaces(id) on delete cascade,
    user_id uuid not null references auth.users(id) on delete cascade,
    role text not null check (role in ('owner', 'admin', 'editor', 'viewer')),
    created_at timestamptz not null default now(),
    unique (workspace_id, user_id)
);

create table public.brand_voice_settings (
    workspace_id uuid primary key references public.workspaces(id) on delete cascade,
    voice_name text not null default 'Default' check (length(voice_name) <= 120),
    tone text not null default '',
    audience text not null default '',
    do_not_say text[] not null default '{}',
    example_phrases text[] not null default '{}',
    settings jsonb not null default '{}'::jsonb check (jsonb_typeof(settings) = 'object'),
    updated_at timestamptz not null default now()
);

create table public.social_accounts (
    id uuid primary key default gen_random_uuid(),
    workspace_id uuid not null references public.workspaces(id) on delete cascade,
    platform public.social_platform not null,
    external_account_id text not null,
    display_name text not null default '',
    access_token_ciphertext bytea,
    refresh_token_ciphertext bytea,
    token_expires_at timestamptz,
    scopes text[] not null default '{}',
    connection_status public.connection_status not null default 'disconnected',
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    unique (workspace_id, platform, external_account_id),
    unique (workspace_id, id)
);

create table public.raw_assets (
    id uuid primary key default gen_random_uuid(),
    workspace_id uuid not null references public.workspaces(id) on delete cascade,
    title text not null check (length(title) between 1 and 180),
    asset_type public.asset_kind not null,
    source_text text not null default '',
    storage_path text,
    mime_type text,
    size_bytes bigint check (size_bytes is null or size_bytes >= 0),
    duration_seconds double precision check (duration_seconds is null or duration_seconds >= 0),
    transcript text,
    transcript_segments jsonb not null default '[]'::jsonb,
    processing_status text not null default 'pending'
        check (processing_status in ('pending', 'processing', 'ready', 'failed')),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    unique (workspace_id, id)
);

create table public.trends (
    id uuid primary key default gen_random_uuid(),
    workspace_id uuid not null references public.workspaces(id) on delete cascade,
    platform public.social_platform not null,
    kind text not null check (kind in ('hashtag', 'audio', 'pattern')),
    identifier text not null check (length(identifier) between 1 and 300),
    identifier_key text generated always as (lower(identifier)) stored,
    velocity double precision not null default 0,
    engagement_score double precision not null default 0 check (engagement_score >= 0),
    niche_relevance double precision not null default 0 check (niche_relevance between 0 and 1),
    fetched_at timestamptz not null,
    expires_at timestamptz not null,
    metadata jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default now(),
    unique (workspace_id, platform, kind, identifier_key)
);
create index trends_expiry_idx on public.trends (expires_at);

create table public.content_drafts (
    id uuid primary key default gen_random_uuid(),
    workspace_id uuid not null references public.workspaces(id) on delete cascade,
    source_asset_id uuid,
    platform public.social_platform not null,
    format text not null,
    content jsonb not null check (jsonb_typeof(content) = 'object'),
    hook_structure jsonb not null default '{}'::jsonb,
    hashtags text[] not null default '{}',
    audio_ref text,
    cut_timestamps jsonb not null default '[]'::jsonb,
    status public.draft_status not null default 'draft',
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    unique (workspace_id, id),
    foreign key (workspace_id, source_asset_id)
        references public.raw_assets(workspace_id, id) on delete cascade
);

create table public.posting_queue (
    id uuid primary key default gen_random_uuid(),
    workspace_id uuid not null references public.workspaces(id) on delete cascade,
    draft_id uuid not null,
    social_account_id uuid not null,
    scheduled_at timestamptz not null,
    status public.queue_status not null default 'queued',
    attempt_count integer not null default 0 check (attempt_count >= 0),
    idempotency_key text not null check (length(idempotency_key) between 1 and 200),
    last_error text,
    external_post_id text,
    platform_options jsonb not null default '{}'::jsonb,
    published_at timestamptz,
    locked_by uuid,
    lease_until timestamptz,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    unique (workspace_id, idempotency_key),
    unique (workspace_id, id),
    foreign key (workspace_id, draft_id)
        references public.content_drafts(workspace_id, id) on delete cascade,
    foreign key (workspace_id, social_account_id)
        references public.social_accounts(workspace_id, id) on delete cascade
);
create index posting_queue_claim_idx
    on public.posting_queue (scheduled_at, created_at)
    where status in ('queued', 'retry', 'processing');
create index posting_queue_lease_idx
    on public.posting_queue (lease_until)
    where status = 'processing';

create table public.post_metrics (
    id uuid primary key default gen_random_uuid(),
    workspace_id uuid not null references public.workspaces(id) on delete cascade,
    queue_id uuid not null,
    social_account_id uuid not null,
    format text not null,
    platform public.social_platform not null,
    impressions bigint not null default 0 check (impressions >= 0),
    reach bigint not null default 0 check (reach >= 0),
    saves bigint not null default 0 check (saves >= 0),
    shares bigint not null default 0 check (shares >= 0),
    watch_time_seconds double precision not null default 0 check (watch_time_seconds >= 0),
    completion_rate double precision not null default 0 check (completion_rate between 0 and 1),
    ctr double precision not null default 0 check (ctr between 0 and 1),
    performance_score double precision not null default 50 check (performance_score between 0 and 100),
    collection_window text not null default '1h'
        check (collection_window in ('1h', '24h', '7d')),
    collected_at timestamptz not null default now(),
    unique (queue_id, collection_window),
    unique (workspace_id, id),
    foreign key (workspace_id, queue_id)
        references public.posting_queue(workspace_id, id) on delete cascade,
    foreign key (workspace_id, social_account_id)
        references public.social_accounts(workspace_id, id) on delete cascade
);

create table public.learning_metadata (
    id uuid primary key default gen_random_uuid(),
    workspace_id uuid not null references public.workspaces(id) on delete cascade,
    queue_id uuid not null,
    draft_id uuid not null,
    post_metrics_id uuid not null,
    platform public.social_platform not null,
    format text not null,
    hashtags text[] not null default '{}',
    hook_category text,
    audio_id text,
    caption_length integer not null default 0 check (caption_length >= 0),
    video_duration_seconds double precision check (
        video_duration_seconds is null or video_duration_seconds >= 0
    ),
    cut_pacing double precision,
    posting_time timestamptz,
    performance_score double precision not null check (performance_score between 0 and 100),
    embedding extensions.vector(384),
    created_at timestamptz not null default now(),
    unique (queue_id, post_metrics_id),
    foreign key (workspace_id, queue_id)
        references public.posting_queue(workspace_id, id) on delete cascade,
    foreign key (workspace_id, draft_id)
        references public.content_drafts(workspace_id, id) on delete cascade,
    foreign key (workspace_id, post_metrics_id)
        references public.post_metrics(workspace_id, id) on delete cascade
);
create index learning_rank_idx
    on public.learning_metadata (workspace_id, platform, format, performance_score desc);

create table public.webhook_events (
    id uuid primary key default gen_random_uuid(),
    workspace_id uuid not null references public.workspaces(id) on delete cascade,
    platform public.social_platform not null,
    external_event_id text not null,
    event_type text not null,
    payload jsonb not null default '{}'::jsonb,
    received_at timestamptz not null default now(),
    processed_at timestamptz,
    unique (platform, external_event_id)
);

create table public.notifications (
    id uuid primary key default gen_random_uuid(),
    workspace_id uuid not null,
    user_id uuid not null references auth.users(id) on delete cascade,
    event_type text not null,
    message text not null check (length(message) <= 500),
    created_at timestamptz not null default now(),
    read_at timestamptz,
    foreign key (workspace_id, user_id)
        references public.workspace_members(workspace_id, user_id) on delete cascade
);
create index notifications_unread_idx
    on public.notifications (user_id, created_at desc) where read_at is null;

create table public.oauth_states (
    state_hash text primary key,
    code_verifier text not null,
    workspace_id uuid not null references public.workspaces(id) on delete cascade,
    user_id uuid not null references auth.users(id) on delete cascade,
    platform public.social_platform not null,
    expires_at timestamptz not null,
    created_at timestamptz not null default now()
);

create or replace function public.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
    insert into public.profiles (id, display_name)
    values (new.id, coalesce(new.raw_user_meta_data ->> 'name', ''))
    on conflict (id) do nothing;
    return new;
end;
$$;
create trigger on_auth_user_created
after insert on auth.users
for each row execute function public.handle_new_user();

create or replace function public.create_workspace(workspace_name text)
returns uuid
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    new_workspace_id uuid;
begin
    if auth.uid() is null then
        raise exception 'Authentication required';
    end if;
    insert into public.workspaces (name, created_by)
    values (workspace_name, auth.uid())
    returning id into new_workspace_id;
    insert into public.workspace_members (workspace_id, user_id, role)
    values (new_workspace_id, auth.uid(), 'owner');
    return new_workspace_id;
end;
$$;

create or replace function public.consume_social_oauth_state(p_state text, p_user_id uuid)
returns table (
    workspace_id uuid,
    user_id uuid,
    platform public.social_platform,
    code_verifier text
)
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
    return query
    delete from public.oauth_states s
    where s.state_hash = encode(digest(p_state, 'sha256'), 'hex')
      and s.expires_at > now()
      and s.user_id = p_user_id
    returning s.workspace_id, s.user_id, s.platform, s.code_verifier;
end;
$$;

create or replace function public.is_workspace_owner(target_workspace_id uuid)
returns boolean
language sql
stable
security definer
set search_path = public, pg_temp
set row_security = off
as $$
    select exists (
        select 1 from public.workspace_members
        where workspace_id = target_workspace_id
          and user_id = auth.uid()
          and role = 'owner'
    );
$$;

create or replace function public.is_workspace_member(target_workspace_id uuid)
returns boolean
language sql
stable
security definer
set search_path = public, pg_temp
set row_security = off
as $$
    select exists (
        select 1 from public.workspace_members
        where workspace_id = target_workspace_id and user_id = auth.uid()
    );
$$;

create or replace function public.claim_posting_jobs(
    p_worker_id uuid,
    p_limit integer default 10,
    p_lease_seconds integer default 300,
    p_max_attempts integer default 8
)
returns setof public.posting_queue
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
    if p_limit < 1 or p_limit > 100 or p_lease_seconds < 1 or p_max_attempts < 1 then
        raise exception 'Invalid claim parameters';
    end if;

    update public.posting_queue
    set status = 'dead_letter', last_error = 'Maximum delivery attempts exceeded',
        locked_by = null, lease_until = null, updated_at = now()
    where status = 'processing' and lease_until <= now() and attempt_count >= p_max_attempts;

    return query
    with candidates as (
        select q.id
        from public.posting_queue q
        where q.attempt_count < p_max_attempts
          and (
              (q.status in ('queued', 'retry') and q.scheduled_at <= now())
              or (q.status = 'processing' and q.lease_until <= now())
          )
        order by q.scheduled_at, q.created_at
        limit p_limit
        for update skip locked
    )
    update public.posting_queue q
    set status = 'processing',
        attempt_count = q.attempt_count + 1,
        locked_by = p_worker_id,
        lease_until = now() + make_interval(secs => p_lease_seconds),
        updated_at = now()
    from candidates c
    where q.id = c.id
    returning q.*;
end;
$$;

create or replace function public.complete_posting_job(
    p_job_id uuid,
    p_worker_id uuid,
    p_external_post_id text
)
returns void
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
    update public.posting_queue
    set status = 'published', external_post_id = p_external_post_id,
        published_at = now(),
        last_error = null, locked_by = null, lease_until = null, updated_at = now()
    where id = p_job_id and status = 'processing' and locked_by = p_worker_id
      and lease_until > now();
    if not found then
        raise exception 'Queue lease is no longer owned by this worker';
    end if;
end;
$$;

create or replace function public.extend_posting_lease(
    p_job_id uuid,
    p_worker_id uuid,
    p_lease_seconds integer
)
returns boolean
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
    if p_lease_seconds < 1 or p_lease_seconds > 3600 then
        raise exception 'Invalid lease duration';
    end if;
    update public.posting_queue
    set lease_until = now() + make_interval(secs => p_lease_seconds),
        updated_at = now()
    where id = p_job_id and status = 'processing'
      and locked_by = p_worker_id and lease_until > now();
    return found;
end;
$$;

create or replace function public.fail_posting_job(
    p_job_id uuid,
    p_worker_id uuid,
    p_error text,
    p_max_attempts integer default 8,
    p_retryable boolean default true
)
returns void
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
    update public.posting_queue
    set status = case
            when not p_retryable or attempt_count >= p_max_attempts then 'dead_letter'::public.queue_status
            else 'retry'::public.queue_status
        end,
        scheduled_at = case
            when p_retryable and attempt_count < p_max_attempts
            then now() + make_interval(secs => least(3600, power(2, least(attempt_count, 12))::integer))
            else scheduled_at
        end,
        last_error = left(p_error, 500),
        locked_by = null, lease_until = null, updated_at = now()
    where id = p_job_id and status = 'processing' and locked_by = p_worker_id
      and lease_until > now();
    if not found then
        raise exception 'Queue lease is no longer owned by this worker';
    end if;
end;
$$;

-- A workspace argument prevents exposing cross-tenant operational data.
create or replace function public.queue_depth(target_workspace_id uuid)
returns bigint
language sql
stable
security definer
set search_path = public, pg_temp
as $$
    select count(*) from public.posting_queue
    where workspace_id = target_workspace_id
      and (
          auth.role() = 'service_role'
          or public.is_workspace_member(target_workspace_id)
      )
      and status in ('queued', 'retry', 'processing');
$$;

create or replace function public.delete_expired_trends()
returns bigint
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    deleted_count bigint;
begin
    delete from public.trends where expires_at <= now();
    get diagnostics deleted_count = row_count;
    return deleted_count;
end;
$$;

create or replace function public.list_due_metrics_jobs(p_limit integer default 100)
returns table (
    id uuid,
    workspace_id uuid,
    draft_id uuid,
    social_account_id uuid,
    external_post_id text,
    status public.queue_status,
    platform public.social_platform,
    collection_window text
)
language sql
security definer
set search_path = public, pg_temp
as $$
    select q.id, q.workspace_id, q.draft_id, q.social_account_id,
           q.external_post_id, q.status, d.platform, due.window_name
    from public.posting_queue q
    join public.content_drafts d on d.id = q.draft_id
    cross join (values
        ('1h'::text, interval '1 hour'),
        ('24h'::text, interval '24 hours'),
        ('7d'::text, interval '7 days')
    ) as due(window_name, delay)
    where q.status = 'published'
      and q.published_at <= now() - due.delay
      and not exists (
          select 1 from public.post_metrics pm
          where pm.queue_id = q.id and pm.collection_window = due.window_name
      )
    order by q.published_at
    limit greatest(1, least(p_limit, 500));
$$;

create trigger profiles_updated_at before update on public.profiles
for each row execute function public.set_updated_at();
create trigger workspaces_updated_at before update on public.workspaces
for each row execute function public.set_updated_at();
create trigger brand_voice_updated_at before update on public.brand_voice_settings
for each row execute function public.set_updated_at();
create trigger social_accounts_updated_at before update on public.social_accounts
for each row execute function public.set_updated_at();
create trigger raw_assets_updated_at before update on public.raw_assets
for each row execute function public.set_updated_at();
create trigger content_drafts_updated_at before update on public.content_drafts
for each row execute function public.set_updated_at();
create trigger posting_queue_updated_at before update on public.posting_queue
for each row execute function public.set_updated_at();

alter table public.profiles enable row level security;
alter table public.workspaces enable row level security;
alter table public.workspace_members enable row level security;
alter table public.brand_voice_settings enable row level security;
alter table public.social_accounts enable row level security;
alter table public.raw_assets enable row level security;
alter table public.trends enable row level security;
alter table public.content_drafts enable row level security;
alter table public.posting_queue enable row level security;
alter table public.post_metrics enable row level security;
alter table public.learning_metadata enable row level security;
alter table public.webhook_events enable row level security;
alter table public.notifications enable row level security;
alter table public.oauth_states enable row level security;

create policy "profiles_select_self" on public.profiles
for select to authenticated using (id = auth.uid());
create policy "profiles_update_self" on public.profiles
for update to authenticated using (id = auth.uid()) with check (id = auth.uid());

create policy "workspace_member_read" on public.workspaces
for select to authenticated using (public.is_workspace_member(id));
create policy "workspace_owner_update" on public.workspaces
for update to authenticated using (public.is_workspace_owner(id))
with check (public.is_workspace_member(id));

create policy "members_read_self_or_workspace" on public.workspace_members
for select to authenticated using (
    user_id = auth.uid() or public.is_workspace_member(workspace_id)
);
create policy "members_owner_manage" on public.workspace_members
for all to authenticated
using (public.is_workspace_owner(workspace_id))
with check (public.is_workspace_owner(workspace_id));

create policy "brand_voice_workspace_access" on public.brand_voice_settings
for all to authenticated using (public.is_workspace_member(workspace_id))
with check (public.is_workspace_member(workspace_id));
create policy "social_accounts_workspace_access" on public.social_accounts
for all to authenticated using (public.is_workspace_member(workspace_id))
with check (public.is_workspace_member(workspace_id));
create policy "raw_assets_workspace_access" on public.raw_assets
for all to authenticated using (public.is_workspace_member(workspace_id))
with check (public.is_workspace_member(workspace_id));
create policy "trends_workspace_access" on public.trends
for all to authenticated using (public.is_workspace_member(workspace_id))
with check (public.is_workspace_member(workspace_id));
create policy "content_drafts_workspace_access" on public.content_drafts
for all to authenticated using (public.is_workspace_member(workspace_id))
with check (public.is_workspace_member(workspace_id));
create policy "posting_queue_workspace_access" on public.posting_queue
for all to authenticated using (public.is_workspace_member(workspace_id))
with check (public.is_workspace_member(workspace_id));
create policy "post_metrics_workspace_access" on public.post_metrics
for all to authenticated using (public.is_workspace_member(workspace_id))
with check (public.is_workspace_member(workspace_id));
create policy "learning_metadata_workspace_access" on public.learning_metadata
for all to authenticated using (public.is_workspace_member(workspace_id))
with check (public.is_workspace_member(workspace_id));
create policy "webhook_events_workspace_read" on public.webhook_events
for select to authenticated using (public.is_workspace_member(workspace_id));
create policy "notifications_read_self" on public.notifications
for select to authenticated using (
    user_id = auth.uid() and public.is_workspace_member(workspace_id)
);
create policy "notifications_update_self" on public.notifications
for update to authenticated using (
    user_id = auth.uid() and public.is_workspace_member(workspace_id)
) with check (
    user_id = auth.uid() and public.is_workspace_member(workspace_id)
);

revoke insert, update, delete on public.workspaces, public.workspace_members,
    public.brand_voice_settings, public.raw_assets, public.trends, public.content_drafts,
    public.posting_queue, public.post_metrics, public.learning_metadata
    from anon, authenticated;
grant select on public.profiles, public.workspaces, public.workspace_members,
    public.brand_voice_settings, public.raw_assets, public.trends, public.content_drafts,
    public.posting_queue, public.post_metrics, public.learning_metadata,
    public.notifications to authenticated;
revoke all on function public.claim_posting_jobs(uuid, integer, integer, integer) from public, anon, authenticated;
revoke all on function public.complete_posting_job(uuid, uuid, text) from public, anon, authenticated;
revoke all on function public.extend_posting_lease(uuid, uuid, integer) from public, anon, authenticated;
revoke all on function public.fail_posting_job(uuid, uuid, text, integer, boolean) from public, anon, authenticated;
revoke all on function public.queue_depth(uuid) from public, anon;
revoke all on function public.list_due_metrics_jobs(integer) from public, anon, authenticated;
revoke all on function public.delete_expired_trends() from public, anon, authenticated;
revoke all on function public.create_workspace(text) from public, anon;
revoke all on function public.consume_social_oauth_state(text, uuid) from public, anon, authenticated;
grant execute on function public.claim_posting_jobs(uuid, integer, integer, integer) to service_role;
grant execute on function public.complete_posting_job(uuid, uuid, text) to service_role;
grant execute on function public.extend_posting_lease(uuid, uuid, integer) to service_role;
grant execute on function public.fail_posting_job(uuid, uuid, text, integer, boolean) to service_role;
grant execute on function public.queue_depth(uuid) to authenticated, service_role;
grant execute on function public.list_due_metrics_jobs(integer) to service_role;
grant execute on function public.delete_expired_trends() to service_role;
grant execute on function public.create_workspace(text) to authenticated;
grant execute on function public.consume_social_oauth_state(text, uuid) to service_role;

revoke select on public.social_accounts from authenticated;
grant select (
    id, workspace_id, platform, external_account_id, token_expires_at, scopes,
    connection_status, created_at, updated_at
) on public.social_accounts to authenticated;
revoke insert, update, delete on public.social_accounts from anon, authenticated;
revoke all on public.webhook_events from anon, authenticated;
revoke insert, update, delete on public.notifications from anon, authenticated;
revoke all on public.oauth_states from anon, authenticated;
grant update (read_at) on public.notifications to authenticated;

insert into storage.buckets (id, name, public)
values ('social-assets', 'social-assets', false)
on conflict (id) do nothing;
create policy "social_assets_workspace_read" on storage.objects
for select to authenticated using (
    bucket_id = 'social-assets'
    and public.is_workspace_member((split_part(name, '/', 1))::uuid)
);
create policy "social_assets_workspace_insert" on storage.objects
for insert to authenticated with check (
    bucket_id = 'social-assets'
    and public.is_workspace_member((split_part(name, '/', 1))::uuid)
);
create policy "social_assets_workspace_delete" on storage.objects
for delete to authenticated using (
    bucket_id = 'social-assets'
    and public.is_workspace_member((split_part(name, '/', 1))::uuid)
);

commit;
