# storage.py - Durable file storage abstraction
"""
Durable File Storage System:
- Abstract StorageBackend supporting Local and S3/Object Storage
- Backward-compatible path traversal protection
- Local filesystem storage for development and demo mode
- Configurable durable object storage for production deployments
"""
import os
import shutil
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional, BinaryIO, Any

from config import UPLOAD_DIR


class StorageBackend(ABC):
    """Abstract file storage backend interface."""

    @abstractmethod
    def save_file(self, file_obj: BinaryIO, relative_path: str) -> str:
        """Save a file object to the given relative path or key and return its stored path or URL."""
        pass

    @abstractmethod
    def resolve_local_path(self, stored_path: str) -> Optional[Path]:
        """Resolve a stored reference to a safe local file Path, or None if unavailable/remote."""
        pass

    @abstractmethod
    def delete_file(self, stored_path: str) -> bool:
        """Delete a stored file by path or key. Returns True if deleted or already absent."""
        pass

    @abstractmethod
    def get_download_url(self, stored_path: str) -> str:
        """Return a download/view URL for the stored reference."""
        pass


class LocalStorage(StorageBackend):
    """Filesystem storage with strict traversal protection."""

    def __init__(self, root_dir: Optional[Path] = None):
        self.root_dir = (root_dir or UPLOAD_DIR).resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)

    def _clean_relative_key(self, relative_path: str) -> Optional[str]:
        if not relative_path:
            return None
        text = str(relative_path).replace("\\", "/").strip()
        # Strip common prefixes
        lowered = text.lower()
        if lowered.startswith("/uploads/"):
            text = text[len("/uploads/"):]
        elif lowered.startswith("uploads/"):
            text = text[len("uploads/"):]
        text = text.lstrip("/")
        if not text or ".." in text.split("/"):
            return None
        return text

    def resolve_local_path(self, stored_path: str) -> Optional[Path]:
        """Resolve a stored file reference and confirm it stays inside root_dir."""
        if not stored_path:
            return None
        try:
            text = str(stored_path).replace("\\", "/").strip()
            if not text or ".." in text.split("/"):
                return None

            candidate = None
            probe = Path(text)
            if probe.is_absolute():
                try:
                    resolved = probe.resolve()
                    resolved.relative_to(self.root_dir)
                    candidate = resolved
                except (ValueError, OSError):
                    candidate = None

            if candidate is None:
                clean_rel = self._clean_relative_key(text)
                if not clean_rel:
                    return None
                candidate = (self.root_dir / clean_rel).resolve()
                candidate.relative_to(self.root_dir)
        except (ValueError, OSError):
            return None
        return candidate if candidate.is_file() else None

    def save_file(self, file_obj: BinaryIO, relative_path: str) -> str:
        clean_rel = self._clean_relative_key(relative_path)
        if not clean_rel:
            raise ValueError(f"Invalid or unsafe storage path: {relative_path}")

        dest_path = (self.root_dir / clean_rel).resolve()
        dest_path.relative_to(self.root_dir)
        dest_path.parent.mkdir(parents=True, exist_ok=True)

        if hasattr(file_obj, "seek"):
            file_obj.seek(0)

        with open(dest_path, "wb") as buffer:
            shutil.copyfileobj(file_obj, buffer)

        return str(dest_path)

    def delete_file(self, stored_path: str) -> bool:
        safe_path = self.resolve_local_path(stored_path)
        if safe_path and safe_path.is_file():
            try:
                safe_path.unlink()
                return True
            except OSError as e:
                print(f"[storage] delete failed for {stored_path}: {type(e).__name__}")
                return False
        return True

    def get_download_url(self, stored_path: str) -> str:
        safe_path = self.resolve_local_path(stored_path)
        if safe_path:
            rel = safe_path.relative_to(self.root_dir).as_posix()
            return f"/uploads/{rel}"
        return stored_path


class S3Storage(StorageBackend):
    """S3-compatible object storage (AWS S3, Cloudflare R2, Supabase, MinIO)."""

    def __init__(
        self,
        bucket_name: Optional[str] = None,
        endpoint_url: Optional[str] = None,
        access_key: Optional[str] = None,
        secret_key: Optional[str] = None,
        region_name: Optional[str] = None,
        client: Optional[Any] = None,
    ):
        self.bucket_name = bucket_name or os.getenv("S3_BUCKET_NAME", "")
        self.endpoint_url = endpoint_url or os.getenv("S3_ENDPOINT_URL")
        self.access_key = access_key or os.getenv("S3_ACCESS_KEY_ID")
        self.secret_key = secret_key or os.getenv("S3_SECRET_ACCESS_KEY")
        self.region_name = region_name or os.getenv("S3_REGION", "auto")
        self._client = client

    def _get_client(self):
        if self._client is not None:
            return self._client
        try:
            import boto3
            client_kwargs = {
                "service_name": "s3",
                "aws_access_key_id": self.access_key,
                "aws_secret_access_key": self.secret_key,
                "region_name": self.region_name,
            }
            if self.endpoint_url:
                client_kwargs["endpoint_url"] = self.endpoint_url
            self._client = boto3.client(**client_kwargs)
            return self._client
        except ImportError:
            raise RuntimeError(
                "boto3 is required for S3Storage. Install it with: pip install boto3"
            )

    def _clean_key(self, relative_path: str) -> str:
        if not relative_path:
            raise ValueError("Object key cannot be empty")
        text = str(relative_path).replace("\\", "/").strip()
        lowered = text.lower()
        if lowered.startswith("s3://"):
            parts = text[5:].split("/", 1)
            text = parts[1] if len(parts) > 1 else ""
        elif lowered.startswith("/uploads/"):
            text = text[len("/uploads/"):]
        elif lowered.startswith("uploads/"):
            text = text[len("uploads/"):]
        text = text.lstrip("/")
        if not text or ".." in text.split("/"):
            raise ValueError(f"Invalid or unsafe object key traversal: {relative_path}")
        return text

    def resolve_local_path(self, stored_path: str) -> Optional[Path]:
        return None

    def save_file(self, file_obj: BinaryIO, relative_path: str) -> str:
        if not self.bucket_name:
            raise ValueError("S3_BUCKET_NAME is required for S3Storage")
        clean_key = self._clean_key(relative_path)
        client = self._get_client()

        if hasattr(file_obj, "seek"):
            file_obj.seek(0)

        client.upload_fileobj(file_obj, self.bucket_name, clean_key)
        return f"s3://{self.bucket_name}/{clean_key}"

    def delete_file(self, stored_path: str) -> bool:
        if not self.bucket_name:
            return False
        try:
            clean_key = self._clean_key(stored_path)
            client = self._get_client()
            client.delete_object(Bucket=self.bucket_name, Key=clean_key)
            return True
        except Exception as e:
            print(f"[storage:s3] delete failed: {type(e).__name__}")
            return False

    def get_download_url(self, stored_path: str, expires_in: int = 3600) -> str:
        try:
            clean_key = self._clean_key(stored_path)
            client = self._get_client()
            return client.generate_presigned_url(
                "get_object",
                Params={"Bucket": self.bucket_name, "Key": clean_key},
                ExpiresIn=expires_in,
            )
        except Exception:
            return stored_path


_STORAGE_INSTANCE: Optional[StorageBackend] = None


def get_storage() -> StorageBackend:
    """Return the configured storage backend instance."""
    global _STORAGE_INSTANCE
    if _STORAGE_INSTANCE is None:
        backend_type = os.getenv("STORAGE_BACKEND", "local").strip().lower()
        if backend_type == "s3":
            _STORAGE_INSTANCE = S3Storage()
        else:
            _STORAGE_INSTANCE = LocalStorage()
    return _STORAGE_INSTANCE


def reset_storage_instance() -> None:
    """Reset the global storage singleton (useful for testing)."""
    global _STORAGE_INSTANCE
    _STORAGE_INSTANCE = None
