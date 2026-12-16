import hashlib
import hmac
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

from services.tools.schema import ROLES


def secret(name: str) -> str:
    value = os.environ[name]
    if not value or (value.startswith("local-") and os.getenv("BANK_ENV") != "development"):
        raise RuntimeError("Missing production credential")
    return value


def sign(message: str) -> str:
    return hmac.new(secret("BANK_HMAC_KEY").encode(), message.encode(), hashlib.sha256).hexdigest()


def valid_id(value: str) -> bool:
    return re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", value) is not None


@dataclass(frozen=True)
class Identity:
    case: str
    role: str
    key: str = ""
    approval: str = ""
    prompt: str = "unknown"
    model: str = "unknown"

    def headers(self) -> dict[str, str]:
        return {
            "x-case": self.case,
            "x-role": self.role,
            "x-signature": sign(f"mcp:{self.case}:{self.role}"),
            "x-idempotency-key": self.key,
            "x-approval": self.approval,
            "x-prompt": self.prompt,
            "x-model": self.model,
        }

    @classmethod
    def verify(cls, headers: Mapping[str, str]) -> "Identity|None":
        ctx = cls(
            *(
                headers.get("x-" + field, "")
                for field in ("case", "role", "idempotency-key", "approval", "prompt", "model")
            )
        )
        if not valid_id(ctx.case) or ctx.role not in ROLES:
            return None
        signature = headers.get("x-signature", "")
        if signature.isascii() and hmac.compare_digest(ctx.headers()["x-signature"], signature):
            return ctx
        return None
