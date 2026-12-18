from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from app.auth import CurrentUser, Session, create_token, verify_password
from app.models import User
from app.schemas import LoginIn, MeOut, TokenOut
from app.unlock import active_pass

router = APIRouter()


@router.post("/auth/login")
async def login(body: LoginIn, session: Session) -> TokenOut:
    user = await session.scalar(select(User).where(User.email == body.email))
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid_credentials")
    return TokenOut(token=create_token(user.id, user.role))


@router.get("/me")
async def me(user: CurrentUser, session: Session) -> MeOut:
    plan = await active_pass(session, user, datetime.now(UTC))
    return MeOut(
        email=user.email, wallet_cents=user.wallet_cents, active_package=plan.name if plan else None, role=user.role
    )
