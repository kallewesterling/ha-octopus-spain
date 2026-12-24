"""Transform Octopus (Kraken) raw account data into the integration's shape.

octopy's ``AsyncKrakenGraphQLClient.account_summary()`` returns the raw GraphQL
``account`` object (balance, ledgers, statements). The sensors expect a flatter,
Spain-specific shape — solar wallet, Octopus credit and the last invoice, all in
euros — so the ledger parsing lives here (it used to live in the bundled client).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

SOLAR_WALLET_LEDGER = "SOLAR_WALLET_LEDGER"
ELECTRICITY_LEDGER = "SPAIN_ELECTRICITY_LEDGER"

# Invoice periods are Spanish calendar days. Built at import time on purpose:
# loading a time zone reads a file, and this module is imported outside Home
# Assistant's event loop while parse_account_summary() runs inside it.
MADRID = ZoneInfo("Europe/Madrid")


def _to_date(value: Any) -> date | None:
    """Parse an ISO-8601 timestamp to a ``date``; ``None`` on missing/invalid.

    A timestamp with an offset is converted to Spanish time first, so a period
    starting at local midnight that the API reports in UTC
    (``2025-12-31T23:00:00+00:00``) is 1 January, not 31 December. A value
    without an offset is taken as it is.
    """
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    if parsed.utcoffset() is not None:
        parsed = parsed.astimezone(MADRID)
    return parsed.date()


def _to_euros(cents: Any) -> float | None:
    """Convert an amount in cents to euros; ``None`` on missing/invalid."""
    if cents is None:
        return None
    try:
        return float(cents) / 100
    except (ValueError, TypeError):
        return None


def _find_ledger(ledgers: Any, ledger_type: str) -> dict[str, Any] | None:
    """Return the first ledger of ``ledger_type``, or ``None``."""
    if not isinstance(ledgers, list):
        return None
    for ledger in ledgers:
        if isinstance(ledger, dict) and ledger.get("ledgerType") == ledger_type:
            return ledger
    return None


def _latest_statement(ledger: dict[str, Any] | None) -> dict[str, Any]:
    """Return the first statement node of ``ledger``, or ``{}`` if there is none."""
    statements = ledger.get("statements") if ledger else None
    edges = statements.get("edges") if isinstance(statements, dict) else None
    edge = edges[0] if isinstance(edges, list) and edges else None
    node = edge.get("node") if isinstance(edge, dict) else None
    return node if isinstance(node, dict) else {}


def parse_account_summary(account: dict[str, Any]) -> dict[str, Any]:
    """Flatten a raw Kraken ``account`` object to the sensor data shape.

    Returns ``{}`` when the account has neither an electricity ledger nor a
    solar wallet ledger (nothing to show). Otherwise every key is present and
    each value is ``None`` when the API did not supply it:

    - ``solar_wallet``: balance of the solar wallet ledger; ``0.0`` when the
      account has no such ledger, ``None`` when the ledger has no balance.
    - ``octopus_credit``: balance of the electricity ledger; ``None`` when
      there is no electricity ledger or it has no balance.
    - ``last_invoice``: the first statement on the electricity ledger, all
      ``None`` without one: its totals ``net`` (before tax), ``tax`` and
      ``gross`` (including tax), its dates ``issued``, ``start`` and ``end``,
      and ``amount``, which is the net total.

    ``amount`` is what the last-invoice sensor shows. It has always been the
    net total; whether the gross total is the amount on the invoice has not
    been compared with a real invoice yet.

    Money values are stored in cents by the API and converted to euros here.
    Null or missing fields never raise. A payload that is not a JSON object
    raises ``TypeError``, so the caller can tell it from an empty account.
    """
    if not account:
        return {}
    if not isinstance(account, dict):
        raise TypeError(
            f"account summary is {type(account).__name__}, expected an object"
        )

    ledgers = account.get("ledgers")
    electricity = _find_ledger(ledgers, ELECTRICITY_LEDGER)
    solar = _find_ledger(ledgers, SOLAR_WALLET_LEDGER)
    if electricity is None and solar is None:
        return {}

    invoice = _latest_statement(electricity)
    charges = invoice.get("totalCharges")
    if not isinstance(charges, dict):
        charges = {}
    net = _to_euros(charges.get("netTotal"))

    return {
        "solar_wallet": _to_euros(solar.get("balance")) if solar is not None else 0.0,
        "octopus_credit": (
            _to_euros(electricity.get("balance")) if electricity is not None else None
        ),
        "last_invoice": {
            "amount": net,
            "net": net,
            "tax": _to_euros(charges.get("taxTotal")),
            "gross": _to_euros(charges.get("grossTotal")),
            "issued": _to_date(invoice.get("firstIssuedAt")),
            "start": _to_date(invoice.get("startAt")),
            "end": _to_date(invoice.get("endAt")),
        },
    }
