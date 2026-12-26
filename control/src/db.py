import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager

from . import config


ACTIVE_STATUSES = ("ready", "live")
INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
INVITE_LENGTH = 16


class InviteInvalidError(Exception):
    pass


def _connect() -> sqlite3.Connection:
    parent = os.path.dirname(config.DATABASE_PATH)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(config.DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def _db():
    conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _secret_key(label: str) -> bytes:
    return hmac.new(
        config.SESSION_SECRET.encode("utf-8"), label.encode("utf-8"), hashlib.sha256
    ).digest()


def normalize_invite_code(code: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (code or "").upper())


def hash_invite_code(code: str) -> str:
    normalized = normalize_invite_code(code)
    return hmac.new(
        _secret_key("invite-code"), normalized.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def _broadcast_dict(row: sqlite3.Row | dict | None) -> dict | None:
    return dict(row) if row is not None else None


def init_db() -> None:
    with _db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                username TEXT PRIMARY KEY,
                password_hash TEXT NOT NULL,
                salt TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                created_at REAL NOT NULL,
                disabled INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS broadcasts (
                id TEXT PRIMARY KEY,
                host_username TEXT NOT NULL,
                room TEXT NOT NULL UNIQUE,
                pin TEXT NOT NULL DEFAULT '',
                pin_hash TEXT,
                pin_enc TEXT,
                key_verifier TEXT,
                status TEXT NOT NULL,
                created_at REAL NOT NULL,
                started_at REAL,
                ended_at REAL,
                expires_at REAL
            );
            CREATE TABLE IF NOT EXISTS broadcast_media (
                broadcast_id TEXT PRIMARY KEY,
                camera_enabled INTEGER NOT NULL DEFAULT 1,
                mic_enabled INTEGER NOT NULL DEFAULT 1,
                filter_name TEXT NOT NULL DEFAULT 'none',
                aspect TEXT NOT NULL DEFAULT '16:9',
                crop INTEGER NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS viewer_sessions (
                stream_id TEXT NOT NULL,
                viewer_id TEXT NOT NULL,
                nickname TEXT NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY (stream_id, viewer_id)
            );
            CREATE TABLE IF NOT EXISTS bans (
                stream_id TEXT NOT NULL,
                viewer_id TEXT NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY (stream_id, viewer_id)
            );
            CREATE TABLE IF NOT EXISTS invites (
                id TEXT PRIMARY KEY,
                code_hash TEXT NOT NULL UNIQUE,
                code_prefix TEXT NOT NULL,
                created_by TEXT NOT NULL,
                created_at REAL NOT NULL,
                expires_at REAL,
                max_uses INTEGER NOT NULL,
                used_count INTEGER NOT NULL DEFAULT 0,
                revoked_at REAL,
                note TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS invite_redemptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                invite_id TEXT NOT NULL,
                code_prefix TEXT NOT NULL,
                username TEXT NOT NULL,
                redeemed_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS auth_throttle (
                scope TEXT NOT NULL,
                identity TEXT NOT NULL,
                fail_count INTEGER NOT NULL DEFAULT 0,
                last_fail_at REAL NOT NULL DEFAULT 0,
                locked_until REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (scope, identity)
            );
            """
        )

        # 旧版本遗留表包含明文能力 token / 邀请 token，直接清理
        conn.execute("DROP TABLE IF EXISTS settings")
        conn.execute("DROP TABLE IF EXISTS streams")

        user_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()
        }
        if "disabled" not in user_columns:
            conn.execute("ALTER TABLE users ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0")

        broadcast_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(broadcasts)").fetchall()
        }
        if "expires_at" not in broadcast_columns:
            conn.execute("ALTER TABLE broadcasts ADD COLUMN expires_at REAL")
        if "pin_hash" not in broadcast_columns:
            conn.execute("ALTER TABLE broadcasts ADD COLUMN pin_hash TEXT")
        if "pin_enc" not in broadcast_columns:
            conn.execute("ALTER TABLE broadcasts ADD COLUMN pin_enc TEXT")
        if "key_verifier" not in broadcast_columns:
            conn.execute("ALTER TABLE broadcasts ADD COLUMN key_verifier TEXT")

        # 旧版 6 位/4 位密码场次全部结束并清空遗留字段；新机制使用 session_id + URL Fragment 密钥
        now = time.time()
        conn.execute(
            "UPDATE broadcasts SET status = 'ended', ended_at = COALESCE(ended_at, ?) "
            "WHERE status IN ('ready', 'live') "
            "AND (pin_hash IS NOT NULL OR pin_enc IS NOT NULL OR (pin IS NOT NULL AND pin != '') "
            "OR key_verifier IS NULL)",
            (now,),
        )
        conn.execute(
            "UPDATE broadcasts SET pin = '', pin_hash = NULL, pin_enc = NULL "
            "WHERE (pin IS NOT NULL AND pin != '') OR pin_hash IS NOT NULL OR pin_enc IS NOT NULL"
        )
        conn.execute("DROP INDEX IF EXISTS idx_broadcasts_active_pin")
        conn.execute("DROP INDEX IF EXISTS idx_broadcasts_active_pin_hash")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_broadcasts_active_host "
            "ON broadcasts(host_username) WHERE status IN ('ready', 'live')"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_broadcasts_created ON broadcasts(created_at DESC)"
        )

        media_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(broadcast_media)").fetchall()
        }
        if "filter_name" not in media_columns:
            conn.execute(
                "ALTER TABLE broadcast_media ADD COLUMN filter_name TEXT NOT NULL DEFAULT 'none'"
            )
        if "aspect" not in media_columns:
            conn.execute(
                "ALTER TABLE broadcast_media ADD COLUMN aspect TEXT NOT NULL DEFAULT '16:9'"
            )
        if "crop" not in media_columns:
            conn.execute(
                "ALTER TABLE broadcast_media ADD COLUMN crop INTEGER NOT NULL DEFAULT 0"
            )


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=16384, r=8, p=1)
    return digest.hex(), salt


def verify_password(password: str, password_hash: str, salt: str) -> bool:
    calculated, _ = hash_password(password, salt)
    return hmac.compare_digest(calculated, password_hash)


def authenticate_user(username: str, password: str) -> dict | None:
    with _db() as conn:
        row = conn.execute(
            "SELECT username, password_hash, salt, role, created_at, disabled "
            "FROM users WHERE username = ?",
            (username,),
        ).fetchone()
    if row is None:
        return None
    if not verify_password(password, row["password_hash"], row["salt"]):
        return None
    return {
        "username": row["username"],
        "role": row["role"],
        "created_at": row["created_at"],
        "disabled": bool(row["disabled"]),
    }


def get_user(username: str) -> dict | None:
    with _db() as conn:
        row = conn.execute(
            "SELECT username, role, created_at, disabled FROM users WHERE username = ?",
            (username,),
        ).fetchone()
    if row is None:
        return None
    item = dict(row)
    item["disabled"] = bool(item["disabled"])
    return item


def create_user(username: str, password: str) -> dict | None:
    role = "super" if username == config.SUPER_USERNAME else "user"
    password_hash, salt = hash_password(password)
    created_at = time.time()
    try:
        with _db() as conn:
            conn.execute(
                "INSERT INTO users(username, password_hash, salt, role, created_at, disabled) "
                "VALUES (?, ?, ?, ?, ?, 0)",
                (username, password_hash, salt, role, created_at),
            )
    except sqlite3.IntegrityError:
        return None
    return {"username": username, "role": role, "created_at": created_at, "disabled": False}


def register_user(
    username: str, password: str, invite: dict | None = None
) -> tuple[str, dict | None]:
    role = "super" if username == config.SUPER_USERNAME else "user"
    password_hash, salt = hash_password(password)
    created_at = time.time()
    try:
        with _db() as conn:
            try:
                conn.execute(
                    "INSERT INTO users(username, password_hash, salt, role, created_at, disabled) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    (username, password_hash, salt, role, created_at),
                )
            except sqlite3.IntegrityError:
                return "username_exists", None
            if invite is not None:
                cursor = conn.execute(
                    "UPDATE invites SET used_count = used_count + 1 "
                    "WHERE id = ? AND revoked_at IS NULL AND used_count < max_uses "
                    "AND (expires_at IS NULL OR expires_at > ?)",
                    (invite["id"], created_at),
                )
                if cursor.rowcount != 1:
                    raise InviteInvalidError()
                conn.execute(
                    "INSERT INTO invite_redemptions(invite_id, code_prefix, username, redeemed_at) "
                    "VALUES (?, ?, ?, ?)",
                    (invite["id"], invite.get("code_prefix", ""), username, created_at),
                )
    except InviteInvalidError:
        return "invite_invalid", None
    return (
        "ok",
        {"username": username, "role": role, "created_at": created_at, "disabled": False},
    )


def has_super_user() -> bool:
    with _db() as conn:
        row = conn.execute("SELECT 1 FROM users WHERE role = 'super' LIMIT 1").fetchone()
    return row is not None


def set_user_role(username: str, role: str) -> bool:
    if role not in ("user", "host"):
        raise ValueError("invalid role")
    if username == config.SUPER_USERNAME:
        return False
    with _db() as conn:
        cursor = conn.execute(
            "UPDATE users SET role = ? WHERE username = ? AND role != 'super'",
            (role, username),
        )
        return cursor.rowcount > 0


def set_user_disabled(username: str, disabled: bool) -> dict | None:
    if username == config.SUPER_USERNAME:
        return None
    with _db() as conn:
        cursor = conn.execute(
            "UPDATE users SET disabled = ? WHERE username = ? AND role != 'super'",
            (int(disabled), username),
        )
        if cursor.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT username, role, created_at, disabled FROM users WHERE username = ?",
            (username,),
        ).fetchone()
    if row is None:
        return None
    item = dict(row)
    item["disabled"] = bool(item["disabled"])
    return item


def list_users() -> list[dict]:
    with _db() as conn:
        rows = conn.execute(
            "SELECT username, role, created_at, disabled FROM users "
            "ORDER BY created_at ASC, username ASC"
        ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["disabled"] = bool(item["disabled"])
        result.append(item)
    return result


def set_password(username: str, password: str) -> bool:
    password_hash, salt = hash_password(password)
    with _db() as conn:
        cursor = conn.execute(
            "UPDATE users SET password_hash = ?, salt = ? WHERE username = ?",
            (password_hash, salt, username),
        )
        return cursor.rowcount > 0


def delete_user_account(username: str, viewer_id: str) -> bool:
    """真正删除账号及该账号关联的直播场次、媒体状态、观众会话和黑名单数据。"""
    with _db() as conn:
        rows = conn.execute(
            "SELECT id FROM broadcasts WHERE host_username = ?", (username,)
        ).fetchall()
        broadcast_ids = [row["id"] for row in rows]
        if broadcast_ids:
            placeholders = ",".join("?" for _ in broadcast_ids)
            params = tuple(broadcast_ids)
            conn.execute(
                f"DELETE FROM broadcast_media WHERE broadcast_id IN ({placeholders})", params
            )
            conn.execute(
                f"DELETE FROM viewer_sessions WHERE stream_id IN ({placeholders})", params
            )
            conn.execute(
                f"DELETE FROM bans WHERE stream_id IN ({placeholders})", params
            )
            conn.execute("DELETE FROM broadcasts WHERE host_username = ?", (username,))
        conn.execute("DELETE FROM viewer_sessions WHERE viewer_id = ?", (viewer_id,))
        conn.execute("DELETE FROM bans WHERE viewer_id = ?", (viewer_id,))
        conn.execute("DELETE FROM auth_throttle WHERE identity = ?", (username,))
        invite_rows = conn.execute(
            "SELECT id FROM invites WHERE created_by = ?", (username,)
        ).fetchall()
        invite_ids = [row["id"] for row in invite_rows]
        if invite_ids:
            placeholders = ",".join("?" for _ in invite_ids)
            conn.execute(
                f"DELETE FROM invite_redemptions WHERE invite_id IN ({placeholders})",
                tuple(invite_ids),
            )
            conn.execute("DELETE FROM invites WHERE created_by = ?", (username,))
        conn.execute("DELETE FROM invite_redemptions WHERE username = ?", (username,))
        cursor = conn.execute("DELETE FROM users WHERE username = ?", (username,))
        return cursor.rowcount > 0


def _invite_public(row: sqlite3.Row | dict) -> dict:
    item = dict(row)
    item.pop("code_hash", None)
    return item


def _invite_code_display(normalized: str) -> str:
    return "-".join(normalized[i : i + 4] for i in range(0, len(normalized), 4))


def create_invite(
    created_by: str, max_uses: int, expires_at: float | None, note: str
) -> tuple[dict, str]:
    normalized = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(INVITE_LENGTH))
    code_hash = hash_invite_code(normalized)
    code_prefix = normalized[:4]
    invite_id = secrets.token_hex(8)
    created_at = time.time()
    with _db() as conn:
        conn.execute(
            "INSERT INTO invites("
            "id, code_hash, code_prefix, created_by, created_at, expires_at, max_uses, used_count, revoked_at, note"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, 0, NULL, ?)",
            (
                invite_id,
                code_hash,
                code_prefix,
                created_by,
                created_at,
                expires_at,
                max_uses,
                note,
            ),
        )
        row = conn.execute("SELECT * FROM invites WHERE id = ?", (invite_id,)).fetchone()
    return _invite_public(row), _invite_code_display(normalized)


def list_invites() -> list[dict]:
    with _db() as conn:
        rows = conn.execute("SELECT * FROM invites ORDER BY created_at DESC").fetchall()
        result = []
        for row in rows:
            item = _invite_public(row)
            redemptions = conn.execute(
                "SELECT username, redeemed_at FROM invite_redemptions "
                "WHERE invite_id = ? ORDER BY redeemed_at ASC",
                (row["id"],),
            ).fetchall()
            item["redemptions"] = [dict(r) for r in redemptions]
            result.append(item)
    return result


def find_valid_invite(code: str) -> dict | None:
    normalized = normalize_invite_code(code)
    if not normalized:
        return None
    code_hash = hash_invite_code(normalized)
    now = time.time()
    with _db() as conn:
        row = conn.execute("SELECT * FROM invites WHERE code_hash = ?", (code_hash,)).fetchone()
    if row is None:
        return None
    if row["revoked_at"] is not None:
        return None
    if row["used_count"] >= row["max_uses"]:
        return None
    if row["expires_at"] is not None and row["expires_at"] <= now:
        return None
    return _invite_public(row)


def revoke_invite(invite_id: str) -> bool:
    now = time.time()
    with _db() as conn:
        cursor = conn.execute(
            "UPDATE invites SET revoked_at = COALESCE(revoked_at, ?) WHERE id = ?",
            (now, invite_id),
        )
        return cursor.rowcount > 0


def destroy_invite(invite_id: str) -> bool:
    with _db() as conn:
        cursor = conn.execute("DELETE FROM invites WHERE id = ?", (invite_id,))
        return cursor.rowcount > 0


def throttle_remaining(scope: str, identity: str) -> float:
    now = time.time()
    with _db() as conn:
        row = conn.execute(
            "SELECT locked_until FROM auth_throttle WHERE scope = ? AND identity = ?",
            (scope, identity),
        ).fetchone()
    if row is None:
        return 0.0
    remaining = float(row["locked_until"] or 0.0) - now
    return remaining if remaining > 0 else 0.0


def record_throttle_failure(
    scope: str,
    identity: str,
    threshold: int,
    base_seconds: float,
    cap_seconds: float,
    window_seconds: float,
) -> float:
    now = time.time()
    with _db() as conn:
        row = conn.execute(
            "SELECT fail_count, last_fail_at FROM auth_throttle WHERE scope = ? AND identity = ?",
            (scope, identity),
        ).fetchone()
        if row is not None and now - float(row["last_fail_at"] or 0.0) <= window_seconds:
            count = int(row["fail_count"]) + 1
        else:
            count = 1
        delay = 0.0
        if count >= threshold:
            delay = min(cap_seconds, base_seconds * (2 ** (count - threshold)))
        locked_until = now + delay if delay > 0 else 0.0
        conn.execute(
            "INSERT INTO auth_throttle(scope, identity, fail_count, last_fail_at, locked_until) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(scope, identity) DO UPDATE SET "
            "fail_count = excluded.fail_count, last_fail_at = excluded.last_fail_at, "
            "locked_until = excluded.locked_until",
            (scope, identity, count, now, locked_until),
        )
    return delay


def clear_throttle(scope: str, identity: str) -> None:
    with _db() as conn:
        conn.execute(
            "DELETE FROM auth_throttle WHERE scope = ? AND identity = ?", (scope, identity)
        )


def enter_broadcast(host_username: str) -> tuple[dict, list[dict]]:
    """主播从首页进入直播：结束该主播之前的场次，并创建带新 session_id 的场次。"""
    now = time.time()
    with _db() as conn:
        old_rows = conn.execute(
            "SELECT * FROM broadcasts WHERE host_username = ? AND status IN ('ready', 'live')",
            (host_username,),
        ).fetchall()
        old = [dict(row) for row in old_rows]
        conn.execute(
            "UPDATE broadcasts SET status = 'ended', ended_at = ? "
            "WHERE host_username = ? AND status IN ('ready', 'live')",
            (now, host_username),
        )

        broadcast_id = secrets.token_urlsafe(16)
        room = f"live-{secrets.token_hex(6)}"
        expires_at = now + config.BROADCAST_TTL_SECONDS
        conn.execute(
            "INSERT INTO broadcasts("
            "id, host_username, room, pin, pin_hash, pin_enc, status, created_at, started_at, ended_at, expires_at"
            ") VALUES (?, ?, ?, '', NULL, NULL, 'ready', ?, NULL, NULL, ?)",
            (broadcast_id, host_username, room, now, expires_at),
        )
        row = conn.execute("SELECT * FROM broadcasts WHERE id = ?", (broadcast_id,)).fetchone()
    return dict(row), old


def get_broadcast_by_id(broadcast_id: str) -> dict | None:
    with _db() as conn:
        row = conn.execute("SELECT * FROM broadcasts WHERE id = ?", (broadcast_id,)).fetchone()
    return _broadcast_dict(row)


def get_host_broadcast(host_username: str, broadcast_id: str) -> dict | None:
    with _db() as conn:
        row = conn.execute(
            "SELECT * FROM broadcasts WHERE id = ? AND host_username = ?",
            (broadcast_id, host_username),
        ).fetchone()
    return _broadcast_dict(row)


def get_latest_broadcast_for_host(host_username: str) -> dict | None:
    with _db() as conn:
        row = conn.execute(
            "SELECT * FROM broadcasts WHERE host_username = ? "
            "ORDER BY (status IN ('ready', 'live')) DESC, created_at DESC LIMIT 1",
            (host_username,),
        ).fetchone()
    return _broadcast_dict(row)


def get_active_broadcast_for_host(host_username: str) -> dict | None:
    now = time.time()
    with _db() as conn:
        row = conn.execute(
            "SELECT * FROM broadcasts WHERE host_username = ? AND status IN ('ready', 'live') "
            "AND expires_at IS NOT NULL AND expires_at > ? "
            "ORDER BY created_at DESC LIMIT 1",
            (host_username, now),
        ).fetchone()
    return _broadcast_dict(row)


def get_active_broadcast_by_id(broadcast_id: str) -> dict | None:
    now = time.time()
    with _db() as conn:
        row = conn.execute(
            "SELECT * FROM broadcasts WHERE id = ? AND status IN ('ready', 'live') "
            "AND expires_at IS NOT NULL AND expires_at > ? LIMIT 1",
            (broadcast_id, now),
        ).fetchone()
    return _broadcast_dict(row)


def get_active_broadcast_by_room(room: str) -> dict | None:
    now = time.time()
    with _db() as conn:
        row = conn.execute(
            "SELECT * FROM broadcasts WHERE room = ? AND status IN ('ready', 'live') "
            "AND expires_at IS NOT NULL AND expires_at > ? LIMIT 1",
            (room, now),
        ).fetchone()
    return _broadcast_dict(row)


def expire_broadcasts() -> list[dict]:
    """结束所有已过期的活跃场次，返回被结束的场次用于关闭房间和通知。"""
    now = time.time()
    with _db() as conn:
        rows = conn.execute(
            "SELECT * FROM broadcasts WHERE status IN ('ready', 'live') "
            "AND (expires_at IS NULL OR expires_at <= ?)",
            (now,),
        ).fetchall()
        for row in rows:
            conn.execute(
                "UPDATE broadcasts SET status = 'ended', ended_at = ? "
                "WHERE id = ? AND status IN ('ready', 'live')",
                (now, row["id"]),
            )
    return [_broadcast_dict(row) for row in rows]


def set_key_verifier(broadcast_id: str, verifier: str) -> bool:
    now = time.time()
    with _db() as conn:
        cursor = conn.execute(
            "UPDATE broadcasts SET key_verifier = ? WHERE id = ? "
            "AND status IN ('ready', 'live') AND expires_at IS NOT NULL AND expires_at > ?",
            (verifier, broadcast_id, now),
        )
        return cursor.rowcount > 0


def get_media_state(broadcast_id: str) -> dict:
    with _db() as conn:
        row = conn.execute(
            "SELECT camera_enabled, mic_enabled, filter_name, aspect, crop "
            "FROM broadcast_media WHERE broadcast_id = ?",
            (broadcast_id,),
        ).fetchone()
    if row is None:
        return {
            "camera_enabled": True,
            "mic_enabled": True,
            "filter": "none",
            "aspect": "16:9",
            "crop": False,
        }
    return {
        "camera_enabled": bool(row["camera_enabled"]),
        "mic_enabled": bool(row["mic_enabled"]),
        "filter": row["filter_name"] or "none",
        "aspect": row["aspect"] or "16:9",
        "crop": bool(row["crop"]),
    }


def set_media_state(
    broadcast_id: str,
    camera_enabled: bool,
    mic_enabled: bool,
    filter_name: str = "none",
    aspect: str = "16:9",
    crop: bool = False,
) -> None:
    with _db() as conn:
        conn.execute(
            "INSERT INTO broadcast_media("
            "broadcast_id, camera_enabled, mic_enabled, filter_name, aspect, crop, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(broadcast_id) DO UPDATE SET "
            "camera_enabled = excluded.camera_enabled, mic_enabled = excluded.mic_enabled, "
            "filter_name = excluded.filter_name, aspect = excluded.aspect, crop = excluded.crop, "
            "updated_at = excluded.updated_at",
            (
                broadcast_id,
                int(camera_enabled),
                int(mic_enabled),
                filter_name,
                aspect,
                int(crop),
                time.time(),
            ),
        )


def has_active_broadcasts() -> bool:
    now = time.time()
    with _db() as conn:
        row = conn.execute(
            "SELECT 1 FROM broadcasts WHERE status IN ('ready', 'live') "
            "AND expires_at IS NOT NULL AND expires_at > ? LIMIT 1",
            (now,),
        ).fetchone()
    return row is not None


def set_broadcast_live(broadcast_id: str) -> dict | None:
    """开始或重新开始推流：有效场次进入 live，并将观看场次有效期续到 now + TTL。"""
    now = time.time()
    expires_at = now + config.BROADCAST_TTL_SECONDS
    with _db() as conn:
        row = conn.execute("SELECT * FROM broadcasts WHERE id = ?", (broadcast_id,)).fetchone()
        if row is None:
            return None
        if row["status"] == "ready":
            conn.execute(
                "UPDATE broadcasts SET status = 'live', started_at = COALESCE(started_at, ?), "
                "expires_at = ? WHERE id = ? AND status = 'ready' "
                "AND expires_at IS NOT NULL AND expires_at > ?",
                (now, expires_at, broadcast_id, now),
            )
            row = conn.execute("SELECT * FROM broadcasts WHERE id = ?", (broadcast_id,)).fetchone()
        elif row["status"] == "live":
            conn.execute(
                "UPDATE broadcasts SET expires_at = ? WHERE id = ? AND status = 'live' "
                "AND expires_at IS NOT NULL AND expires_at > ?",
                (expires_at, broadcast_id, now),
            )
            row = conn.execute("SELECT * FROM broadcasts WHERE id = ?", (broadcast_id,)).fetchone()
        if row is None:
            return None
        result = _broadcast_dict(row)
        if result["status"] in ("ready", "live"):
            if result["expires_at"] is None or result["expires_at"] <= now:
                return None
        return result


def pause_broadcast(broadcast_id: str) -> dict | None:
    with _db() as conn:
        row = conn.execute("SELECT * FROM broadcasts WHERE id = ?", (broadcast_id,)).fetchone()
        if row is None:
            return None
        if row["status"] == "live":
            conn.execute(
                "UPDATE broadcasts SET status = 'ready' WHERE id = ? AND status = 'live'",
                (broadcast_id,),
            )
            row = conn.execute("SELECT * FROM broadcasts WHERE id = ?", (broadcast_id,)).fetchone()
    return _broadcast_dict(row)


def end_active_broadcasts_for_host(
    host_username: str, broadcast_id: str | None = None
) -> list[dict]:
    now = time.time()
    with _db() as conn:
        if broadcast_id:
            rows = conn.execute(
                "SELECT * FROM broadcasts WHERE id = ? AND host_username = ? "
                "AND status IN ('ready', 'live')",
                (broadcast_id, host_username),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM broadcasts WHERE host_username = ? AND status IN ('ready', 'live')",
                (host_username,),
            ).fetchall()
        for row in rows:
            conn.execute(
                "UPDATE broadcasts SET status = 'ended', ended_at = ? WHERE id = ?",
                (now, row["id"]),
            )
    return [_broadcast_dict(row) for row in rows]


def get_viewer_session(stream_id: str, viewer_id: str) -> dict | None:
    with _db() as conn:
        row = conn.execute(
            "SELECT * FROM viewer_sessions WHERE stream_id = ? AND viewer_id = ?",
            (stream_id, viewer_id),
        ).fetchone()
    return dict(row) if row else None


def upsert_viewer_session(stream_id: str, viewer_id: str, nickname: str) -> None:
    with _db() as conn:
        conn.execute(
            "INSERT INTO viewer_sessions(stream_id, viewer_id, nickname, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(stream_id, viewer_id) DO UPDATE SET nickname = excluded.nickname",
            (stream_id, viewer_id, nickname, time.time()),
        )


def is_banned(stream_id: str, viewer_id: str) -> bool:
    with _db() as conn:
        row = conn.execute(
            "SELECT 1 FROM bans WHERE stream_id = ? AND viewer_id = ?", (stream_id, viewer_id)
        ).fetchone()
    return row is not None


def ban_viewer(stream_id: str, viewer_id: str) -> None:
    with _db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO bans(stream_id, viewer_id, created_at) VALUES (?, ?, ?)",
            (stream_id, viewer_id, time.time()),
        )


def list_bans(stream_id: str) -> list[dict]:
    with _db() as conn:
        rows = conn.execute(
            "SELECT b.viewer_id, b.created_at, COALESCE(v.nickname, '观众') AS nickname "
            "FROM bans b LEFT JOIN viewer_sessions v "
            "ON v.stream_id = b.stream_id AND v.viewer_id = b.viewer_id "
            "WHERE b.stream_id = ? ORDER BY b.created_at DESC",
            (stream_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def unban_viewer(stream_id: str, viewer_id: str) -> bool:
    with _db() as conn:
        cursor = conn.execute(
            "DELETE FROM bans WHERE stream_id = ? AND viewer_id = ?",
            (stream_id, viewer_id),
        )
        return cursor.rowcount > 0
