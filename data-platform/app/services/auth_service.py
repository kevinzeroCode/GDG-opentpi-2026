import asyncio
import logging
import threading
from datetime import datetime, timedelta
from jose import jwt
from passlib.context import CryptContext
import httpx
import firebase_admin
from firebase_admin import auth as firebase_auth, credentials as firebase_credentials
from google.auth.credentials import AnonymousCredentials
from app.config import settings

logger = logging.getLogger(__name__)

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


# ── Firebase ID token 驗證 ──────────────────────────────────────────────────

class FirebaseNotConfiguredError(RuntimeError):
    """FIREBASE_PROJECT_ID 未設定。"""


class InvalidFirebaseTokenError(ValueError):
    """token 無效、過期、或簽章不符。"""


class _AnonymousCredential(firebase_credentials.Base):
    """驗證 ID token 只需要 project ID 與 Google 公開憑證，不呼叫任何需授權的 API，
    所以不需要 service account。firebase-admin 預設會去找 Application Default
    Credentials，本機沒有就失敗，這裡改給匿名憑證。"""

    def get_credential(self):
        return AnonymousCredentials()


_FIREBASE_APP_NAME = "token-verifier"
_firebase_app: firebase_admin.App | None = None
_firebase_app_lock = threading.Lock()


def _get_firebase_app() -> firebase_admin.App:
    global _firebase_app
    if not settings.firebase_project_id:
        raise FirebaseNotConfiguredError("FIREBASE_PROJECT_ID 未設定")
    with _firebase_app_lock:
        if _firebase_app is None:
            _firebase_app = firebase_admin.initialize_app(
                _AnonymousCredential(),
                options={"projectId": settings.firebase_project_id},
                name=_FIREBASE_APP_NAME,
            )
        return _firebase_app


def _verify_firebase_token_sync(id_token: str) -> dict:
    app = _get_firebase_app()
    try:
        return firebase_auth.verify_id_token(id_token, app=app)
    except (ValueError, firebase_auth.InvalidIdTokenError) as e:
        # ExpiredIdTokenError、RevokedIdTokenError 都是 InvalidIdTokenError 的子類別
        raise InvalidFirebaseTokenError(str(e)) from e


async def verify_firebase_token(id_token: str) -> dict:
    """驗證 Firebase ID token（簽章、到期、aud、iss），回傳 claims（含 uid、email、email_verified）。

    驗證會下載並快取 Google 公開憑證（同步 I/O），所以放到 thread 執行，不阻塞 event loop。
    取不到公開憑證時拋出 firebase_admin.auth.CertificateFetchError，由呼叫端轉成 503。
    """
    return await asyncio.to_thread(_verify_firebase_token_sync, id_token)


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


def create_access_token(user_id: int, username: str) -> str:
    expire = datetime.utcnow() + timedelta(minutes=settings.jwt_expire_minutes)
    return jwt.encode(
        {"sub": str(user_id), "username": username, "exp": expire},
        settings.jwt_secret,
        algorithm="HS256",
    )


def decode_token(token: str) -> dict:
    return jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])


async def get_digirunner_token() -> str | None:
    """Server-side: fetch DigiRunner gateway token using service account."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                f"{settings.digirunner_service_url}/dgrv4/tptoken/oauth/token",
                files={
                    "grant_type": (None, "password"),
                    "username": (None, settings.digirunner_username),
                    "password": (None, settings.digirunner_password),
                },
            )
            if resp.status_code == 200:
                return resp.json().get("access_token")
    except Exception:
        logger.exception("Failed to fetch DigiRunner token")
        return None
    return None
