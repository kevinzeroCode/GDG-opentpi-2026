import base64
import logging
import time
from datetime import datetime, timedelta
from jose import jwt
from passlib.context import CryptContext
import httpx
from app.config import settings

logger = logging.getLogger(__name__)

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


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


_DGR_TOKEN_REFRESH_MARGIN = 60  # 秒：距離過期 60 秒內就重新取得
_dgr_token_cache: dict = {"token": None, "exp": 0.0}


def _to_base64(value: str) -> str:
    # DigiRunner 的 /dgrv4/tptoken/oauth/token 要求密碼以 base64 傳送；
    # 明文會回 invalid_grant（Bad credentials）。見 digirunner/README.md。
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


async def get_digirunner_token() -> str | None:
    """Server-side: 以服務帳號向 DigiRunner 取得 access token（含快取，不回傳給瀏覽器）。"""
    if not settings.digirunner_password:
        logger.warning("DIGIRUNNER_PASSWORD 未設定，略過取得 DigiRunner token")
        return None

    now = time.time()
    if _dgr_token_cache["token"] and now < _dgr_token_cache["exp"] - _DGR_TOKEN_REFRESH_MARGIN:
        return _dgr_token_cache["token"]

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                f"{settings.digirunner_service_url}/dgrv4/tptoken/oauth/token",
                files={
                    "grant_type": (None, "password"),
                    "username": (None, settings.digirunner_username),
                    "password": (None, _to_base64(settings.digirunner_password)),
                },
            )
    except httpx.HTTPError:
        logger.exception("DigiRunner token 請求失敗（網路錯誤）")
        return None

    if resp.status_code != 200:
        logger.error("DigiRunner token 取得失敗，HTTP %s", resp.status_code)
        return None

    token = resp.json().get("access_token")
    if not token:
        logger.error("DigiRunner 回應中沒有 access_token")
        return None

    claims = jwt.get_unverified_claims(token)
    _dgr_token_cache["token"] = token
    _dgr_token_cache["exp"] = float(claims.get("exp", now + 600))
    return token
