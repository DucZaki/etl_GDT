with failed_run as (
    update public.etl_run_log
       set status = 'failed', finished_at = clock_timestamp(),
           error_message = coalesce(error_message, 'A workflow step failed; see the Hop execution log.')
     where batch_id = '${Internal.Workflow.ID}'::uuid
       and pipeline_name = 'etl_to_db_incremental'
       and status in ('running', 'failed')
    returning 1
)
insert into public.etl_run_log
    (batch_id, pipeline_name, finished_at, status, error_message, triggered_by)
select '${Internal.Workflow.ID}'::uuid, 'etl_to_db_incremental', clock_timestamp(), 'failed',
       'A workflow step failed; see the Hop execution log.', 'workflow'
where not exists (select 1 from failed_run)
  and not exists (
      select 1 from public.etl_run_log where batch_id = '${Internal.Workflow.ID}'::uuid
  );
