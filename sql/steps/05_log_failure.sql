-- ============================================================================
-- 05_log_failure.sql  --  ghi loi cho luot hien tai trong Hop workflow
-- ============================================================================
with failed_run as (
  update public.etl_run_log
     set status = 'failed', finished_at = clock_timestamp(),
         error_message = 'A workflow step failed; see the Hop audit log for details.'
   where workflow_id = '${Internal.Workflow.ID}'::uuid and status = 'running'
   returning 1
)
insert into public.etl_run_log
  (batch_id, workflow_id, pipeline_name, finished_at, status, error_message, triggered_by)
select gen_random_uuid(), '${Internal.Workflow.ID}'::uuid, 'etl_to_db', clock_timestamp(), 'failed',
       'A workflow step failed; see the Hop audit log for details.', 'workflow'
where not exists (select 1 from failed_run);
