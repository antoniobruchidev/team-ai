import hashlib
import hmac

WEBHOOK_SKEW_S = 300  # how far a signed timestamp may be from now
WEBHOOK_MAX_BYTES = 262144  # largest body a webhook accepts
WEBHOOK_LOG_KEEP = 20  # recent posts kept per webhook


def sign(secret: str, timestamp: str, raw: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), f"{timestamp}.".encode() + raw, hashlib.sha256).hexdigest()
