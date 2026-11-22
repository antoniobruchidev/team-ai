import hashlib
import hmac

from app.engine.graph import Workflow
from app.nodes.builtin.webhook_input import webhook_inputs

WEBHOOK_SKEW_S = 300  # how far a signed timestamp may be from now
WEBHOOK_MAX_BYTES = 262144  # largest body a webhook accepts
WEBHOOK_LOG_KEEP = 20  # recent posts kept per webhook
WEBHOOK_POST_IDS_KEEP = 1000  # post ids remembered per webhook


def sign(secret: str, timestamp: str, raw: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), f"{timestamp}.".encode() + raw, hashlib.sha256).hexdigest()


def webhook_input_problem(wf: Workflow) -> str | None:
    """Why a workflow cannot take a webhook, or None when it has exactly one Webhook input."""
    n = len(webhook_inputs(wf))
    if n == 1:
        return None
    if n == 0:
        return f"workflow {wf.slug} has no Webhook input"
    return f"workflow {wf.slug} has {n} Webhook inputs: keep one"
