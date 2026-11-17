-- ============================================================================
-- 04_log_run.sql  --  chot so lieu cua luot da ghi boi Python
-- ============================================================================
do $$
begin
  update public.etl_run_log
     set status = 'success', finished_at = clock_timestamp()
   where workflow_id = '${Internal.Workflow.ID}'::uuid and status = 'running';

  if not found then
    raise exception 'No pending publish log for this Hop workflow';
  end if;
end $$;
