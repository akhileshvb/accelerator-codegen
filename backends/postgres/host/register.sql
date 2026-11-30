-- The generated deployment layer creates one statement-level trigger per
-- dependent table and operation. Transition tables are read-only relations:
--
--   AFTER INSERT ON t REFERENCING NEW TABLE AS new_rows
--   AFTER DELETE ON t REFERENCING OLD TABLE AS old_rows
--   AFTER UPDATE ON t REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows
--
-- The trigger decoder maps those rows to MutationBatch before calling the
-- backend-local PostgresMutationCapture. Keeping trigger creation generated
-- avoids hard-coding table OIDs or query-specific column layouts here.

-- The SQL-visible functions are exactly those the loaded module carries: drop what an earlier build registered
-- (a query's declining scaffold, a function the module no longer has).
DO $$
DECLARE stale record;
BEGIN
  FOR stale IN SELECT oid::regprocedure AS signature FROM pg_proc
               WHERE pronamespace = 'public'::regnamespace AND proname LIKE 'accel\_%' LOOP
    EXECUTE 'DROP FUNCTION ' || stale.signature || ' CASCADE';
  END LOOP;
END $$;

DROP FUNCTION IF EXISTS accel_aux_capture_transition CASCADE;
CREATE FUNCTION accel_aux_capture_transition()
RETURNS trigger
AS 'accelerator_codegen_pg', 'AcceleratorCodegenCaptureTransition'
LANGUAGE C;

DROP FUNCTION IF EXISTS accel_set_force_maintenance_action(text) CASCADE;
CREATE FUNCTION accel_set_force_maintenance_action(text)
RETURNS void
AS 'accelerator_codegen_pg', 'accel_set_force_maintenance_action'
LANGUAGE C;

DROP FUNCTION IF EXISTS accel_get_last_maintenance_decision() CASCADE;
CREATE FUNCTION accel_get_last_maintenance_decision()
RETURNS text
AS 'accelerator_codegen_pg', 'accel_get_last_maintenance_decision'
LANGUAGE C;

DROP FUNCTION IF EXISTS accel_get_execute_counts() CASCADE;
CREATE FUNCTION accel_get_execute_counts()
RETURNS text
AS 'accelerator_codegen_pg', 'accel_get_execute_counts'
LANGUAGE C STRICT;

DROP FUNCTION IF EXISTS accel_fallback_causes() CASCADE;
CREATE FUNCTION accel_fallback_causes()
RETURNS text
AS 'accelerator_codegen_pg', 'accel_fallback_causes'
LANGUAGE C STRICT;

DROP FUNCTION IF EXISTS accel_reset_execute_counts() CASCADE;
CREATE FUNCTION accel_reset_execute_counts()
RETURNS void
AS 'accelerator_codegen_pg', 'accel_reset_execute_counts'
LANGUAGE C STRICT;

DROP FUNCTION IF EXISTS accel_get_last_maintenance_action() CASCADE;
CREATE FUNCTION accel_get_last_maintenance_action()
RETURNS text
AS 'accelerator_codegen_pg', 'accel_get_last_maintenance_action'
LANGUAGE C STRICT;

-- Shard workers: counters, and a stop switch.
DROP FUNCTION IF EXISTS accel_shard_stats() CASCADE;
CREATE FUNCTION accel_shard_stats()
RETURNS text
AS 'accelerator_codegen_pg', 'accel_shard_stats'
LANGUAGE C;

DROP FUNCTION IF EXISTS accel_stop_shard_workers() CASCADE;
CREATE FUNCTION accel_stop_shard_workers()
RETURNS boolean
AS 'accelerator_codegen_pg', 'accel_stop_shard_workers'
LANGUAGE C;

-- Per-query functions (accel_<bench>_qN, accel_<bench>_qN_aux, row types).
-- Their CREATE FUNCTION text lives with each query, in
-- accelerators/<bench>/q<N>/postgres/extension/functions.cpp, and is
-- registered in the module by a static registrar; this script names no query.
DROP FUNCTION IF EXISTS accel_register_queries() CASCADE;
CREATE FUNCTION accel_register_queries()
RETURNS integer
AS 'accelerator_codegen_pg', 'accel_register_queries'
LANGUAGE C STRICT;

SELECT accel_register_queries();
