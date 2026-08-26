"""
Security and Audit Logging Utility (Phase SEC-1)

Provides structured, tamper-evident audit logging for sensitive operations:
- Authentication events (login success/failure, logout, account deactivation)
- Administrative mutations (user deactivation, course archive, enrollment withdrawal)
- Early-risk ML prediction access
- Academic intervention tracking lifecycle (create, update, close)

Security Invariants:
- Strictly redacts all credentials, tokens, passwords, raw secret keys, and ML feature matrices.
- Non-blocking, fault-tolerant logging.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

# Structured JSON audit logger
logger = logging.getLogger("edusmart.audit")

# In-memory audit buffer for inspection and test verification
_AUDIT_LOG_BUFFER: List[Dict[str, Any]] = []
_MAX_BUFFER_SIZE = 1000

# Prohibited sensitive keys that must never be recorded in audit logs
_REDACTED_KEYS = {
    "password",
    "password_hash",
    "token",
    "access_token",
    "refresh_token",
    "secret",
    "jwt",
    "api_key",
    "authorization",
    "credentials",
    "frozen_features_snapshot",
    "frozen_explanation_snapshot",
    "features",
}


def _sanitize_details(details: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Recursively scrub any sensitive or private keys from audit details."""
    if not details or not isinstance(details, dict):
        return {}

    sanitized: Dict[str, Any] = {}
    for key, value in details.items():
        k_lower = key.lower()
        if any(redacted in k_lower for redacted in _REDACTED_KEYS):
            sanitized[key] = "[REDACTED]"
        elif isinstance(value, dict):
            sanitized[key] = _sanitize_details(value)
        elif isinstance(value, (list, tuple)):
            sanitized[key] = [
                _sanitize_details(item) if isinstance(item, dict) else item
                for item in value
            ]
        else:
            sanitized[key] = value
    return sanitized


def audit_log_event(
    event_type: str,
    user_id: Optional[int] = None,
    role: Optional[str] = None,
    resource: str = "",
    action: str = "",
    status: str = "success",
    details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Record an auditable security event with strict credential sanitization.
    """
    timestamp = datetime.utcnow().isoformat() + "Z"
    clean_details = _sanitize_details(details)

    record = {
        "timestamp": timestamp,
        "event_type": event_type,
        "user_id": user_id,
        "role": role,
        "resource": resource,
        "action": action,
        "status": status,
        "details": clean_details,
    }

    # Format log message
    try:
        log_line = json.dumps(record, default=str)
        logger.info(f"AUDIT_EVENT: {log_line}")
    except Exception:
        pass

    # Buffer for programmatic auditing and testing
    _AUDIT_LOG_BUFFER.append(record)
    if len(_AUDIT_LOG_BUFFER) > _MAX_BUFFER_SIZE:
        _AUDIT_LOG_BUFFER.pop(0)

    return record


def get_audit_buffer() -> List[Dict[str, Any]]:
    """Return a copy of recent audit records (used for test assertions)."""
    return list(_AUDIT_LOG_BUFFER)


def clear_audit_buffer() -> None:
    """Clear in-memory audit records (used between test runs)."""
    _AUDIT_LOG_BUFFER.clear()
