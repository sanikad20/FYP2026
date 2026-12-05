-- =============================================================================
-- Super Admin Management + Automatic VJTI Data Synchronization Migration
-- Safe, idempotent, and reversible PostgreSQL schema updates
-- =============================================================================

-- 1. Extend users table for Super Admin role, activation status, and metadata
ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_check;
ALTER TABLE users
    ADD CONSTRAINT users_role_check
    CHECK (role IN ('student', 'faculty', 'admin', 'super_admin'));

ALTER TABLE users ADD COLUMN IF NOT EXISTS full_name VARCHAR(255);
ALTER TABLE users ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE users ADD COLUMN IF NOT EXISTS created_by VARCHAR(100);
ALTER TABLE users ADD COLUMN IF NOT EXISTS last_login_at TIMESTAMP WITH TIME ZONE;

-- 2. Admin Invitations (Single-use, expiring, hashed tokens only)
CREATE TABLE IF NOT EXISTS admin_invitations (
    id SERIAL PRIMARY KEY,
    full_name VARCHAR(255) NOT NULL,
    email VARCHAR(255) NOT NULL,
    token_hash VARCHAR(64) NOT NULL UNIQUE,
    invited_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    invited_by_username VARCHAR(100),
    status VARCHAR(50) NOT NULL DEFAULT 'pending', -- 'pending', 'accepted', 'expired', 'revoked'
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    accepted_at TIMESTAMP WITH TIME ZONE,
    created_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_admin_invitations_email ON admin_invitations(email);
CREATE INDEX IF NOT EXISTS idx_admin_invitations_status ON admin_invitations(status);

-- 3. Super Admin & Synchronization Audit Logs (never stores secrets/tokens/passwords)
CREATE TABLE IF NOT EXISTS admin_audit_logs (
    id SERIAL PRIMARY KEY,
    actor_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    actor_username VARCHAR(100),
    actor_role VARCHAR(50),
    action VARCHAR(100) NOT NULL,
    target_type VARCHAR(50),
    target_id VARCHAR(100),
    details JSONB,
    ip_address VARCHAR(50),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_admin_audit_logs_action ON admin_audit_logs(action);
CREATE INDEX IF NOT EXISTS idx_admin_audit_logs_created ON admin_audit_logs(created_at DESC);

-- 4. Extend document_sync_sources and document_sync_history with telemetry columns
ALTER TABLE document_sync_sources ADD COLUMN IF NOT EXISTS last_success_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE document_sync_sources ADD COLUMN IF NOT EXISTS last_content_hash VARCHAR(64);
ALTER TABLE document_sync_sources ADD COLUMN IF NOT EXISTS last_error_message TEXT;

ALTER TABLE document_sync_history ADD COLUMN IF NOT EXISTS records_inserted INTEGER DEFAULT 0;
ALTER TABLE document_sync_history ADD COLUMN IF NOT EXISTS records_updated INTEGER DEFAULT 0;
ALTER TABLE document_sync_history ADD COLUMN IF NOT EXISTS records_unchanged INTEGER DEFAULT 0;
ALTER TABLE document_sync_history ADD COLUMN IF NOT EXISTS docs_ingested INTEGER DEFAULT 0;

-- 5. Flagged Data Changes & Reversible Version Snapshots
CREATE TABLE IF NOT EXISTS sync_change_reviews (
    id SERIAL PRIMARY KEY,
    target_table VARCHAR(100) NOT NULL,
    source_url TEXT,
    change_type VARCHAR(50) NOT NULL DEFAULT 'flagged_update',
    status VARCHAR(50) NOT NULL DEFAULT 'pending', -- 'pending', 'approved', 'rejected', 'reverted'
    summary TEXT NOT NULL,
    previous_snapshot JSONB,
    proposed_snapshot JSONB,
    reviewed_by VARCHAR(100),
    reviewed_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_sync_change_reviews_status ON sync_change_reviews(status);

-- 6. Source attribution and timestamps on structured campus tables
ALTER TABLE cutoffs ADD COLUMN IF NOT EXISTS admission_round VARCHAR(100);
ALTER TABLE cutoffs ADD COLUMN IF NOT EXISTS quota VARCHAR(100);
ALTER TABLE cutoffs ADD COLUMN IF NOT EXISTS source_url TEXT;
ALTER TABLE cutoffs ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE placements ADD COLUMN IF NOT EXISTS source_url TEXT;
ALTER TABLE placements ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE programs ADD COLUMN IF NOT EXISTS source_url TEXT;
ALTER TABLE programs ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE faculty ADD COLUMN IF NOT EXISTS source_url TEXT;
ALTER TABLE faculty ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP;
