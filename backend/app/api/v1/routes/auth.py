"""Authentication routes: register, login, refresh, and whoami.

Routes stay thin — validate input, call the service, map domain errors to
HTTP. Token minting lives in core.security; user rules live in UserService.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import delete, select

from app.api.deps import CurrentUser, DbSession
from app.core.config import settings
from app.core.demo import DEMO_CANDIDATE_EMAIL, DEMO_RECRUITER_EMAIL, is_demo_email
from app.core.security import (
    TokenError,
    create_access_token,
    create_refresh_token,
    decode_token,
    verify_password,
)
from app.models import Resume, User
from app.schemas.auth import (
    DeleteAccountRequest,
    DemoLogin,
    DemoLoginRequest,
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    TokenPair,
    UserRead,
)
from app.services.storage import FileStorage, get_storage
from app.services.user_service import (
    EmailAlreadyRegistered,
    InvalidCredentials,
    UserService,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def _token_pair(user_id) -> TokenPair:
    return TokenPair(
        access_token=create_access_token(user_id),
        refresh_token=create_refresh_token(user_id),
    )


@router.post("/register", response_model=UserRead, status_code=status.HTTP_201_CREATED)
async def register(payload: RegisterRequest, db: DbSession) -> UserRead:
    if is_demo_email(payload.email):
        # Reserved for the seeded demo accounts, whether or not they exist yet.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Email already registered"
        )
    try:
        user = await UserService(db).register(
            email=payload.email, password=payload.password
        )
    except EmailAlreadyRegistered:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Email already registered"
        ) from None
    return UserRead.model_validate(user)


@router.post("/login", response_model=TokenPair)
async def login(payload: LoginRequest, db: DbSession) -> TokenPair:
    try:
        user = await UserService(db).authenticate(payload.email, payload.password)
    except InvalidCredentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials"
        ) from None
    return _token_pair(user.id)


@router.post("/demo", response_model=DemoLogin)
async def demo_login(payload: DemoLoginRequest, db: DbSession) -> DemoLogin:
    """Sign in to the shared, read-only demo as a candidate or a recruiter.

    No password: the accounts can change nothing (see `get_current_user`) and
    a demo recruiter sees only demo candidates. 404 unless DEMO_ENABLED.
    """
    from app.services.demo import sample_session_id, seed_demo

    if not settings.DEMO_ENABLED:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The demo is not enabled on this server")

    email = DEMO_CANDIDATE_EMAIL if payload.role == "candidate" else DEMO_RECRUITER_EMAIL
    user = await UserService(db).get_by_email(email)
    if user is None:
        # Startup seeds it; this covers a database that was reset since.
        await seed_demo(db)
        user = await UserService(db).get_by_email(email)
    if user is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The demo is not ready yet")

    if payload.role == "candidate":
        sample = await sample_session_id(db)
        next_page = f"/reports/{sample}" if sample else "/interview"
    else:
        next_page = "/recruiter/review"
    pair = _token_pair(user.id)
    return DemoLogin(**pair.model_dump(), next=next_page)


@router.post("/refresh", response_model=TokenPair)
async def refresh(payload: RefreshRequest, db: DbSession) -> TokenPair:
    try:
        user_id = decode_token(payload.refresh_token, expected_type="refresh")
    except TokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token"
        ) from None
    # Confirm the account still exists before minting a new pair.
    if await UserService(db).get_by_id(user_id) is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token"
        )
    return _token_pair(user_id)


@router.get("/me", response_model=UserRead)
async def me(user: CurrentUser) -> UserRead:
    return UserRead.model_validate(user)


@router.post("/delete-account", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(
    payload: DeleteAccountRequest,
    user: CurrentUser,
    db: DbSession,
    storage: Annotated[FileStorage, Depends(get_storage)],
) -> None:
    """Delete the account and everything it owns. Asks for the password again
    so a borrowed, signed-in browser cannot do it.

    Uploaded files go first, then the user row: résumés, skills, interviews,
    questions, answers, grades and reports cascade with it in the database.
    Cost-ledger rows stay, detached (`user_id` set to null), so the provider
    bill still adds up.
    """
    if not verify_password(payload.password, user.hashed_password):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Password is incorrect")
    for uri in await db.scalars(select(Resume.file_uri).where(Resume.user_id == user.id)):
        await storage.delete(uri)
    await db.execute(delete(User).where(User.id == user.id))
