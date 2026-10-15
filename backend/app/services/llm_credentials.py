"""Encrypted, expiring LLM secrets shared by API and execution workers."""
from __future__ import annotations

import base64
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from app.database import Database
from app.services.runtime_store import RuntimeStore
from LyraTestAgent.tools.llm_client import LlmConfigurationError


class LlmCredentialStore:
    namespace = "llm_credentials_v1"
    ttl_seconds = 24 * 60 * 60

    def __init__(self, database: Database) -> None:
        self.database = database
        self.store = RuntimeStore(database)

    @staticmethod
    def _cipher() -> Fernet | None:
        secret = os.getenv("LYRA_WORKER_TOKEN", "").strip()
        if not secret:
            return None
        # Domain separation prevents reuse of the authentication token as a raw
        # encryption key. All participating processes must share this token.
        key = hashlib.sha256(b"lyra:llm-credentials:v1\0" + secret.encode()).digest()
        return Fernet(base64.urlsafe_b64encode(key))

    def save(self, scope: str, config: dict[str, Any], *, required: bool = False) -> bool:
        secrets = self._secrets(config)
        if not secrets:
            return False
        cipher = self._cipher()
        if cipher is None:
            if required:
                raise LlmConfigurationError("外置 Worker 使用临时 LLM Key 时，API 与 Worker 必须配置相同的 LYRA_WORKER_TOKEN。")
            return False  # Embedded/local execution can keep its secrets in memory.
        raw = json.dumps({"scope": scope, "secrets": secrets}, ensure_ascii=False).encode()
        self.store.save(self.namespace, scope, {"ciphertext": cipher.encrypt(raw).decode("ascii")})
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=self.ttl_seconds)).isoformat()
        with self.database.connect() as connection:
            connection.execute("DELETE FROM runtime_tasks WHERE namespace = ? AND updated_at < ?",
                               (self.namespace, cutoff))
        return True

    def restore(self, scope: str, profile: dict[str, Any]) -> dict[str, Any]:
        with self.database.connect() as connection:
            row = connection.execute("SELECT payload FROM runtime_tasks WHERE namespace = ? AND id = ?",
                                     (self.namespace, scope)).fetchone()
        if row is None:
            return deepcopy(profile)
        cipher = self._cipher()
        if cipher is None:
            raise LlmConfigurationError("Worker 缺少 LYRA_WORKER_TOKEN，无法读取临时 LLM 凭据。")
        try:
            token = json.loads(row[0])["ciphertext"].encode("ascii")
            saved = json.loads(cipher.decrypt(token, ttl=self.ttl_seconds))
            if saved["scope"] != scope:
                raise ValueError("Credential scope mismatch")
            secrets = saved["secrets"]
            if not isinstance(secrets, dict):
                raise ValueError("Invalid credentials")
        except (InvalidToken, ValueError, KeyError, TypeError, UnicodeError) as exc:
            raise LlmConfigurationError("临时 LLM 凭据已过期或 Worker Token 不匹配，请重新提交 LLM 配置。") from exc
        result = deepcopy(profile)
        if "api_key" in secrets:
            result["api_key"] = secrets["api_key"]
        for role, stage in secrets.get("stages", {}).items():
            result.setdefault("stages", {}).setdefault(role, {}).update(stage)
        return result

    def delete(self, scope: str) -> None:
        with self.database.connect() as connection:
            connection.execute("DELETE FROM runtime_tasks WHERE namespace = ? AND id = ?", (self.namespace, scope))

    @staticmethod
    def _secrets(config: dict[str, Any]) -> dict[str, Any]:
        result = {"api_key": config["api_key"]} if config.get("api_key") else {}
        stages = {role: {"api_key": value["api_key"]}
                  for role, value in (config.get("stages") or {}).items()
                  if isinstance(value, dict) and value.get("api_key")}
        if stages:
            result["stages"] = stages
        return result
