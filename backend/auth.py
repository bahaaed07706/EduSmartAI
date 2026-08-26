# auth.py - نظام المصادقة JWT
from datetime import datetime, timedelta
from typing import Optional
from jose import JWTError, jwt
from passlib.context import CryptContext
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session
from database import get_db
from config import JWT_SECRET, JWT_ALGORITHM, JWT_EXPIRE_MINUTES
import models

# Password hashing: PBKDF2-SHA256 preferred for all new hashes; sha256_crypt deprecated but fully verified for backward compatibility
pwd_context = CryptContext(
    schemes=["pbkdf2_sha256", "sha256_crypt"],
    deprecated=["sha256_crypt"],
)

# Bearer token
security = HTTPBearer()


import uuid

# Token revocation store (in-memory L1 fast cache with TTL)
_revoked_tokens: dict[str, float] = {}


def hash_password(password: str) -> str:
    """تشفير كلمة السر باستخدام المخطط المفضل الجديد (pbkdf2_sha256)"""
    return pwd_context.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """التحقق من كلمة السر (يدعم كل من المخطط الجديد والقديم sha256_crypt)"""
    return pwd_context.verify(plain_password, hashed_password)


def verify_and_update_password(plain_password: str, hashed_password: str) -> tuple[bool, Optional[str]]:
    """
    التحقق من كلمة السر مع إمكانية الترقية الشفافة (Upgrade-on-login).
    إذا كانت كلمة السر صحيحة والهاش قديم، يتم إرجاع (True, new_hash).
    إذا كانت صحيحة وحديثة، يتم إرجاع (True, None).
    إذا كانت خاطئة، يتم إرجاع (False, None).
    """
    try:
        return pwd_context.verify_and_update(plain_password, hashed_password)
    except Exception:
        return False, None



def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    """إنشاء JWT token with unique identifier and timestamps"""
    to_encode = data.copy()
    expire = datetime.utcnow() + (expires_delta or timedelta(minutes=JWT_EXPIRE_MINUTES))
    jti = str(uuid.uuid4())
    to_encode.update({
        "exp": expire,
        "jti": jti,
        "iat": datetime.utcnow(),
    })
    return jwt.encode(to_encode, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_token(token: str) -> Optional[dict]:
    """فك تشفير الـ token"""
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return payload
    except JWTError:
        return None


def revoke_token(token: str, db: Optional[Session] = None) -> bool:
    """
    Durable token revocation:
    Persists the unique JTI and expiration timestamp to the database so that
    revocation survives server restarts and coordinates across worker processes.
    Never stores raw JWTs, access tokens, or secrets.
    """
    if not token:
        return False
    payload = decode_token(token)
    now = datetime.utcnow()
    now_ts = now.timestamp()
    
    if payload:
        jti = payload.get("jti") or token[:64]
        exp_ts = float(payload.get("exp", now_ts + 86400))
        user_id_raw = payload.get("sub")
        user_id = int(user_id_raw) if user_id_raw and str(user_id_raw).isdigit() else None
        expires_at = datetime.utcfromtimestamp(exp_ts)
    else:
        jti = token[:64]
        exp_ts = now_ts + 86400
        user_id = None
        expires_at = datetime.utcfromtimestamp(exp_ts)

    # Process-local L1 fast cache
    _revoked_tokens[jti] = exp_ts
    _revoked_tokens[token] = exp_ts

    # Durable DB persistence
    if db is not None:
        try:
            existing = db.query(models.RevokedToken).filter(models.RevokedToken.jti == jti).first()
            if not existing:
                record = models.RevokedToken(
                    jti=jti,
                    user_id=user_id,
                    expires_at=expires_at,
                    revoked_at=now,
                )
                db.add(record)
                db.commit()
            # Bounded opportunistic cleanup of expired records
            cleanup_expired_revocations(db)
        except Exception:
            db.rollback()

    return True


def cleanup_expired_revocations(db: Session) -> int:
    """
    Bounded expiry cleanup:
    Removes past-expiration revocation records so the database table does not grow indefinitely.
    """
    try:
        now = datetime.utcnow()
        deleted = db.query(models.RevokedToken).filter(models.RevokedToken.expires_at < now).delete(synchronize_session=False)
        db.commit()
        return deleted
    except Exception:
        db.rollback()
        return 0


def is_token_revoked(token: str, db: Optional[Session] = None) -> bool:
    """
    Check whether a token has been revoked either in process cache or durable DB.
    """
    if not token:
        return True
    now_ts = datetime.utcnow().timestamp()

    # Clean local process cache occasionally
    if len(_revoked_tokens) > 500:
        expired_keys = [k for k, exp in _revoked_tokens.items() if exp < now_ts]
        for k in expired_keys:
            _revoked_tokens.pop(k, None)

    if token in _revoked_tokens:
        return True

    payload = decode_token(token)
    if not payload:
        return False  # Let decode_token fail naturally in caller

    jti = payload.get("jti")
    if jti and jti in _revoked_tokens:
        return True

    # Check durable DB storage across workers/restarts
    if db is not None and jti:
        try:
            record = db.query(models.RevokedToken).filter(models.RevokedToken.jti == jti).first()
            if record is not None:
                _revoked_tokens[jti] = record.expires_at.timestamp() if record.expires_at else now_ts + 86400
                return True
        except Exception:
            pass

    return False


def clear_revoked_tokens(db: Optional[Session] = None) -> None:
    """Clear revocation store (used between unit tests)."""
    _revoked_tokens.clear()
    if db is not None:
        try:
            db.query(models.RevokedToken).delete(synchronize_session=False)
            db.commit()
        except Exception:
            db.rollback()


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
) -> models.User:
    """الحصول على المستخدم الحالي من الـ token مع التحقق الدائم من الإلغاء"""
    token = credentials.credentials
    if is_token_revoked(token, db=db):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has been revoked or logged out"
        )

    payload = decode_token(token)
    
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token"
        )
    
    user_id = payload.get("sub")
    if user_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload"
        )
    
    user = db.query(models.User).filter(models.User.id == int(user_id)).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found"
        )

    # Deactivated (soft-deleted) users cannot use the API.
    if getattr(user, "is_active", 1) == 0:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is deactivated"
        )

    return user


def require_role(*roles: str):
    """Decorator للتحقق من دور المستخدم"""
    def role_checker(current_user: models.User = Depends(get_current_user)):
        if current_user.role not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied. Required roles: {roles}"
            )
        return current_user
    return role_checker


# Shortcuts للأدوار
def get_admin(current_user: models.User = Depends(get_current_user)) -> models.User:
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    return current_user


def get_lecturer(current_user: models.User = Depends(get_current_user)) -> models.User:
    if current_user.role != "lecturer":
        raise HTTPException(status_code=403, detail="Lecturer access required")
    return current_user


def get_student(current_user: models.User = Depends(get_current_user)) -> models.User:
    if current_user.role != "student":
        raise HTTPException(status_code=403, detail="Student access required")
    return current_user
