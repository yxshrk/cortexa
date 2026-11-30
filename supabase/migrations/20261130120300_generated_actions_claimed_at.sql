-- ============================================================================
-- generated_actions.claimed_at: when POST /actions/{id}/execute claimed the row.
--
-- Execution is claimed atomically (status draft|failed -> executing). If the
-- server dies between the claim and the final write, the row would sit in
-- 'executing' forever and every retry would 409. The backend releases claims
-- older than a few minutes back to 'failed' so they can be retried; this
-- column is what it measures against.
--
-- Required by the backend from this migration onward.
-- ============================================================================

alter table generated_actions
  add column if not exists claimed_at timestamptz;
