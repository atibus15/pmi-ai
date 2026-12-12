# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/core/storage.py)
#   Purpose   : S3-compatible object storage wrapper (MinIO in dev) for reports, snapshots and
#               archived documents.
#   Data flow : DF-4, DF-6
#   Input     : bytes + bucket/key
#   Output    : stored objects / bytes
#   Used by   : reporting/service.py, api/v1/knowledge.py, api/v1/reports.py, workers
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""S3-compatible object storage (MinIO in development)."""

from __future__ import annotations

import asyncio
from functools import lru_cache
from typing import Any

import boto3
from botocore.config import Config

from app.core.config import get_settings


@lru_cache
def _client() -> Any:
    s = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=s.s3_endpoint_url,
        region_name=s.s3_region,
        aws_access_key_id=s.s3_access_key,
        aws_secret_access_key=s.s3_secret_key,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}, retries={"max_attempts": 3}),
    )


class ObjectStorage:
    def __init__(self, client: Any | None = None) -> None:
        self._client = client or _client()

    def put_bytes(self, bucket: str, key: str, data: bytes, content_type: str) -> None:
        self._client.put_object(Bucket=bucket, Key=key, Body=data, ContentType=content_type)

    def get_bytes(self, bucket: str, key: str) -> bytes:
        obj = self._client.get_object(Bucket=bucket, Key=key)
        return bytes(obj["Body"].read())

    def delete(self, bucket: str, key: str) -> None:
        self._client.delete_object(Bucket=bucket, Key=key)

    def ensure_bucket(self, bucket: str) -> None:
        try:
            self._client.head_bucket(Bucket=bucket)
        except Exception:
            self._client.create_bucket(Bucket=bucket)

    def ping(self, bucket: str) -> bool:
        self._client.head_bucket(Bucket=bucket)
        return True

    async def aput_bytes(self, bucket: str, key: str, data: bytes, content_type: str) -> None:
        await asyncio.to_thread(self.put_bytes, bucket, key, data, content_type)

    async def aget_bytes(self, bucket: str, key: str) -> bytes:
        return await asyncio.to_thread(self.get_bytes, bucket, key)

    async def adelete(self, bucket: str, key: str) -> None:
        await asyncio.to_thread(self.delete, bucket, key)


def get_storage() -> ObjectStorage:
    return ObjectStorage()
