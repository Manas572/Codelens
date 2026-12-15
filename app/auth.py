import asyncio
from functools import lru_cache
from urllib.parse import urlparse
import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient
from pydantic import BaseModel
from app.config import settings

bearer_scheme = HTTPBearer(auto_error=False)

class AuthUser(BaseModel):
    id: str
    email: str | None = None
    name: str | None = None

def _auth_origin() -> str:
    parsed = urlparse(settings.auth_url)
    return f"{parsed.scheme}://{parsed.netloc}"

@lru_cache(maxsize=1)
def _jwk_client() -> PyJWKClient:
    jwks_url = settings.jwks_url 
    return PyJWKClient(jwks_url, cache_keys=True, lifespan=3600)

def _verify_token_sync(token: str) -> AuthUser:
    origin = _auth_origin()
    signing_key = _jwk_client().get_signing_key_from_jwt(token)
    payload = jwt.decode(
        token,
        signing_key.key,
        algorithms=["EdDSA"],
        issuer=origin,
        options={"verify_aud": False},
    )
    sub = payload.get("sub")
    if not sub:
        raise ValueError("Token missing sub claim")
    return AuthUser(id=str(sub), email=payload.get("email"), name=payload.get("name"))

async def get_optional_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AuthUser | None:
    if credentials is None:
        return None
    if not settings.auth_url:
        raise HTTPException(status_code=500, detail="AUTH_URL is not configured")
    try:
        return await asyncio.to_thread(_verify_token_sync, credentials.credentials)
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Session expired. Please refresh your sign-in.")
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid authentication token")

async def get_current_user(
    user: AuthUser | None = Depends(get_optional_user),
) -> AuthUser:
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in with Google to perform this action")
    return user