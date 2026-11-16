-- ============================================================================
-- 05_log_failure.sql - close the current run as failed.
-- Uses etl_current_run so a Python failure and the Hop failure step update the
-- same etl_run_log row instead of creating duplicates.
-- ============================================================================
with target as (
    select run_id from public.etl_current_run where id = 1
),
updated as (
    update public.etl_run_log r
       set status        = 'failed',
           finished_at   = now(),
           error_message = coalesce(
               r.error_message,
               'A workflow step failed; see the Hop execution log for details.'
           )
      from target t
     where r.run_id = t.run_id
    returning r.run_id
)
insert into public.etl_run_log
    (batch_id, pipeline_name, started_at, finished_at, status,
     rows_read, rows_written, rows_rejected, error_message, triggered_by)
select gen_random_uuid(),
       'etl_to_db_incremental',
       now(),
       now(),
       'failed',
       0,
       0,
       0,
       'A workflow step failed; see the Hop execution log for details.',
       'workflow'
where not exists (select 1 from updated);
