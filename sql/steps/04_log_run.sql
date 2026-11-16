-- ============================================================================
-- 04_log_run.sql - close the run opened by cleaning/incremental.py
-- The Python stage leaves status='running'; this step makes the workflow's
-- final state explicit and keeps old manual runs working.
-- ============================================================================
update public.etl_run_log r
   set status      = 'success',
       finished_at = coalesce(r.finished_at, now()),
       rows_read = coalesce(
           nullif(r.rows_read, 0),
           (select count(*) from public.etl_input_rows i where i.run_id = r.batch_id),
           r.rows_read
       ),
       rows_written = coalesce(
           nullif(r.rows_written, 0),
           (select count(*) from public.etl_delta_log d
             where d.batch_id = r.batch_id and d.status = 'applied'),
           r.rows_written
       ),
       error_message = null
  from public.etl_current_run c
 where r.run_id = c.run_id
   and r.status = 'running';
