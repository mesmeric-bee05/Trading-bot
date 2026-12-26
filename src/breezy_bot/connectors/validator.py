"""Exchange API key permission validation: trade and read only, never withdraw."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

# Tokens that grant any power to move funds or administer the account.
FORBIDDEN_TOKENS = (
    "withdraw", "withdrawal", "transfer", "payout", "send", "admin", "manage", "funding",
    "deposit", "internal_transfer", "universal_transfer", "account_admin", "margin_loan",
)

# At least one read or trade permission must be present.
ALLOWED_TOKENS = (
    "read", "view", "query", "trade", "spot_trade", "futures_trade", "create", "cancel",
    "modify", "close", "orders", "user_data", "user_stream", "wallet_read",
)

# Note on venue mapping (verify against current venue docs before live use):
# - Binance spot: enable "Enable Reading" and "Enable Spot & Margin Trading" only.
# - Bybit: Read-Write with contract/spot trade permissions only.
# - OKX: "Read" and "Trade" only; never "Withdraw"; bind IP.
# - Coinbase Advanced Trade: "view" and "trade" only.
# - Kraken: Query Funds/Orders/Trades + Create/Modify/Cancel; no funding/withdraw.


@dataclass
class PermissionCheck:
    ok: bool
    allowed: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    message: str = ""


def validate_key_permissions(permissions: Iterable[str]) -> PermissionCheck:
    """Fail closed: reject any key with withdrawal/transfer/admin permission.

    Unknown permissions are rejected. An empty permission list is rejected.
    """
    perms = [str(p).strip().lower() for p in permissions if str(p).strip()]
    if not perms:
        return PermissionCheck(ok=False, message="no permissions supplied; key rejected")

    rejected: list[str] = []
    allowed: list[str] = []
    for perm in perms:
        normalized = perm.replace("-", "_").replace(" ", "_")
        if any(tok in normalized for tok in FORBIDDEN_TOKENS):
            rejected.append(perm)
        elif any(tok in normalized for tok in ALLOWED_TOKENS):
            allowed.append(perm)
        else:
            rejected.append(perm)  # unknown permission: fail closed

    if rejected:
        return PermissionCheck(
            ok=False, allowed=allowed, rejected=rejected,
            message=(
                "key rejected: permissions not allowed for a trading bot: "
                + ", ".join(rejected)
                + ". Create a new key with trade and read access only, and no withdrawal or "
                  "transfer rights."
            ),
        )
    if not allowed:
        return PermissionCheck(ok=False, message="key has no trade or read permission")
    return PermissionCheck(ok=True, allowed=allowed, message="permissions accepted (trade/read only)")
