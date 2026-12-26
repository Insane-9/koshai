-- =============================================================================
-- 0290 · Each person's own key for their own AI assistant (Sarvam Cowork)
-- -----------------------------------------------------------------------------
-- An 'assistant' key is made by the person it belongs to and never carries more than their role.
-- One live key per person: connecting again replaces the old one.
-- =============================================================================

ALTER TABLE api_keys ADD COLUMN kind text NOT NULL DEFAULT 'general' CHECK (kind IN ('general', 'assistant'));
CREATE UNIQUE INDEX api_keys_one_assistant ON api_keys (org_id, created_by) WHERE kind = 'assistant' AND revoked_at IS NULL;
