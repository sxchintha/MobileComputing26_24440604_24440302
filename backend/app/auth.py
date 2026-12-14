from datetime import UTC, datetime, timedelta
from typing import Annotated

import bcrypt
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_session
from app.models import User

ALGORITHM = "HS256"


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(password.encode(), password_hash.encode())


def create_token(user_id: int, role: str = "rider") -> str:
    """The role claim tells a client which screens to show. Access checks read the role from the database."""
    expires = datetime.now(UTC) + timedelta(hours=settings.token_ttl_hours)
    return jwt.encode({"sub": str(user_id), "role": role, "exp": expires}, settings.jwt_secret, algorithm=ALGORITHM)


async def current_user(
    creds: Annotated[HTTPAuthorizationCredentials, Depends(HTTPBearer())],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> User:
    try:
        payload = jwt.decode(creds.credentials, settings.jwt_secret, algorithms=[ALGORITHM])
    except jwt.InvalidTokenError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid_token")
    user = await session.get(User, int(payload["sub"]))
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid_token")
    return user


async def require_operator(user: Annotated[User, Depends(current_user)]) -> User:
    if user.role != "operator":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "operator_only")
    return user


CurrentUser = Annotated[User, Depends(current_user)]
CurrentOperator = Annotated[User, Depends(require_operator)]
Session = Annotated[AsyncSession, Depends(get_session)]
