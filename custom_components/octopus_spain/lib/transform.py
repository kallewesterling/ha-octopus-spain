"""Transform Octopus (Kraken) raw account data into the integration's shape.

octopy's ``AsyncKrakenGraphQLClient.account_summary()`` returns the raw GraphQL
``account`` object (balance, ledgers and each ledger's latest invoices and
statements). The sensors expect a flatter,
Spain-specific shape — solar wallet, Octopus credit and the last invoice, all in
euros — so the ledger parsing lives here (it used to live in the bundled client).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

SOLAR_WALLET_LEDGER = "SOLAR_WALLET_LEDGER"
ELECTRICITY_LEDGER = "SPAIN_ELECTRICITY_LEDGER"
GAS_LEDGER = "SPAIN_GAS_LEDGER"

# Invoice periods are Spanish calendar days. Built at import time on purpose:
# loading a time zone reads a file, and this module is imported outside Home
# Assistant's event loop while parse_account_summary() runs inside it.
MADRID = ZoneInfo("Europe/Madrid")


def _to_madrid(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp to Spanish time; ``None`` on missing/invalid.

    A value without an offset is taken to be Spanish time already.
    """
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    if parsed.utcoffset() is None:
        return parsed.replace(tzinfo=MADRID)
    return parsed.astimezone(MADRID)


def _to_date(value: Any) -> date | None:
    """Parse an ISO-8601 timestamp to a ``date``; ``None`` on missing/invalid.

    A timestamp with an offset is converted to Spanish time first, so a period
    starting at local midnight that the API reports in UTC
    (``2025-12-31T23:00:00+00:00``) is 1 January, not 31 December. A value
    without an offset is taken as it is.
    """
    parsed = _to_madrid(value)
    return parsed.date() if parsed is not None else None


def _to_last_date(value: Any) -> date | None:
    """Parse the end of a bill to the last ``date`` it covers.

    A bill runs up to its end, not through it: on the real invoices seen, the
    charges end at a Spanish midnight and the next invoice starts at that same
    instant. So an end at midnight is the day before; any other end is still
    inside the day it names.
    """
    parsed = _to_madrid(value)
    if parsed is None:
        return None
    at_midnight = not (
        parsed.hour or parsed.minute or parsed.second or parsed.microsecond
    )
    return (parsed - timedelta(days=1)).date() if at_midnight else parsed.date()


def _to_euros(cents: Any) -> float | None:
    """Convert an amount in cents to euros; ``None`` on missing/invalid."""
    if cents is None:
        return None
    try:
        return float(cents) / 100
    except (ValueError, TypeError):
        return None


def _balance(ledger: dict[str, Any]) -> float | None:
    """Return the balance of ``ledger`` in euros; ``None`` when it has none.

    Read from ``balanceDetails.amountAsMinorUnits``, which replaces the
    ``balance`` field Kraken has deprecated (removal on or after 2027-12-01).
    ``balance`` is still the fallback: with real accounts the two were the
    same number.
    """
    details = ledger.get("balanceDetails")
    if isinstance(details, dict):
        amount = _to_euros(details.get("amountAsMinorUnits"))
        if amount is not None:
            return amount
    return _to_euros(ledger.get("balance"))


def _find_ledger(ledgers: Any, ledger_type: str) -> dict[str, Any] | None:
    """Return the first ledger of ``ledger_type``, or ``None``."""
    if not isinstance(ledgers, list):
        return None
    for ledger in ledgers:
        if isinstance(ledger, dict) and ledger.get("ledgerType") == ledger_type:
            return ledger
    return None


# A ledger is billed with invoices or with statements, and the two name their
# fields differently: (list in the ledger, when issued, start and end of what
# is billed). An invoice has no period of its own; its first and last charge
# stand in for one.
#
# Seen with real accounts on 2026-12-25: the Spanish electricity ledgers hold
# invoices and no statements; an invoice's charges run from one Spanish
# midnight to another, sent in UTC; and its gross total is the amount invoiced
# (``invoicedAmount`` is the same number with a minus sign).
_BILL_FIELDS = (
    ("invoices", "firstIssued", "earliestChargeAt", "latestChargeAt"),
    ("statements", "firstIssuedAt", "startAt", "endAt"),
)


def _nodes(ledger: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """Return the nodes of the connection ``ledger[key]``, skipping odd entries."""
    connection = ledger.get(key)
    edges = connection.get("edges") if isinstance(connection, dict) else None
    if not isinstance(edges, list):
        return []
    return [
        edge["node"]
        for edge in edges
        if isinstance(edge, dict) and isinstance(edge.get("node"), dict)
    ]


def _latest_bill(ledger: dict[str, Any] | None) -> dict[str, Any]:
    """Return the most recently issued invoice or statement of ``ledger``.

    The result has ``issued``, ``start`` and ``end`` (timestamps as the API
    sent them) and ``charges`` (its ``totalCharges``), or is ``{}`` when the
    ledger has no bill. The bill is chosen by its issue date and not by its
    place in a list. One without a usable issue date is only returned when
    there is no dated one; between equals the first wins, which is the newest
    when the lists come newest first.
    """
    latest: dict[str, Any] = {}
    latest_issued: datetime | None = None
    if ledger is None:
        return latest
    for key, issued_key, start_key, end_key in _BILL_FIELDS:
        for node in _nodes(ledger, key):
            issued = _to_madrid(node.get(issued_key))
            if latest and (
                issued is None
                or (latest_issued is not None and issued <= latest_issued)
            ):
                continue
            latest_issued = issued
            latest = {
                "issued": node.get(issued_key),
                "start": node.get(start_key),
                "end": node.get(end_key),
                "charges": node.get("totalCharges"),
            }
    return latest


def _last_bill(ledger: dict[str, Any] | None) -> dict[str, Any]:
    """Return the sensor data of the latest bill on ``ledger``.

    Every key is present, and ``None`` when the ledger has no bill or the API
    did not supply the value: the totals ``net`` (before tax), ``tax`` and
    ``gross`` (including tax) in euros, the dates ``issued``, ``start`` (first
    day billed) and ``end`` (last day billed), and ``amount``, which is the
    gross total: the amount that was billed, and what the sensor shows.
    """
    bill = _latest_bill(ledger)
    charges = bill.get("charges")
    if not isinstance(charges, dict):
        charges = {}
    gross = _to_euros(charges.get("grossTotal"))
    return {
        "amount": gross,
        "net": _to_euros(charges.get("netTotal")),
        "tax": _to_euros(charges.get("taxTotal")),
        "gross": gross,
        "issued": _to_date(bill.get("issued")),
        "start": _to_date(bill.get("start")),
        "end": _to_last_date(bill.get("end")),
    }


def parse_account_summary(account: dict[str, Any]) -> dict[str, Any]:
    """Flatten a raw Kraken ``account`` object to the sensor data shape.

    Returns ``{}`` when the account has none of the ledgers the sensors are
    built from: electricity, gas and solar wallet. Otherwise:

    - ``octopus_credit``: balance of the electricity ledger; ``None`` when
      there is no electricity ledger or it has no balance.
    - ``last_invoice``: the most recently issued invoice or statement on the
      electricity ledger (see ``_last_bill``); all ``None`` without one.
    - ``solar_wallet``: balance of the solar wallet ledger, ``None`` when the
      ledger has no balance. Only present when the account has that ledger.
    - ``gas_credit`` and ``last_gas_invoice``: the same two values for the gas
      ledger. Only present when the account has that ledger.

    A key that is only present with its ledger is how the sensors tell "this
    account has no such ledger" from "the ledger has no value".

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
    gas = _find_ledger(ledgers, GAS_LEDGER)
    solar = _find_ledger(ledgers, SOLAR_WALLET_LEDGER)
    if electricity is None and gas is None and solar is None:
        return {}

    summary: dict[str, Any] = {
        "octopus_credit": _balance(electricity) if electricity is not None else None,
        "last_invoice": _last_bill(electricity),
    }
    if solar is not None:
        summary["solar_wallet"] = _balance(solar)
    if gas is not None:
        summary["gas_credit"] = _balance(gas)
        summary["last_gas_invoice"] = _last_bill(gas)
    return summary
