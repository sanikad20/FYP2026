"""
super_admin_api.py — Super Admin Management, Secure Invitations, Audit Logs,
System Monitoring, and Sync Review Endpoints for Campus Chat.
"""

import os
import re
import json
import time
import smtplib
import secrets
import hashlib
from email.message import EmailMessage
from datetime import datetime, timedelta, timezone
from flask import Blueprint, request, jsonify, session
from werkzeug.security import generate_password_hash

super_admin_bp = Blueprint("super_admin_bp", __name__)

_document_manager = None
_sync_service = None
_cachemind = None
_vector_db = None


def init_super_admin_api(doc_mgr=None, sync_svc=None, cachemind_inst=None, vector_db_inst=None):
    global _document_manager, _sync_service, _cachemind, _vector_db
    _document_manager = doc_mgr
    _sync_service = sync_svc
    _cachemind = cachemind_inst
    _vector_db = vector_db_inst


def _get_db():
    from backend_api_original import get_db_connection
    return get_db_connection()


def _authorize_super_admin(require_csrf: bool = False):
    """Strict server-side super_admin authorization + optional CSRF validation."""
    from backend_api_original import get_current_user, validate_csrf_request
    user = get_current_user()
    if not user:
        return None, (jsonify({
            "error": "Unauthorized",
            "message": "Authentication required. Please log in first.",
        }), 401)
    if user.get("role") != "super_admin":
        return None, (jsonify({
            "error": "Forbidden",
            "message": "Super Admin privileges are required.",
        }), 403)
    if require_csrf:
        csrf_err = validate_csrf_request()
        if csrf_err:
            return None, csrf_err
    return user, None


def record_audit_log(
    action: str,
    target_type: str = "system",
    target_id: str = "",
    details: dict = None,
    actor: dict = None,
):
    """Write a sanitized audit log entry (never logs passwords, tokens, or cookies)."""
    safe_details = {}
    if isinstance(details, dict):
        for k, v in details.items():
            kl = k.lower()
            if any(secret_kw in kl for secret_kw in ("password", "token", "secret", "cookie", "hash")):
                continue
            safe_details[k] = v

    conn = None
    try:
        conn = _get_db()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO admin_audit_logs
                (actor_id, actor_username, actor_role, action, target_type, target_id, details, ip_address)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s);
            """,
            (
                actor.get("id") if actor else None,
                actor.get("username") if actor else "system",
                actor.get("role") if actor else "system",
                action,
                target_type,
                str(target_id) if target_id is not None else "",
                json.dumps(safe_details),
                request.remote_addr if request else None,
            ),
        )
        conn.commit()
        cur.close()
    except Exception as exc:
        if conn:
            conn.rollback()
        print(f"⚠️ Audit log write failed: {exc}")
    finally:
        if conn:
            conn.close()


def _send_invitation_email(to_email: str, full_name: str, invite_url: str) -> dict:
    """
    Attempt SMTP delivery of an admin invitation email.
    Never logs the invitation URL/token.
    """
    smtp_host = os.getenv("SMTP_HOST", "").strip()
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER", "").strip()
    smtp_pass = os.getenv("SMTP_PASSWORD", "").strip()
    smtp_from = os.getenv("SMTP_FROM", smtp_user or "noreply@vjti.ac.in").strip()

    if not smtp_host:
        return {
            "delivered": False,
            "reason": "Email delivery (SMTP_HOST) is not configured on the server.",
        }

    msg = EmailMessage()
    msg["Subject"] = "VJTI Campus Chat — Administrator Account Invitation"
    msg["From"] = smtp_from
    msg["To"] = to_email
    msg.set_content(
        f"Hello {full_name},\n\n"
        f"You have been invited to create an Administrator account on VJTI Smart Campus Chat.\n"
        f"Use the one-time link below within 24 hours to set your password and activate your account:\n\n"
        f"{invite_url}\n\n"
        f"If you did not expect this invitation, please ignore this email.\n"
    )

    try:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
            if os.getenv("SMTP_USE_TLS", "true").lower() in ("true", "1", "yes"):
                server.starttls()
            if smtp_user and smtp_pass:
                server.login(smtp_user, smtp_pass)
            server.send_message(msg)
        return {"delivered": True, "reason": "Invitation email sent."}
    except Exception as exc:
        return {"delivered": False, "reason": f"SMTP delivery failed: {exc}"}


# ── Admin Management & Invitations ────────────────────────────────────────────

@super_admin_bp.route("/api/super-admin/admins", methods=["GET"])
def list_admins():
    """List admin and super_admin accounts with optional search."""
    _, err = _authorize_super_admin()
    if err:
        return err

    search = request.args.get("search", "").strip()
    conn = _get_db()
    cur = conn.cursor()
    try:
        if search:
            like = f"%{search}%"
            cur.execute(
                """
                SELECT id, username, full_name, email, role, is_active, created_by, created_at, last_login_at
                FROM users
                WHERE role IN ('admin', 'super_admin')
                  AND (username ILIKE %s OR COALESCE(full_name, '') ILIKE %s OR COALESCE(email, '') ILIKE %s)
                ORDER BY CASE WHEN role = 'super_admin' THEN 0 ELSE 1 END, id ASC;
                """,
                (like, like, like),
            )
        else:
            cur.execute(
                """
                SELECT id, username, full_name, email, role, is_active, created_by, created_at, last_login_at
                FROM users
                WHERE role IN ('admin', 'super_admin')
                ORDER BY CASE WHEN role = 'super_admin' THEN 0 ELSE 1 END, id ASC;
                """
            )
        rows = cur.fetchall()
        admins = [
            {
                "id": r[0],
                "username": r[1],
                "full_name": r[2],
                "email": r[3],
                "role": r[4],
                "is_active": bool(r[5]),
                "created_by": r[6],
                "created_at": r[7].isoformat() if r[7] else None,
                "last_login_at": r[8].isoformat() if r[8] else None,
            }
            for r in rows
        ]
        return jsonify({"admins": admins, "total": len(admins)}), 200
    finally:
        cur.close()
        conn.close()


@super_admin_bp.route("/api/super-admin/admins/<int:admin_id>/status", methods=["PATCH"])
def update_admin_status(admin_id: int):
    """Activate or deactivate an admin/super_admin account (prevents deactivating last active super_admin)."""
    actor, err = _authorize_super_admin(require_csrf=True)
    if err:
        return err

    data = request.get_json(silent=True) or {}
    if "is_active" not in data or not isinstance(data["is_active"], bool):
        return jsonify({"error": "Boolean 'is_active' field is required."}), 400

    new_active = data["is_active"]
    conn = _get_db()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id, username, role, is_active FROM users WHERE id = %s FOR UPDATE;",
            (admin_id,),
        )
        target = cur.fetchone()
        if not target:
            return jsonify({"error": "Administrator account not found."}), 404

        tid, tname, trole, told_active = target
        if trole not in ("admin", "super_admin"):
            return jsonify({"error": "Target user is not an administrator."}), 400

        if trole == "super_admin" and not new_active and told_active:
            cur.execute(
                "SELECT COUNT(*) FROM users WHERE role = 'super_admin' AND is_active = TRUE;"
            )
            active_supers = cur.fetchone()[0]
            if active_supers <= 1:
                conn.rollback()
                return jsonify({
                    "error": "Cannot deactivate the last active Super Admin."
                }), 400

        cur.execute("UPDATE users SET is_active = %s WHERE id = %s;", (new_active, tid))
        conn.commit()

        action_name = "admin_activated" if new_active else "admin_deactivated"
        record_audit_log(
            action=action_name,
            target_type="user",
            target_id=str(tid),
            details={"username": tname, "role": trole, "is_active": new_active},
            actor=actor,
        )
        return jsonify({
            "status": "success",
            "admin": {"id": tid, "username": tname, "role": trole, "is_active": new_active},
        }), 200
    except Exception as exc:
        conn.rollback()
        return jsonify({"error": "Failed to update admin status", "detail": str(exc)}), 500
    finally:
        cur.close()
        conn.close()


@super_admin_bp.route("/api/super-admin/admin-invitations", methods=["GET", "POST"])
def manage_admin_invitations():
    """List invitations (GET) or create a secure single-use admin invitation (POST)."""
    if request.method == "GET":
        _, err = _authorize_super_admin()
        if err:
            return err
        conn = _get_db()
        cur = conn.cursor()
        try:
            cur.execute(
                """
                UPDATE admin_invitations
                SET status = 'expired'
                WHERE status = 'pending' AND expires_at <= CURRENT_TIMESTAMP;
                """
            )
            conn.commit()
            cur.execute(
                """
                SELECT id, full_name, email, invited_by_username, status, expires_at, accepted_at, created_at
                FROM admin_invitations
                ORDER BY created_at DESC LIMIT 50;
                """
            )
            rows = cur.fetchall()
            invitations = [
                {
                    "id": r[0],
                    "full_name": r[1],
                    "email": r[2],
                    "invited_by": r[3],
                    "status": r[4],
                    "expires_at": r[5].isoformat() if r[5] else None,
                    "accepted_at": r[6].isoformat() if r[6] else None,
                    "created_at": r[7].isoformat() if r[7] else None,
                }
                for r in rows
            ]
            return jsonify({"invitations": invitations}), 200
        finally:
            cur.close()
            conn.close()

    # POST: create invitation
    actor, err = _authorize_super_admin(require_csrf=True)
    if err:
        return err

    data = request.get_json(silent=True) or {}
    full_name = (data.get("full_name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    expires_hours = int(data.get("expires_hours") or 24)
    if expires_hours < 1 or expires_hours > 168:
        expires_hours = 24

    if len(full_name) < 2:
        return jsonify({"error": "Full name is required."}), 400
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return jsonify({"error": "A valid official email address is required."}), 400

    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    expires_at = datetime.now(timezone.utc) + timedelta(hours=expires_hours)

    conn = _get_db()
    cur = conn.cursor()
    try:
        # Revoke any older pending invitations for the same email
        cur.execute(
            "UPDATE admin_invitations SET status = 'revoked' WHERE LOWER(email) = %s AND status = 'pending';",
            (email,),
        )
        cur.execute(
            """
            INSERT INTO admin_invitations
                (full_name, email, token_hash, invited_by_id, invited_by_username, status, expires_at)
            VALUES (%s, %s, %s, %s, %s, 'pending', %s)
            RETURNING id, expires_at;
            """,
            (full_name, email, token_hash, actor["id"], actor["username"], expires_at),
        )
        inv_id, exp_ts = cur.fetchone()
        conn.commit()
    except Exception as exc:
        conn.rollback()
        return jsonify({"error": "Failed to create invitation", "detail": str(exc)}), 500
    finally:
        cur.close()
        conn.close()

    app_base = os.getenv("APP_BASE_URL", "http://localhost:8080").rstrip("/")
    invite_url = f"{app_base}/accept-invitation?token={raw_token}"
    delivery = _send_invitation_email(email, full_name, invite_url)

    record_audit_log(
        action="admin_invited",
        target_type="invitation",
        target_id=str(inv_id),
        details={
            "full_name": full_name,
            "email": email,
            "expires_hours": expires_hours,
            "email_delivered": delivery["delivered"],
        },
        actor=actor,
    )

    resp_payload = {
        "status": "success",
        "invitation": {
            "id": inv_id,
            "full_name": full_name,
            "email": email,
            "expires_at": exp_ts.isoformat() if exp_ts else None,
            "email_delivered": delivery["delivered"],
            "delivery_message": delivery["reason"],
        },
    }

    # Development-only testing mechanism: never expose tokens in production
    is_dev_mode = (
        os.getenv("FLASK_ENV", "").lower() == "development"
        or os.getenv("ALLOW_DEV_INVITATION_LINK", "false").lower() in ("true", "1", "yes")
    )
    if not delivery["delivered"] and is_dev_mode:
        resp_payload["dev_invitation_url"] = invite_url

    return jsonify(resp_payload), 201


@super_admin_bp.route("/api/auth/accept-admin-invitation", methods=["POST"])
def accept_admin_invitation():
    """Verify a one-time invitation token and create the invited Admin account."""
    from backend_api_original import check_rate_limit
    rate_err = check_rate_limit("accept_invitation", limit=10, window_seconds=300)
    if rate_err:
        return rate_err

    data = request.get_json(silent=True) or {}
    raw_token = (data.get("token") or "").strip()
    username = (data.get("username") or "").strip()
    password = (data.get("password") or "").strip()

    if not raw_token:
        return jsonify({"error": "Invitation token is required."}), 400
    if len(username) < 3 or not re.match(r"^[A-Za-z0-9_.\-]+$", username):
        return jsonify({"error": "Username must be at least 3 characters (letters, numbers, _, ., -)."}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters."}), 400

    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    pw_hash = generate_password_hash(password)

    conn = _get_db()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, full_name, email, invited_by_username, status, expires_at
            FROM admin_invitations
            WHERE token_hash = %s
            FOR UPDATE;
            """,
            (token_hash,),
        )
        inv = cur.fetchone()
        if not inv:
            conn.rollback()
            return jsonify({"error": "Invalid or unrecognized invitation token."}), 400

        inv_id, full_name, email, invited_by, status, expires_at = inv
        if status != "pending":
            conn.rollback()
            return jsonify({"error": f"This invitation has already been {status}."}), 400

        now_utc = datetime.now(timezone.utc)
        if expires_at and expires_at <= now_utc:
            cur.execute("UPDATE admin_invitations SET status = 'expired' WHERE id = %s;", (inv_id,))
            conn.commit()
            return jsonify({"error": "This invitation has expired."}), 400

        cur.execute("SELECT id FROM users WHERE username = %s;", (username,))
        if cur.fetchone():
            conn.rollback()
            return jsonify({"error": "Username is already taken. Please choose another."}), 409

        cur.execute(
            """
            INSERT INTO users (username, password_hash, role, email, full_name, is_active, created_by)
            VALUES (%s, %s, 'admin', %s, %s, TRUE, %s)
            RETURNING id;
            """,
            (username, pw_hash, email, full_name, invited_by or "super_admin"),
        )
        new_user_id = cur.fetchone()[0]

        cur.execute(
            """
            UPDATE admin_invitations
            SET status = 'accepted', accepted_at = CURRENT_TIMESTAMP, created_user_id = %s
            WHERE id = %s;
            """,
            (new_user_id, inv_id),
        )
        conn.commit()

        record_audit_log(
            action="admin_created",
            target_type="user",
            target_id=str(new_user_id),
            details={"username": username, "email": email, "full_name": full_name, "invited_by": invited_by},
            actor={"id": new_user_id, "username": username, "role": "admin"},
        )

        return jsonify({
            "status": "success",
            "message": "Administrator account created successfully. You may now sign in at /admin-login.",
            "user": {"id": new_user_id, "username": username, "role": "admin", "email": email},
        }), 201
    except Exception as exc:
        conn.rollback()
        return jsonify({"error": "Failed to accept invitation", "detail": str(exc)}), 500
    finally:
        cur.close()
        conn.close()


# ── Audit Logs & System Monitoring ────────────────────────────────────────────

@super_admin_bp.route("/api/super-admin/audit-logs", methods=["GET"])
def get_audit_logs():
    """Return administrative and synchronization audit logs."""
    _, err = _authorize_super_admin()
    if err:
        return err

    limit = min(int(request.args.get("limit", 50)), 200)
    action_filter = request.args.get("action", "").strip()
    conn = _get_db()
    cur = conn.cursor()
    try:
        if action_filter:
            cur.execute(
                """
                SELECT id, actor_username, actor_role, action, target_type, target_id, details, ip_address, created_at
                FROM admin_audit_logs
                WHERE action = %s
                ORDER BY created_at DESC LIMIT %s;
                """,
                (action_filter, limit),
            )
        else:
            cur.execute(
                """
                SELECT id, actor_username, actor_role, action, target_type, target_id, details, ip_address, created_at
                FROM admin_audit_logs
                ORDER BY created_at DESC LIMIT %s;
                """,
                (limit,),
            )
        rows = cur.fetchall()
        logs = [
            {
                "id": r[0],
                "actor_username": r[1],
                "actor_role": r[2],
                "action": r[3],
                "target_type": r[4],
                "target_id": r[5],
                "details": r[6],
                "ip_address": r[7],
                "created_at": r[8].isoformat() if r[8] else None,
            }
            for r in rows
        ]
        return jsonify({"logs": logs}), 200
    finally:
        cur.close()
        conn.close()


@super_admin_bp.route("/api/super-admin/system-monitoring", methods=["GET"])
def system_monitoring():
    """Return live PostgreSQL, Redis, ChromaDB, ingestion, and scheduler health."""
    _, err = _authorize_super_admin()
    if err:
        return err

    import backend_api_original as _bao
    redis_client = getattr(_bao, "redis_conn", None)
    pg_ok = False
    pg_error = None
    ingestion_stats = {}
    failed_jobs = []

    conn = None
    try:
        conn = _get_db()
        cur = conn.cursor()
        cur.execute("SELECT 1;")
        pg_ok = True
        cur.execute(
            "SELECT status, COUNT(*) FROM document_ingestion_jobs GROUP BY status;"
        )
        ingestion_stats = {r[0]: r[1] for r in cur.fetchall()}
        cur.execute(
            """
            SELECT id, file_name, status, stage, error_message, created_at
            FROM document_ingestion_jobs
            WHERE status IN ('failed', 'quarantined')
            ORDER BY created_at DESC LIMIT 10;
            """
        )
        failed_jobs = [
            {
                "id": r[0],
                "file_name": r[1],
                "status": r[2],
                "stage": r[3],
                "error_message": r[4],
                "created_at": r[5].isoformat() if r[5] else None,
            }
            for r in cur.fetchall()
        ]
        cur.close()
    except Exception as exc:
        pg_error = str(exc)
    finally:
        if conn:
            conn.close()

    redis_ok = False
    try:
        if redis_client:
            redis_ok = bool(redis_client.ping())
    except Exception:
        redis_ok = False

    chroma_ok = False
    chroma_count = 0
    try:
        if _vector_db is not None:
            chroma_count = _vector_db._collection.count()
            chroma_ok = True
    except Exception:
        chroma_ok = False

    sync_status = _sync_service.get_status() if _sync_service else {}
    doc_stats = _document_manager.get_stats() if _document_manager else {}

    return jsonify({
        "postgresql": {"connected": pg_ok, "error": pg_error},
        "redis": {"connected": redis_ok},
        "chromadb": {"connected": chroma_ok, "chunk_count": chroma_count},
        "sync": sync_status,
        "documents": doc_stats,
        "ingestion_jobs": ingestion_stats,
        "failed_ingestion_jobs": failed_jobs,
    }), 200


# ── Privileged Sync Configuration & Review Endpoints ──────────────────────────

@super_admin_bp.route("/api/super-admin/sync/sources/<int:source_id>", methods=["PATCH"])
def update_sync_source(source_id: int):
    """Enable/disable a sync source or update check interval."""
    actor, err = _authorize_super_admin(require_csrf=True)
    if err:
        return err

    data = request.get_json(silent=True) or {}
    updates = []
    params = []
    changed = {}

    if "is_enabled" in data and isinstance(data["is_enabled"], bool):
        updates.append("is_enabled = %s")
        params.append(data["is_enabled"])
        changed["is_enabled"] = data["is_enabled"]
    if "check_interval_minutes" in data:
        mins = max(15, min(int(data["check_interval_minutes"]), 10080))
        updates.append("check_interval_minutes = %s")
        params.append(mins)
        changed["check_interval_minutes"] = mins

    if not updates:
        return jsonify({"error": "No valid fields to update."}), 400

    params.append(source_id)
    conn = _get_db()
    cur = conn.cursor()
    try:
        cur.execute(
            f"UPDATE document_sync_sources SET {', '.join(updates)} WHERE id = %s RETURNING id, name, is_enabled, check_interval_minutes;",
            tuple(params),
        )
        row = cur.fetchone()
        if not row:
            conn.rollback()
            return jsonify({"error": "Sync source not found."}), 404
        conn.commit()
        record_audit_log(
            action="sync_config_changed",
            target_type="sync_source",
            target_id=str(source_id),
            details={"name": row[1], **changed},
            actor=actor,
        )
        return jsonify({
            "status": "success",
            "source": {
                "id": row[0],
                "name": row[1],
                "is_enabled": row[2],
                "check_interval_minutes": row[3],
            },
        }), 200
    finally:
        cur.close()
        conn.close()


@super_admin_bp.route("/api/super-admin/sync/sources/<int:source_id>/run", methods=["POST"])
def run_individual_source_sync(source_id: int):
    """Manually trigger synchronization for a single official VJTI source."""
    actor, err = _authorize_super_admin(require_csrf=True)
    if err:
        return err

    if not _sync_service:
        return jsonify({"error": "Sync service not configured."}), 503

    sources = _sync_service.get_sources()
    target = next((s for s in sources if s["id"] == source_id), None)
    if not target:
        return jsonify({"error": "Sync source not found."}), 404

    res = _sync_service.sync_source(target["id"], target["source_url"], target["name"])
    record_audit_log(
        action="manual_sync_triggered",
        target_type="sync_source",
        target_id=str(source_id),
        details={"name": target["name"], "status": res.get("status")},
        actor=actor,
    )
    return jsonify(res), 200


@super_admin_bp.route("/api/super-admin/sync/reviews", methods=["GET"])
def list_sync_reviews():
    """List flagged data changes and recent version snapshots for review/revert."""
    _, err = _authorize_super_admin()
    if err:
        return err

    status_filter = request.args.get("status", "all").strip()
    conn = _get_db()
    cur = conn.cursor()
    try:
        if status_filter != "all":
            cur.execute(
                """
                SELECT id, target_table, source_url, change_type, status, summary,
                       previous_snapshot, proposed_snapshot, reviewed_by, reviewed_at, created_at
                FROM sync_change_reviews
                WHERE status = %s
                ORDER BY created_at DESC LIMIT 50;
                """,
                (status_filter,),
            )
        else:
            cur.execute(
                """
                SELECT id, target_table, source_url, change_type, status, summary,
                       previous_snapshot, proposed_snapshot, reviewed_by, reviewed_at, created_at
                FROM sync_change_reviews
                ORDER BY created_at DESC LIMIT 50;
                """
            )
        rows = cur.fetchall()
        reviews = [
            {
                "id": r[0],
                "target_table": r[1],
                "source_url": r[2],
                "change_type": r[3],
                "status": r[4],
                "summary": r[5],
                "previous_snapshot": r[6],
                "proposed_snapshot": r[7],
                "reviewed_by": r[8],
                "reviewed_at": r[9].isoformat() if r[9] else None,
                "created_at": r[10].isoformat() if r[10] else None,
            }
            for r in rows
        ]
        return jsonify({"reviews": reviews}), 200
    finally:
        cur.close()
        conn.close()


@super_admin_bp.route("/api/super-admin/sync/reviews/<int:review_id>/approve", methods=["POST"])
def approve_sync_review(review_id: int):
    """Approve a flagged change and apply its proposed snapshot to PostgreSQL."""
    actor, err = _authorize_super_admin(require_csrf=True)
    if err:
        return err

    if not _sync_service:
        return jsonify({"error": "Sync service not configured."}), 503

    res = _sync_service.apply_flagged_review(review_id, reviewed_by=actor["username"])
    if res.get("status") != "success":
        return jsonify(res), 400

    record_audit_log(
        action="flagged_change_approved",
        target_type="sync_change",
        target_id=str(review_id),
        details={"target_table": res.get("target_table")},
        actor=actor,
    )
    return jsonify(res), 200


@super_admin_bp.route("/api/super-admin/sync/reviews/<int:review_id>/reject", methods=["POST"])
def reject_sync_review(review_id: int):
    """Reject a flagged change without modifying existing campus data."""
    actor, err = _authorize_super_admin(require_csrf=True)
    if err:
        return err

    conn = _get_db()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            UPDATE sync_change_reviews
            SET status = 'rejected', reviewed_by = %s, reviewed_at = CURRENT_TIMESTAMP
            WHERE id = %s AND status = 'pending'
            RETURNING target_table;
            """,
            (actor["username"], review_id),
        )
        row = cur.fetchone()
        if not row:
            conn.rollback()
            return jsonify({"error": "Pending review not found."}), 404
        conn.commit()
        record_audit_log(
            action="flagged_change_rejected",
            target_type="sync_change",
            target_id=str(review_id),
            details={"target_table": row[0]},
            actor=actor,
        )
        return jsonify({"status": "success", "review_id": review_id}), 200
    finally:
        cur.close()
        conn.close()


@super_admin_bp.route("/api/super-admin/sync/reviews/<int:review_id>/revert", methods=["POST"])
def revert_sync_review(review_id: int):
    """Revert a previously applied snapshot back to its previous_snapshot."""
    actor, err = _authorize_super_admin(require_csrf=True)
    if err:
        return err

    if not _sync_service:
        return jsonify({"error": "Sync service not configured."}), 503

    res = _sync_service.revert_review_snapshot(review_id, reverted_by=actor["username"])
    if res.get("status") != "success":
        return jsonify(res), 400

    record_audit_log(
        action="table_reverted",
        target_type="sync_change",
        target_id=str(review_id),
        details={"target_table": res.get("target_table")},
        actor=actor,
    )
    return jsonify(res), 200
