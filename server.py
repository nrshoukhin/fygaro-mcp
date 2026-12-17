"""Fygaro MCP server.

Exposes Fygaro's public integration API to Claude as MCP tools:
  - create_payment_link : builds a signed (JWT) Fygaro Link for a given amount/customer
  - refund_payment      : full or partial refund of a Fygaro transaction
  - verify_webhook      : checks that a webhook payload really came from Fygaro

Config (environment variables):
  FYGARO_API_KEY        API key (UUID) from Fygaro > Settings > API Credentials  (JWT "kid")
  FYGARO_API_SECRET     The matching API secret (HS256 signing key)
  FYGARO_LINK_URL       Your Fygaro Link (payment button) URL, e.g. https://www.fygaro.com/en/pb/<uuid>/
  MCP_TRANSPORT         "stdio" (default, Claude Desktop/Code) or "http" (remote connector)
  MCP_ACCESS_TOKEN      Required when MCP_TRANSPORT=http: secret path segment protecting the endpoint
  PORT                  HTTP port (default 8000)

Note: JWT-signed links require a Fygaro Pro plan or higher.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from urllib.parse import urlencode

import httpx
import jwt
from mcp.server.fastmcp import FastMCP

API_BASE = "https://api.fygaro.com/api/v1/external/payment"

mcp = FastMCP(
    "fygaro",
    instructions=(
        "Tools for the Fygaro payment platform. create_payment_link makes a signed "
        "checkout link the customer opens to pay. refund_payment moves money back to a "
        "customer and cannot be undone: always confirm the transaction ID and amount "
        "with the user before calling it. Fygaro's public API has no endpoint for "
        "listing transactions or balances."
    ),
)


# ---------- helpers ----------

def _creds() -> tuple[str, str]:
    key, secret = os.getenv("FYGARO_API_KEY"), os.getenv("FYGARO_API_SECRET")
    if not key or not secret:
        raise ValueError("FYGARO_API_KEY and FYGARO_API_SECRET must be set on the server.")
    return key, secret


def _money(value: str | float, field: str) -> str:
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{field} must be a number, got {value!r}")
    if d <= 0:
        raise ValueError(f"{field} must be greater than zero")
    if d != d.quantize(Decimal("0.01")):
        raise ValueError(f"{field} may have at most 2 decimals")
    return str(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _sign(payload: dict) -> str:
    key, secret = _creds()
    return jwt.encode(payload, secret, algorithm="HS256", headers={"kid": key, "typ": "JWT"})


# ---------- tools ----------

@mcp.tool()
def create_payment_link(
    amount: str | None = None,
    currency: str | None = None,
    tax_amount: str | None = None,
    custom_reference: str | None = None,
    firstname: str | None = None,
    lastname: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    expires_in_minutes: int = 1440,
    link_url: str | None = None,
) -> dict:
    """Create a signed Fygaro payment link the customer cannot tamper with.

    Args:
        amount: Total to charge, e.g. "25.00" (variable-amount links only).
        currency: ISO code enabled on your account, e.g. "USD" (variable-amount links only).
        tax_amount: Tax included in the total (optional).
        custom_reference: Your own order/invoice ID, max 40 chars. Comes back in webhooks.
        firstname / lastname: Customer name (give both or neither).
        email: Customer email to prefill.
        phone: International format, e.g. "+15551234567" (only if enabled on the link).
        expires_in_minutes: How long the link stays valid (default 24h).
        link_url: Fygaro Link URL to use; defaults to FYGARO_LINK_URL on the server.
    """
    base = link_url or os.getenv("FYGARO_LINK_URL")
    if not base:
        raise ValueError("No link_url given and FYGARO_LINK_URL is not set.")

    now = int(time.time())
    payload: dict = {"iat": now, "nbf": now, "exp": now + max(1, expires_in_minutes) * 60}

    if amount is not None:
        payload["amount"] = _money(amount, "amount")
    if currency:
        payload["currency"] = currency.upper().strip()
    if tax_amount is not None:
        tax = _money(tax_amount, "tax_amount")
        if amount is not None and Decimal(tax) > Decimal(payload["amount"]):
            raise ValueError("tax_amount cannot exceed amount")
        payload["tax_amount"] = tax
    if custom_reference:
        ref = custom_reference.strip()
        if len(ref) > 40:
            raise ValueError("custom_reference must be at most 40 characters")
        payload["custom_reference"] = ref
    if bool(firstname) != bool(lastname):
        raise ValueError("firstname and lastname must be given together")
    if firstname:
        payload["firstname"], payload["lastname"] = firstname, lastname
    if email:
        if len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise ValueError("email is not valid")
        payload["email"] = email
    if phone:
        if not re.fullmatch(r"\+[1-9]\d{1,14}", phone):
            raise ValueError('phone must be "+" then 2-15 digits, no spaces or leading zero')
        payload["phone"] = phone

    sep = "&" if "?" in base else "?"
    url = f"{base}{sep}{urlencode({'jwt': _sign(payload)})}"
    return {"payment_url": url, "expires_at_unix": payload["exp"], "fields": {k: v for k, v in payload.items() if k not in ("iat", "nbf", "exp")}}


@mcp.tool()
async def refund_payment(transaction_id: str, amount: str | None = None) -> dict:
    """Refund a Fygaro transaction. IRREVERSIBLE: confirm with the user first.

    Args:
        transaction_id: The original Fygaro transaction ID (UUID), e.g. from a webhook.
        amount: Partial refund amount, e.g. "10.00". Omit for a full refund.
    """
    now = int(time.time())
    payload: dict = {"transactionId": transaction_id.strip(), "iat": now, "exp": now + 300}
    if amount is not None:
        payload["amount"] = _money(amount, "amount")

    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(f"{API_BASE}/refund/", json={"token": _sign(payload)})
    try:
        body = r.json()
    except ValueError:
        body = {"raw": r.text[:1000]}
    if r.status_code >= 400:
        return {"ok": False, "status": r.status_code, "error": body}
    return {"ok": True, "status": r.status_code, "result": body}


@mcp.tool()
def verify_webhook(raw_body: str, signature_header: str, key_id_header: str | None = None) -> dict:
    """Check that a Fygaro webhook is genuine (HMAC-SHA256 of the raw body with your API secret).

    Args:
        raw_body: The exact raw request body Fygaro sent.
        signature_header: Value of the Fygaro-Signature header.
        key_id_header: Value of the Fygaro-Key-ID header (optional, checked against your key).
    """
    key, secret = _creds()
    if key_id_header and key_id_header.strip() != key:
        return {"valid": False, "reason": "Fygaro-Key-ID does not match FYGARO_API_KEY"}

    expected = hmac.new(secret.encode(), raw_body.encode(), hashlib.sha256).hexdigest()
    # Header may be a bare hex digest or a "t=...,v1=..." style list; accept either.
    candidates = [signature_header.strip()]
    for part in signature_header.split(","):
        if "=" in part:
            candidates.append(part.split("=", 1)[1].strip())
    for c in candidates:
        if hmac.compare_digest(c, expected):
            return {"valid": True}
        if "t=" in signature_header:
            ts = dict(p.split("=", 1) for p in signature_header.split(",") if "=" in p).get("t", "")
            alt = hmac.new(secret.encode(), f"{ts}.{raw_body}".encode(), hashlib.sha256).hexdigest()
            if hmac.compare_digest(c, alt):
                return {"valid": True}
    return {
        "valid": False,
        "reason": "Signature mismatch. For production, verify with Fygaro's official "
                  "fygaro-webhook (PyPI) or @fygaro/webhook (npm) library.",
    }


# ---------- entry point ----------

def main() -> None:
    if os.getenv("MCP_TRANSPORT", "stdio") == "http":
        token = os.getenv("MCP_ACCESS_TOKEN")
        if not token or len(token) < 24:
            raise SystemExit("Set MCP_ACCESS_TOKEN (24+ random chars) before exposing over HTTP.")
        mcp.settings.host = "0.0.0.0"
        mcp.settings.port = int(os.getenv("PORT", "8000"))
        mcp.settings.streamable_http_path = f"/{token}/mcp"
        # Hosted publicly behind a real domain: the secret path is the access control,
        # so turn off the localhost-only Host-header check meant for local servers.
        from mcp.server.transport_security import TransportSecuritySettings
        mcp.settings.transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
        mcp.run(transport="streamable-http")
    else:
        mcp.run()


if __name__ == "__main__":
    main()
