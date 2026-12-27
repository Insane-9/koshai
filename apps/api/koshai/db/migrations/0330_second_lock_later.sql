-- =============================================================================
-- 0330 · The authenticator app may be set up later
-- -----------------------------------------------------------------------------
-- "I'll do it later" gives a session without mfa_verified_at. The app reminds its owner every
-- two days, and the first sensitive action asks them to set the authenticator up.
-- =============================================================================

ALTER TABLE sessions ALTER COLUMN mfa_verified_at DROP NOT NULL;   -- NULL: signed in with the password only
ALTER TABLE users ADD COLUMN second_lock_asked_at timestamptz;     -- when "I'll do it later" was last chosen
