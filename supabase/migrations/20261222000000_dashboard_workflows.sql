create or replace function public.retry_posting_job(
    p_job_id uuid,
    p_workspace_id uuid
)
returns setof public.posting_queue
language plpgsql
security definer
set search_path = public, pg_temp
set row_security = off
as $$
declare
    retried public.posting_queue;
begin
    update public.posting_queue
    set status = 'queued',
        scheduled_at = now(),
        attempt_count = 0,
        last_error = null,
        locked_by = null,
        lease_until = null,
        updated_at = now()
    where id = p_job_id
      and workspace_id = p_workspace_id
      and status in ('failed', 'dead_letter')
    returning * into retried;

    if not found then
        raise exception 'Only failed posts can be retried';
    end if;
    return next retried;
end;
$$;

revoke all on function public.retry_posting_job(uuid, uuid) from public, anon, authenticated;
grant execute on function public.retry_posting_job(uuid, uuid) to service_role;
