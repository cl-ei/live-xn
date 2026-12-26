import os
import secrets
from pathlib import Path

APP_PORT = int(os.getenv("APP_PORT", "18080"))
DATABASE_PATH = os.getenv("DATABASE_PATH", "/data/live.db")

LIVEKIT_URL = os.getenv("LIVEKIT_URL", "http://127.0.0.1:7880")
LIVEKIT_PUBLIC_URL = os.getenv("LIVEKIT_PUBLIC_URL", "ws://127.0.0.1:7880")
LIVEKIT_API_KEY = os.getenv("LIVEKIT_API_KEY", "devkey")
LIVEKIT_API_SECRET = os.getenv("LIVEKIT_API_SECRET", "livekit_dev_secret_change_me_1234567890")

SUPER_USERNAME = "supernas"


def _load_or_create_session_secret() -> str:
    env_secret = os.getenv("SESSION_SECRET", "").strip()
    if env_secret:
        return env_secret

    secret_path = Path(
        os.getenv("SESSION_SECRET_FILE", str(Path(DATABASE_PATH).parent / "session_secret"))
    )
    try:
        if secret_path.exists():
            existing = secret_path.read_text(encoding="utf-8").strip()
            if existing:
                return existing
        secret_path.parent.mkdir(parents=True, exist_ok=True)
        generated = secrets.token_urlsafe(48)
        secret_path.write_text(generated, encoding="utf-8")
        try:
            os.chmod(secret_path, 0o600)
        except OSError:
            pass
        return generated
    except OSError:
        # 数据目录不可写时退化到进程内随机值，至少不暴露固定默认密钥
        return secrets.token_urlsafe(48)


SESSION_SECRET = _load_or_create_session_secret()
SESSION_HTTPS_ONLY = os.getenv("SESSION_HTTPS_ONLY", "false").lower() == "true"
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
# 直播密码有效期：创建场次时初始化，每次点击“开始直播”时重新计算
BROADCAST_TTL_SECONDS = int(os.getenv("BROADCAST_TTL_SECONDS", "21600"))
