-- Marker migration: business objects live in schema_business.sql (IF NOT EXISTS).
-- This version records that the business layer scripts have been applied.
INSERT OR IGNORE INTO schema_migrations (version, description)
VALUES ('002_business_layer', 'Business inventory/impact/energy tables via schema_business.sql');
