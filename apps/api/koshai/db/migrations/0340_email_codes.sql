-- =============================================================================
-- 0340 · Codes that prove an email address
-- -----------------------------------------------------------------------------
-- When the server can send email, an account opens only after its address is verified with a
-- six-digit code. Only koshai_auth may touch the codes, and only a keyed hash is kept.
-- =============================================================================

ALTER TABLE auth_challenges DROP CONSTRAINT auth_challenges_purpose_check;
ALTER TABLE auth_challenges ADD CONSTRAINT auth_challenges_purpose_check
  CHECK (purpose IN ('mfa_verify', 'mfa_enroll', 'password_reset', 'email_verify'));

CREATE TABLE email_codes (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id    uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  code_hash  bytea NOT NULL,
  attempts   integer NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  used_at    timestamptz
);
CREATE INDEX email_codes_user ON email_codes (user_id, id DESC);
REVOKE ALL ON email_codes FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON email_codes TO koshai_auth;
