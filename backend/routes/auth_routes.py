# routes/auth_routes.py - مسارات المصادقة
from __future__ import annotations

from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from database import get_db
from auth import (
    verify_password,
    verify_and_update_password,
    create_access_token,
    revoke_token,
    decode_token,
)
from schemas import LoginRequest, TokenResponse
from utils.audit import audit_log_event
import models

router = APIRouter(prefix="/auth", tags=["Auth"])
optional_bearer = HTTPBearer(auto_error=False)


@router.post("/login", response_model=TokenResponse)
def login(request: LoginRequest, db: Session = Depends(get_db)):
    """تسجيل الدخول مع الحماية من التخمين وترقية الهاش القديم تلقائياً وتسجيل أحداث التدقيق"""
    user = db.query(models.User).filter(models.User.email == request.email).first()
    
    if not user:
        audit_log_event(
            event_type="LOGIN_FAILED",
            resource="/auth/login",
            action="login",
            status="failed",
            details={"email": request.email},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password"
        )

    is_valid, new_hash = verify_and_update_password(request.password, user.password_hash)
    if not is_valid:
        audit_log_event(
            event_type="LOGIN_FAILED",
            resource="/auth/login",
            action="login",
            status="failed",
            details={"email": request.email},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password"
        )

    # Transparent upgrade-on-login: persist upgraded hash if verified from a deprecated scheme (sha256_crypt)
    if new_hash:
        user.password_hash = new_hash
        db.commit()

    if getattr(user, "is_active", 1) == 0:
        audit_log_event(
            event_type="LOGIN_FAILED_DEACTIVATED",
            user_id=user.id,
            role=user.role,
            resource="/auth/login",
            action="login",
            status="blocked",
            details={"email": request.email},
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is deactivated"
        )
    
    # Create token with unique JTI
    access_token = create_access_token(data={"sub": str(user.id), "role": user.role})
    
    audit_log_event(
        event_type="LOGIN_SUCCESS",
        user_id=user.id,
        role=user.role,
        resource="/auth/login",
        action="login",
        status="success",
    )
    
    return TokenResponse(
        access_token=access_token,
        user={
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "role": user.role
        }
    )


@router.post("/logout")
def logout(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(optional_bearer),
    db: Session = Depends(get_db),
):
    """تسجيل الخروج مع إبطال الـ JWT بشكل دائم في قاعدة البيانات"""
    user_id = None
    if credentials and credentials.credentials:
        token = credentials.credentials
        payload = decode_token(token)
        if payload:
            user_id = payload.get("sub")
        revoke_token(token, db=db)

    audit_log_event(
        event_type="LOGOUT",
        user_id=int(user_id) if user_id and str(user_id).isdigit() else None,
        resource="/auth/logout",
        action="logout",
        status="success",
    )
    return {"message": "Logged out successfully"}
