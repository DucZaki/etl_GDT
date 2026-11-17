-- The Python apply transaction writes the data and marks this batch successful.
do $$
begin
    if not exists (
        select 1 from public.etl_run_log
         where batch_id = '${Internal.Workflow.ID}'::uuid
           and pipeline_name = 'etl_to_db_incremental'
           and status = 'success'
    ) then
        raise exception 'No committed incremental run for this Hop workflow';
    end if;
end $$;
