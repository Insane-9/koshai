-- =============================================================================
-- 0370 · A demo visitor starts with 5 AI credits, all visitors together 50 a day
-- -----------------------------------------------------------------------------
-- Was 50 and 150 (0350). Amounts an operator has already chosen are kept.
-- =============================================================================

UPDATE ai_welcome SET demo_micro = 5000000 WHERE demo_micro = 50000000;
UPDATE ai_welcome SET demo_day_micro = 50000000 WHERE demo_day_micro = 150000000;
