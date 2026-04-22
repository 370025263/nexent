-- Migration: grant LEFT_NAV_MENU visibility for the new /workspaces route.
--
-- Added by the AgentFS integration MR. The frontend registers a new
-- sidebar entry at /workspaces which is filtered through
-- role_permission_t; without this migration the entry is invisible to
-- every role on databases seeded before this MR landed.
--
-- Idempotent: uses ON CONFLICT DO NOTHING so re-applying is safe.

INSERT INTO nexent.role_permission_t
    (user_role, permission_category, permission_type, permission_subtype)
VALUES
    ('ADMIN', 'VISIBILITY', 'LEFT_NAV_MENU', '/workspaces'),
    ('DEV',   'VISIBILITY', 'LEFT_NAV_MENU', '/workspaces'),
    ('USER',  'VISIBILITY', 'LEFT_NAV_MENU', '/workspaces'),
    ('SPEED', 'VISIBILITY', 'LEFT_NAV_MENU', '/workspaces')
ON CONFLICT DO NOTHING;
