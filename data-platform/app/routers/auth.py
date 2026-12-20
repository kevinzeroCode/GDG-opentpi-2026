import logging

from fastapi import APIRouter, HTTPException, Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from firebase_admin import auth as firebase_auth
from pydantic import BaseModel
from app.services import auth_service
from app.services.db_service import (
    create_user, get_user_by_username,
    get_or_create_user_by_firebase_uid, EmailConflictError,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])
security = HTTPBearer(auto_error=False)


class RegisterRequest(BaseModel):
    username: str
    email: str
    password: str


class LoginRequest(BaseModel):
    username: str
    password: str


class AuthResponse(BaseModel):
    access_token: str
    dgr_token: str | None = None
    user_id: int
    username: str
    email: str


async def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security)) -> dict:
    """驗證 `Authorization: Bearer <Firebase ID token>`，回傳 {"id", "email", "firebase_uid"}。

    `id` 是內部 app_users.id，業務資料一律存這個 id（見 CLAUDE.md「認證」）。
    """
    if not credentials:
        raise HTTPException(status_code=401, detail="未登入")
    try:
        claims = await auth_service.verify_firebase_token(credentials.credentials)
    except auth_service.InvalidFirebaseTokenError:
        raise HTTPException(status_code=401, detail="Token 無效或已過期")
    except auth_service.FirebaseNotConfiguredError:
        logger.error("FIREBASE_PROJECT_ID 未設定，無法驗證登入")
        raise HTTPException(status_code=503, detail="登入驗證暫時無法使用")
    except firebase_auth.CertificateFetchError:
        logger.exception("無法取得 Firebase 公開憑證")
        raise HTTPException(status_code=503, detail="登入驗證暫時無法使用")

    try:
        return await get_or_create_user_by_firebase_uid(
            claims["uid"],
            claims.get("email"),
            bool(claims.get("email_verified")),
        )
    except EmailConflictError:
        raise HTTPException(status_code=409, detail="此 Email 已被其他帳號使用")


@router.post("/register", response_model=AuthResponse, deprecated=True)
async def register(body: RegisterRequest):
    if len(body.username) < 2:
        raise HTTPException(status_code=400, detail="帳號至少 2 個字元")
    if len(body.password) < 6:
        raise HTTPException(status_code=400, detail="密碼至少 6 個字元")
    existing = await get_user_by_username(body.username)
    if existing:
        raise HTTPException(status_code=409, detail="帳號已存在")
    hashed = auth_service.hash_password(body.password)
    user = await create_user(body.username, body.email, hashed)
    token = auth_service.create_access_token(user["id"], user["username"])
    dgr_token = await auth_service.get_digirunner_token()
    return AuthResponse(
        access_token=token,
        dgr_token=dgr_token,
        user_id=user["id"],
        username=user["username"],
        email=user["email"],
    )


@router.post("/login", response_model=AuthResponse, deprecated=True)
async def login(body: LoginRequest):
    user = await get_user_by_username(body.username)
    # Firebase 使用者的 password_hash 為 NULL，不能走帳密登入
    if (
        not user
        or not user["password_hash"]
        or not auth_service.verify_password(body.password, user["password_hash"])
    ):
        raise HTTPException(status_code=401, detail="帳號或密碼錯誤")
    token = auth_service.create_access_token(user["id"], user["username"])
    dgr_token = await auth_service.get_digirunner_token()
    return AuthResponse(
        access_token=token,
        dgr_token=dgr_token,
        user_id=user["id"],
        username=user["username"],
        email=user["email"],
    )


@router.get("/me")
async def me(current_user: dict = Depends(get_current_user)):
    return current_user
