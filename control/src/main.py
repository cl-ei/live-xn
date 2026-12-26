import asyncio
import hashlib
import hmac
import json
import math
import re
import secrets
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from pydantic import BaseModel
from starlette.middleware.sessions import SessionMiddleware

from . import config, db, livekit_service
from .ws import Client, RoomManager

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
WS_TOKEN_MAX_AGE = 86400 * 7
ws_serializer = URLSafeTimedSerializer(config.SESSION_SECRET, salt="live-xn-ws")
manager = RoomManager()


class ApiError(Exception):
    def __init__(self, code: int, msg: str = "请求失败"):
        self.code = code
        self.msg = msg


def api_ok(data=None, msg: str = "ok") -> dict:
    return {"code": 0, "msg": msg, "data": data}


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    task = asyncio.create_task(expiry_loop())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="live-xn control plane", lifespan=lifespan)
app.add_middleware(
    SessionMiddleware,
    secret_key=config.SESSION_SECRET,
    same_site="lax",
    https_only=config.SESSION_HTTPS_ONLY,
)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.exception_handler(ApiError)
async def handle_api_error(_: Request, exc: ApiError):
    return JSONResponse(
        status_code=200,
        content={"code": exc.code, "msg": exc.msg, "data": None},
    )


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, _: RequestValidationError):
    if request.url.path.startswith("/api/"):
        return JSONResponse(
            status_code=200,
            content={"code": 400, "msg": "请求参数不合法", "data": None},
        )
    return JSONResponse(
        status_code=422,
        content={"code": 422, "msg": "请求参数不合法", "data": None},
    )


class LoginRequest(BaseModel):
    username: str
    password: str


class RegisterRequest(BaseModel):
    username: str
    password: str
    invite_code: str = ""


class UserDisabledRequest(BaseModel):
    username: str
    disabled: bool


class InviteCreateRequest(BaseModel):
    max_uses: int = 1
    expires_in_hours: int | None = None
    note: str = ""


class JoinRequest(BaseModel):
    nickname: str
    key_verifier: str = ""


class E2EEVerifierRequest(BaseModel):
    verifier: str


class KickRequest(BaseModel):
    viewer_id: str


class RoleRequest(BaseModel):
    username: str
    role: str


class MediaStateRequest(BaseModel):
    camera_enabled: bool
    mic_enabled: bool
    filter: str = "none"
    aspect: str = "16:9"
    crop: bool = False


class PasswordChangeRequest(BaseModel):
    current_password: str
    new_password: str


class DeleteAccountRequest(BaseModel):
    password: str


FILTER_NAMES = {"none", "warm", "cool", "mono", "retro", "vivid", "soft"}
ASPECT_RATIOS = {"16:9", "9:16", "1:1"}


USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")

# (触发失败次数阈值, 首次退避秒数, 最大退避秒数, 统计窗口秒数)
LOGIN_THROTTLE = (5, 5.0, 900.0, 3600.0)


def ensure_not_throttled(scope: str, identity: str) -> None:
    remaining = db.throttle_remaining(scope, identity)
    if remaining > 0:
        raise ApiError(429, f"尝试过于频繁，请 {math.ceil(remaining)} 秒后重试")


def record_throttle_failure(scope: str, identity: str, policy: tuple[int, float, float, float]) -> None:
    db.record_throttle_failure(scope, identity, *policy)


def is_host_user(user: dict) -> bool:
    return user["role"] in ("host", "super")


def public_base(request: Request) -> str:
    return config.PUBLIC_BASE_URL or str(request.base_url).rstrip("/")


def safe_next(next_path: str | None) -> str:
    if next_path and next_path.startswith("/") and not next_path.startswith("//"):
        return next_path
    return "/"


def login_redirect(request: Request) -> RedirectResponse:
    next_path = request.url.path
    if request.url.query:
        next_path += "?" + request.url.query
    return RedirectResponse(f"/login?next={quote(next_path, safe='')}", status_code=302)


def viewer_id_for_user(user: dict) -> str:
    """同一注册账号使用稳定 viewer_id，换浏览器或清 Cookie 不会变成新观众。"""
    digest = hashlib.sha256(user["username"].encode("utf-8")).hexdigest()[:24]
    return f"user-{digest}"


def current_user(request: Request) -> dict | None:
    username = request.session.get("user")
    if not username:
        return None
    user = db.get_user(str(username))
    if user is None or user.get("disabled"):
        request.session.clear()
        return None
    return user


def require_login(request: Request) -> dict:
    user = current_user(request)
    if user is None:
        raise ApiError(401, "请先登录")
    return user


def require_host(request: Request) -> dict:
    user = require_login(request)
    if not is_host_user(user):
        raise ApiError(403, "当前账号暂无开播权限")
    return user


def require_super(request: Request) -> dict:
    user = require_login(request)
    if user["role"] != "super":
        raise ApiError(403, "无权访问")
    return user


def page(name: str) -> FileResponse:
    return FileResponse(STATIC_DIR / name, media_type="text/html", headers={"Cache-Control": "no-store"})


def watch_url(request: Request, session_id: str) -> str:
    return f"{public_base(request)}/watch/{session_id}"


def host_payload(request: Request, broadcast: dict) -> dict:
    active = broadcast["status"] in db.ACTIVE_STATUSES
    ws_token = ""
    if active:
        ws_token = ws_serializer.dumps(
            {
                "role": "host",
                "room": broadcast["room"],
                "broadcast_id": broadcast["id"],
                "viewer_id": f"host:{broadcast['host_username']}",
                "nickname": broadcast["host_username"],
            }
        )
    return {
        "session_id": broadcast["id"],
        "status": broadcast["status"],
        "active": active,
        "live": broadcast["status"] == "live",
        "room": broadcast["room"] if active else "",
        "watch_url": watch_url(request, broadcast["id"]) if active else "",
        "ws_token": ws_token,
        "created_at": broadcast["created_at"],
        "started_at": broadcast["started_at"],
        "ended_at": broadcast["ended_at"],
        "expires_at": broadcast.get("expires_at") if active else None,
    }


def host_broadcast(user: dict, session_id: str | None) -> dict | None:
    if session_id:
        return db.get_host_broadcast(user["username"], session_id)
    return db.get_latest_broadcast_for_host(user["username"])


async def close_broadcast_rooms(broadcasts: list[dict]) -> None:
    for broadcast in broadcasts:
        room = broadcast["room"]
        await manager.close_room(room)
        try:
            await livekit_service.delete_room(room)
        except Exception:
            pass


async def disconnect_account_everywhere(
    username: str, viewer_id: str, message_type: str
) -> None:
    active_sessions = db.end_active_broadcasts_for_host(username)
    await close_broadcast_rooms(active_sessions)
    viewer_rooms = await manager.remove_viewer_everywhere(viewer_id, message_type=message_type)
    for room in viewer_rooms:
        try:
            await livekit_service.remove_participant(room, viewer_id)
        except Exception:
            pass


async def sweep_expired_broadcasts() -> list[dict]:
    expired = db.expire_broadcasts()
    if expired:
        await close_broadcast_rooms(expired)
    return expired


async def expiry_loop() -> None:
    while True:
        try:
            await sweep_expired_broadcasts()
        except Exception:
            pass
        await asyncio.sleep(20)


@app.get("/healthz", response_class=PlainTextResponse)
async def healthz() -> str:
    return "ok\n"


@app.get("/login")
async def login_page(request: Request):
    if current_user(request):
        return RedirectResponse(safe_next(request.query_params.get("next")), status_code=302)
    return page("login.html")


@app.get("/register")
async def register_page(request: Request):
    if current_user(request):
        return RedirectResponse("/", status_code=302)
    return page("register.html")


@app.get("/")
async def index_page(request: Request):
    if not current_user(request):
        return RedirectResponse("/login", status_code=302)
    return page("index.html")


@app.post("/api/register")
async def register(request: Request, body: RegisterRequest):
    username = body.username.strip()
    if not USERNAME_RE.fullmatch(username):
        raise ApiError(400, "用户名需为 3-32 位字母、数字、下划线、点或连字符")
    if username != config.SUPER_USERNAME and username.lower() == config.SUPER_USERNAME:
        raise ApiError(400, "该用户名不可用")
    if len(body.password) < 6 or len(body.password) > 128:
        raise ApiError(400, "密码长度需为 6-128 个字符")

    bootstrap_super = username == config.SUPER_USERNAME and not db.has_super_user()
    invite = None
    if not bootstrap_super:
        invite = db.find_valid_invite(body.invite_code)
        if invite is None:
            raise ApiError(400, "邀请码无效、已用完或已撤销")

    status, user = db.register_user(username, body.password, invite)
    if status == "username_exists":
        raise ApiError(409, "用户名已存在")
    if status == "invite_invalid":
        raise ApiError(400, "邀请码无效、已用完或已撤销")
    if user is None:
        raise ApiError(400, "注册失败")
    request.session["user"] = username
    return api_ok({"username": user["username"], "role": user["role"]}, "注册成功")


@app.post("/api/login")
async def login(request: Request, body: LoginRequest):
    username = body.username.strip()
    existing = db.get_user(username)
    if existing is not None:
        ensure_not_throttled("login", username)
    user = db.authenticate_user(username, body.password)
    if user is None:
        if existing is not None:
            record_throttle_failure("login", username, LOGIN_THROTTLE)
        raise ApiError(401, "用户名或密码错误")
    if user.get("disabled"):
        db.clear_throttle("login", username)
        raise ApiError(403, "账号已被停用")
    db.clear_throttle("login", username)
    request.session["user"] = user["username"]
    return api_ok({"username": user["username"], "role": user["role"]}, "登录成功")


@app.post("/api/logout")
async def logout(request: Request):
    request.session.clear()
    return api_ok()


@app.get("/account")
async def account_page(request: Request):
    if current_user(request) is None:
        return login_redirect(request)
    return page("account.html")


@app.post("/api/account/password")
async def change_password(request: Request, body: PasswordChangeRequest):
    user = require_login(request)
    username = user["username"]
    ensure_not_throttled("login", username)
    if db.authenticate_user(username, body.current_password) is None:
        record_throttle_failure("login", username, LOGIN_THROTTLE)
        raise ApiError(403, "当前密码错误")
    db.clear_throttle("login", username)
    if len(body.new_password) < 6 or len(body.new_password) > 128:
        raise ApiError(400, "新密码长度需为 6-128 个字符")
    if body.new_password == body.current_password:
        raise ApiError(400, "新密码不能与当前密码相同")
    if not db.set_password(username, body.new_password):
        raise ApiError(404, "账号不存在")
    return api_ok({"username": username}, "密码修改成功")


@app.post("/api/account/delete")
async def delete_account(request: Request, body: DeleteAccountRequest):
    user = require_login(request)
    username = user["username"]
    ensure_not_throttled("login", username)
    if db.authenticate_user(username, body.password) is None:
        record_throttle_failure("login", username, LOGIN_THROTTLE)
        raise ApiError(403, "密码错误，无法注销账号")
    db.clear_throttle("login", username)

    viewer_id = viewer_id_for_user(user)
    # 先结束该账号作为主播的活跃场次，再断开其作为观众的其他观看连接
    await disconnect_account_everywhere(username, viewer_id, "account_deleted")

    if not db.delete_user_account(username, viewer_id):
        raise ApiError(404, "账号不存在或已注销")
    request.session.clear()
    return api_ok({"deleted": True}, "账号已注销")


@app.get("/api/me")
async def me(request: Request):
    user = current_user(request)
    if not user:
        return api_ok({"logged_in": False})
    is_host = is_host_user(user)
    return api_ok(
        {
            "logged_in": True,
            "username": user["username"],
            "role": user["role"],
            "is_host": is_host,
            "is_super": user["role"] == "super",
            "upstream_url": "/upstream" if is_host else None,
        }
    )


@app.get("/admin")
async def admin_page(request: Request):
    user = current_user(request)
    if user is None:
        return RedirectResponse(f"/login?next={quote('/admin', safe='')}", status_code=302)
    if user["role"] != "super":
        raise HTTPException(status_code=403, detail="无权访问")
    return page("admin.html")


@app.get("/api/admin/users")
async def admin_users(request: Request):
    require_super(request)
    return api_ok({"users": db.list_users(), "super_username": config.SUPER_USERNAME})


@app.post("/api/admin/users/role")
async def admin_set_role(request: Request, body: RoleRequest):
    require_super(request)
    username = body.username.strip()
    if username == config.SUPER_USERNAME:
        raise ApiError(400, "不能修改超级用户的角色")
    if body.role not in ("user", "host"):
        raise ApiError(400, "角色只能是 user 或 host")
    if not db.set_user_role(username, body.role):
        raise ApiError(404, "用户不存在或不可修改")
    return api_ok({"username": username, "role": body.role}, "角色已更新")


@app.post("/api/admin/users/disabled")
async def admin_set_disabled(request: Request, body: UserDisabledRequest):
    require_super(request)
    username = body.username.strip()
    if username == config.SUPER_USERNAME:
        raise ApiError(400, "不能停用超级用户")
    updated = db.set_user_disabled(username, body.disabled)
    if updated is None:
        raise ApiError(404, "用户不存在或不可修改")
    if body.disabled:
        await disconnect_account_everywhere(username, viewer_id_for_user(updated), "account_disabled")
    db.clear_throttle("login", username)
    return api_ok({"username": username, "disabled": body.disabled}, "用户状态已更新")


@app.get("/api/admin/invites")
async def admin_invites(request: Request):
    require_super(request)
    return api_ok({"invites": db.list_invites()})


@app.post("/api/admin/invites")
async def admin_create_invite(request: Request, body: InviteCreateRequest):
    super_user = require_super(request)
    if body.max_uses < 1 or body.max_uses > 1000:
        raise ApiError(400, "使用次数需为 1-1000")
    expires_at = None
    if body.expires_in_hours is not None:
        if body.expires_in_hours < 1 or body.expires_in_hours > 24 * 365:
            raise ApiError(400, "有效期无效")
        expires_at = time.time() + body.expires_in_hours * 3600
    note = body.note.strip()
    if len(note) > 100:
        raise ApiError(400, "备注最多 100 个字符")
    invite, code = db.create_invite(super_user["username"], body.max_uses, expires_at, note)
    data = dict(invite)
    data["code"] = code
    return api_ok(data, "邀请码已创建，请立即保存，页面刷新后不再显示完整邀请码")


@app.post("/api/admin/invites/{invite_id}/revoke")
async def admin_revoke_invite(invite_id: str, request: Request):
    require_super(request)
    if not db.revoke_invite(invite_id):
        raise ApiError(404, "邀请码不存在")
    return api_ok({"id": invite_id}, "邀请码已撤销")


@app.post("/api/admin/invites/{invite_id}/destroy")
async def admin_destroy_invite(invite_id: str, request: Request):
    require_super(request)
    if not db.destroy_invite(invite_id):
        raise ApiError(404, "邀请码不存在")
    return api_ok({"id": invite_id}, "邀请码已销毁")


@app.get("/upstream")
async def upstream_page(request: Request):
    user = current_user(request)
    if user is None:
        return RedirectResponse(f"/login?next={quote('/upstream', safe='')}", status_code=302)
    if not is_host_user(user):
        raise HTTPException(status_code=403, detail="当前账号暂无开播权限")
    return page("upstream.html")


@app.get("/watch")
async def watch_page():
    # 观看页需要先由前端保留 URL Fragment 中的密钥，再检查登录并跳转
    return page("watch.html")


@app.get("/watch/{session_id}")
async def watch_page_with_session(session_id: str):
    return page("watch.html")


@app.post("/api/host/enter")
async def host_enter(request: Request):
    """从首页主动进入直播：结束该主播当前场次并创建新的观看链接场次。"""
    user = require_host(request)
    await sweep_expired_broadcasts()
    session, old_sessions = db.enter_broadcast(user["username"])
    await close_broadcast_rooms(old_sessions)
    data = host_payload(request, session)
    data.update({"viewers": [], "count": 0, "bans": [], "created": True})
    return api_ok(data, "直播场次已创建")


@app.post("/api/host/session")
async def host_session(request: Request):
    """推流页加载/刷新：有效期内复用当前场次，否则才创建新场次。"""
    user = require_host(request)
    await sweep_expired_broadcasts()
    session = db.get_active_broadcast_for_host(user["username"])
    created = session is None
    if created:
        session, old_sessions = db.enter_broadcast(user["username"])
        await close_broadcast_rooms(old_sessions)
    viewers = manager.viewers(session["room"])
    data = host_payload(request, session)
    data.update(
        {
            "viewers": viewers,
            "count": len(viewers),
            "bans": db.list_bans(session["id"]),
            "created": created,
        }
    )
    return api_ok(data, "直播场次已就绪")


@app.get("/api/host/state")
async def host_state(request: Request, session_id: str | None = None):
    user = require_host(request)
    await sweep_expired_broadcasts()
    broadcast = host_broadcast(user, session_id)
    if broadcast is None:
        return api_ok(
            {
                "session_id": session_id or "",
                "status": "ended",
                "active": False,
                "live": False,
                "room": "",
                "watch_url": "",
                "viewers": [],
                "count": 0,
                "bans": [],
            }
        )
    active = broadcast["status"] in db.ACTIVE_STATUSES
    viewers = manager.viewers(broadcast["room"]) if active else []
    bans = db.list_bans(broadcast["id"]) if active else []
    data = host_payload(request, broadcast)
    data.update({"viewers": viewers, "count": len(viewers), "bans": bans})
    return api_ok(data)


@app.post("/api/host/stream/start")
async def start_stream(request: Request, session_id: str | None = None):
    user = require_host(request)
    await sweep_expired_broadcasts()
    broadcast = host_broadcast(user, session_id)
    if broadcast is None or broadcast["status"] not in db.ACTIVE_STATUSES:
        raise ApiError(410, "直播场次已失效，请刷新页面重新进入直播页")

    try:
        await livekit_service.ensure_room(broadcast["room"])
    except Exception as exc:
        raise ApiError(502, "直播服务暂时不可用，请稍后重试") from exc

    session = db.set_broadcast_live(broadcast["id"])
    if session is None or session["status"] != "live":
        await sweep_expired_broadcasts()
        raise ApiError(410, "直播场次已过期或失效，请刷新页面重新进入直播页")

    host_token = livekit_service.make_token(
        f"host-{user['username']}", user["username"], session["room"], can_publish=True
    )
    await manager.broadcast(session["room"], {"type": "stream_started"})
    viewers = manager.viewers(session["room"])
    data = host_payload(request, session)
    data.update(
        {
            "livekit_url": config.LIVEKIT_PUBLIC_URL,
            "host_token": host_token,
            "viewers": viewers,
            "count": len(viewers),
            "bans": db.list_bans(session["id"]),
        }
    )
    return api_ok(data, "直播已开始")


@app.post("/api/host/stream/end")
async def end_stream(request: Request, session_id: str | None = None):
    user = require_host(request)
    ended = db.end_active_broadcasts_for_host(user["username"], session_id)
    await close_broadcast_rooms(ended)
    broadcast = host_broadcast(user, session_id)
    if broadcast is None:
        data = {
            "session_id": session_id or "",
            "status": "ended",
            "active": False,
            "live": False,
            "room": "",
            "watch_url": "",
        }
    else:
        data = host_payload(request, broadcast)
    data.update({"viewers": [], "count": 0, "bans": []})
    return api_ok(data, "直播已结束")


@app.post("/api/host/pause")
async def pause_stream(request: Request, session_id: str | None = None):
    user = require_host(request)
    broadcast = host_broadcast(user, session_id)
    if broadcast is not None and broadcast["status"] == "live":
        updated = db.pause_broadcast(broadcast["id"])
        if updated is not None:
            await manager.broadcast(updated["room"], {"type": "stream_paused"})
    return api_ok()


@app.post("/api/host/e2ee")
async def set_e2ee_verifier(
    request: Request,
    body: E2EEVerifierRequest,
    session_id: str | None = None,
):
    user = require_host(request)
    broadcast = host_broadcast(user, session_id)
    if broadcast is None or broadcast["status"] not in db.ACTIVE_STATUSES:
        raise ApiError(404, "当前直播场次不存在")
    verifier = body.verifier.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", verifier):
        raise ApiError(400, "无效的密钥校验值")
    if not db.set_key_verifier(broadcast["id"], verifier):
        raise ApiError(410, "直播场次已失效，请刷新页面")
    return api_ok({"ok": True})


@app.post("/api/host/media-state")
async def update_media_state(
    request: Request, body: MediaStateRequest, session_id: str | None = None
):
    user = require_host(request)
    broadcast = host_broadcast(user, session_id)
    if broadcast is None or broadcast["status"] not in db.ACTIVE_STATUSES:
        raise ApiError(404, "当前直播场次不存在")
    if body.filter not in FILTER_NAMES:
        raise ApiError(400, "无效的滤镜")
    if body.aspect not in ASPECT_RATIOS:
        raise ApiError(400, "无效的画面比例")
    db.set_media_state(
        broadcast["id"],
        body.camera_enabled,
        body.mic_enabled,
        body.filter,
        body.aspect,
        body.crop,
    )
    state = {
        "camera_enabled": body.camera_enabled,
        "mic_enabled": body.mic_enabled,
        "filter": body.filter,
        "aspect": body.aspect,
        "crop": body.crop,
    }
    await manager.broadcast(broadcast["room"], {"type": "host_media", **state})
    return api_ok(state)


@app.post("/api/host/kick")
async def kick_viewer(request: Request, body: KickRequest, session_id: str | None = None):
    user = require_host(request)
    broadcast = host_broadcast(user, session_id)
    if broadcast is None or broadcast["status"] not in db.ACTIVE_STATUSES:
        raise ApiError(404, "当前没有直播")
    viewer_id = body.viewer_id.strip()
    if not viewer_id:
        raise ApiError(400, "无效的观众")
    db.ban_viewer(broadcast["id"], viewer_id)
    await manager.kick(broadcast["room"], viewer_id)
    try:
        await livekit_service.remove_participant(broadcast["room"], viewer_id)
    except Exception:
        pass
    return api_ok()


@app.post("/api/host/unban")
async def unban_viewer(request: Request, body: KickRequest, session_id: str | None = None):
    user = require_host(request)
    broadcast = host_broadcast(user, session_id)
    if broadcast is None or broadcast["status"] not in db.ACTIVE_STATUSES:
        raise ApiError(404, "当前没有直播")
    viewer_id = body.viewer_id.strip()
    if not viewer_id:
        raise ApiError(400, "无效的观众")
    db.unban_viewer(broadcast["id"], viewer_id)
    return api_ok({"viewer_id": viewer_id})


@app.get("/api/watch/{session_id}")
async def watch_info(
    session_id: str,
    request: Request,
    x_e2ee_verifier: str | None = Header(default=None, alias="X-E2EE-Verifier"),
):
    require_login(request)
    await sweep_expired_broadcasts()
    session = db.get_active_broadcast_by_id(session_id)
    if session is None:
        raise ApiError(410, "直播已结束或观看链接无效")
    stored = session.get("key_verifier")
    if not stored:
        raise ApiError(409, "直播尚未准备好，请稍后重试")
    supplied = (x_e2ee_verifier or "").strip().lower()
    if not supplied or not hmac.compare_digest(stored, supplied):
        raise ApiError(412, "加密密钥不正确或观看链接已损坏")
    return api_ok({"valid": True, "live": session["status"] == "live"})


@app.post("/api/watch/{session_id}")
async def join_watch(session_id: str, request: Request, body: JoinRequest):
    user = require_login(request)
    await sweep_expired_broadcasts()
    session = db.get_active_broadcast_by_id(session_id)
    if session is None:
        raise ApiError(410, "直播已结束或观看链接无效")
    stored = session.get("key_verifier")
    if not stored:
        raise ApiError(409, "直播尚未准备好，请稍后重试")
    supplied = (body.key_verifier or "").strip().lower()
    if not supplied or not hmac.compare_digest(stored, supplied):
        raise ApiError(412, "加密密钥不正确或观看链接已损坏")

    viewer_id = viewer_id_for_user(user)
    request.session["viewer_id"] = viewer_id

    if db.is_banned(session["id"], viewer_id):
        raise ApiError(403, "你已被禁止进入该直播间")

    nickname = body.nickname.strip()
    if not nickname or len(nickname) > 24:
        raise ApiError(400, "昵称长度需为 1-24 个字符")
    nickname = "".join(ch for ch in nickname if ch.isprintable())[:24] or "观众"

    try:
        await livekit_service.ensure_room(session["room"])
    except Exception as exc:
        raise ApiError(502, "直播服务暂时不可用，请稍后重试") from exc

    # LiveKit 调用期间主播可能已结束或者场次过期
    session = db.get_active_broadcast_by_id(session_id)
    if session is None:
        await sweep_expired_broadcasts()
        raise ApiError(410, "直播已结束")

    db.upsert_viewer_session(session["id"], viewer_id, nickname)
    token = livekit_service.make_token(viewer_id, nickname, session["room"], can_publish=False)
    ws_token = ws_serializer.dumps(
        {
            "role": "viewer",
            "room": session["room"],
            "broadcast_id": session["id"],
            "viewer_id": viewer_id,
            "nickname": nickname,
        }
    )
    media_state = db.get_media_state(session["id"])
    return api_ok(
        {
            "room": session["room"],
            "livekit_url": config.LIVEKIT_PUBLIC_URL,
            "token": token,
            "ws_token": ws_token,
            "viewer_id": viewer_id,
            "nickname": nickname,
            "live": session["status"] == "live",
            "camera_enabled": media_state["camera_enabled"],
            "mic_enabled": media_state["mic_enabled"],
            "filter": media_state["filter"],
            "aspect": media_state["aspect"],
            "crop": media_state["crop"],
        }
    )


@app.websocket("/ws/{room}")
async def room_ws(websocket: WebSocket, room: str, token: str = ""):
    try:
        data = ws_serializer.loads(token, max_age=WS_TOKEN_MAX_AGE)
    except (BadSignature, SignatureExpired):
        await websocket.close(code=4003)
        return
    role = data.get("role") if isinstance(data, dict) else None
    if not isinstance(data, dict) or data.get("room") != room or role not in ("viewer", "host"):
        await websocket.close(code=4003)
        return

    active = db.get_active_broadcast_by_room(room)
    broadcast_id = str(data.get("broadcast_id", ""))
    if not active or (broadcast_id and active["id"] != broadcast_id):
        await websocket.accept()
        try:
            await websocket.send_json({"type": "stream_ended"})
            await websocket.close(code=4002)
        except Exception:
            pass
        return

    viewer_id = str(data.get("viewer_id", ""))
    nickname = str(data.get("nickname", ""))[:24]
    if not viewer_id:
        await websocket.close(code=4003)
        return
    if role == "viewer" and db.is_banned(active["id"], viewer_id):
        await websocket.accept()
        try:
            await websocket.send_json({"type": "kicked"})
            await websocket.close(code=4001)
        except Exception:
            pass
        return

    await websocket.accept()
    connection_id = secrets.token_hex(8)
    client = Client(websocket=websocket, viewer_id=viewer_id, nickname=nickname, role=role)
    manager.connect(room, connection_id, client)
    await websocket.send_json({"type": "history", "messages": manager.history(room)})
    media_state = db.get_media_state(active["id"])
    await websocket.send_json({"type": "host_media", **media_state})
    await manager.broadcast_presence(room)

    try:
        while True:
            raw = await websocket.receive_text()
            try:
                payload = json.loads(raw)
            except ValueError:
                continue
            msg_type = payload.get("type")
            if msg_type not in ("chat", "feedback"):
                continue
            if msg_type == "feedback":
                text = str(payload.get("metric") or payload.get("text") or "").strip()[:20]
            else:
                text = str(payload.get("text", "")).strip()
            if not text or len(text) > 200:
                continue
            now = time.time()
            min_gap = 0.1 if msg_type == "feedback" else 0.5
            if now - client.last_chat_at < min_gap:
                continue
            client.last_chat_at = now
            message = {
                "type": msg_type,
                "id": secrets.token_hex(6),
                "viewer_id": viewer_id,
                "nickname": nickname,
                "role": role,
                "text": text,
                "ts": now,
            }
            manager.add_history(room, message)
            await manager.broadcast(room, message)
    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect(room, connection_id)
        await manager.broadcast_presence(room)
