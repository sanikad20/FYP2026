"""
manage_super_admin.py — Secure server-side CLI for creating or promoting Super Admin accounts.

Usage:
  python manage_super_admin.py create --username <username> --email <email> [--full-name "Name"]
  python manage_super_admin.py promote --username <existing_username>
  python manage_super_admin.py list

Never exposes promotion or Super Admin creation via public HTTP APIs.
"""

import os
import sys
import json
import getpass
import argparse
import psycopg2
from dotenv import load_dotenv
from werkzeug.security import generate_password_hash

load_dotenv()


def get_db_conn():
    return psycopg2.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=os.getenv("DB_PORT", "5432"),
        dbname=os.getenv("DB_NAME", "campus_chat"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD"),
    )


def _record_cli_audit(cur, action: str, target_id: str, details: dict):
    try:
        cur.execute(
            """
            INSERT INTO admin_audit_logs (actor_username, actor_role, action, target_type, target_id, details, ip_address)
            VALUES (%s, %s, %s, %s, %s, %s, %s);
            """,
            ("cli", "system_cli", action, "user", str(target_id), json.dumps(details), "127.0.0.1"),
        )
    except Exception:
        pass


def create_super_admin(username: str, email: str, full_name: str, password: str):
    if len(username) < 3:
        raise ValueError("Username must be at least 3 characters.")
    if len(password) < 8:
        raise ValueError("Super Admin password must be at least 8 characters.")
    if "@" not in email:
        raise ValueError("A valid official email address is required.")

    pw_hash = generate_password_hash(password)
    conn = get_db_conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id, role FROM users WHERE username = %s;", (username,))
        if cur.fetchone():
            raise ValueError(f"User '{username}' already exists. Use 'promote --username {username}' instead.")

        cur.execute(
            """
            INSERT INTO users (username, password_hash, role, email, full_name, is_active, created_by)
            VALUES (%s, %s, 'super_admin', %s, %s, TRUE, 'cli')
            RETURNING id, username, role, email;
            """,
            (username, pw_hash, email, full_name or username),
        )
        row = cur.fetchone()
        _record_cli_audit(cur, "super_admin_created_cli", str(row[0]), {"username": username, "email": email})
        conn.commit()
        print(f"[OK] Created Super Admin: id={row[0]}, username={row[1]}, role={row[2]}, email={row[3]}")
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def promote_to_super_admin(username: str):
    conn = get_db_conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id, role, is_active FROM users WHERE username = %s;", (username,))
        row = cur.fetchone()
        if not row:
            raise ValueError(f"User '{username}' not found.")

        uid, old_role, is_active = row
        if old_role == "super_admin" and is_active:
            print(f"[INFO] User '{username}' (id={uid}) is already an active super_admin.")
            return

        cur.execute(
            "UPDATE users SET role = 'super_admin', is_active = TRUE WHERE id = %s;",
            (uid,),
        )
        _record_cli_audit(
            cur,
            "role_changed",
            str(uid),
            {"username": username, "previous_role": old_role, "new_role": "super_admin", "via": "cli"},
        )
        conn.commit()
        print(f"[OK] Promoted '{username}' (id={uid}) from '{old_role}' to 'super_admin'.")
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def list_admins():
    conn = get_db_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT id, username, full_name, email, role, is_active, created_by, created_at "
        "FROM users WHERE role IN ('admin', 'super_admin') ORDER BY role DESC, id ASC;"
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    if not rows:
        print("No admin or super_admin accounts found.")
        return
    for r in rows:
        print(f"id={r[0]} | {r[1]} | {r[2] or '-'} | {r[3] or '-'} | role={r[4]} | active={r[5]} | by={r[6] or '-'}")


def main():
    parser = argparse.ArgumentParser(description="Campus Chat Super Admin CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_create = sub.add_parser("create", help="Create a new Super Admin account")
    p_create.add_argument("--username", required=True)
    p_create.add_argument("--email", required=True)
    p_create.add_argument("--full-name", default="")
    p_create.add_argument("--password-env", default="", help="Optional env var holding password for non-interactive setup")

    p_promote = sub.add_parser("promote", help="Promote an existing account to super_admin")
    p_promote.add_argument("--username", required=True)

    sub.add_parser("list", help="List existing admin and super_admin accounts")

    args = parser.parse_args()
    try:
        if args.command == "create":
            if args.password_env:
                pw = os.environ.get(args.password_env, "")
                if not pw:
                    raise ValueError(f"Environment variable {args.password_env} is empty or unset.")
            else:
                pw1 = getpass.getpass("Enter Super Admin password (min 8 chars): ")
                pw2 = getpass.getpass("Confirm Super Admin password: ")
                if pw1 != pw2:
                    raise ValueError("Passwords do not match.")
                pw = pw1
            create_super_admin(args.username.strip(), args.email.strip(), args.full_name.strip(), pw)
        elif args.command == "promote":
            promote_to_super_admin(args.username.strip())
        elif args.command == "list":
            list_admins()
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
