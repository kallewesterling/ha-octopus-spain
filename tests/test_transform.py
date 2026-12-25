"""Unit tests for the raw-account → sensor-shape transform (no network).

This is the integration-specific logic that used to live in the bundled client's
``account()`` method; octopy now returns the raw GraphQL ``account`` object and
``parse_account_summary`` flattens it.
"""

from datetime import date

import pytest

from custom_components.octopus_spain.lib.transform import parse_account_summary

ELECTRICITY_LEDGER = "SPAIN_ELECTRICITY_LEDGER"
SOLAR_LEDGER = "SOLAR_WALLET_LEDGER"
NO_INVOICE = {
    "amount": None,
    "net": None,
    "tax": None,
    "gross": None,
    "issued": None,
    "start": None,
    "end": None,
}


def _account(
    elec_balance=500,
    solar_balance=200,
    net_total=4500,
    start_at="2026-01-01T00:00:00+01:00",
    end_at="2026-01-31T23:59:59+01:00",
    first_issued_at="2026-02-01T10:00:00+01:00",
):
    """A raw Kraken ``account`` object (what account_summary returns).

    The timestamps are Spanish local time (UTC+1 in January).
    """
    return {
        "balance": 1000,
        "ledgers": [
            {
                "ledgerType": ELECTRICITY_LEDGER,
                "balance": elec_balance,
                "statements": {
                    "edges": [
                        {
                            "node": {
                                "id": "stmt-1",
                                "firstIssuedAt": first_issued_at,
                                "startAt": start_at,
                                "endAt": end_at,
                                "totalCharges": {"netTotal": net_total},
                            }
                        }
                    ]
                },
            },
            {
                "ledgerType": SOLAR_LEDGER,
                "balance": solar_balance,
                "statements": {"edges": []},
            },
        ],
    }


def test_returns_credit_and_invoice():
    result = parse_account_summary(
        _account(elec_balance=500, solar_balance=200, net_total=4500)
    )
    assert result["octopus_credit"] == 5.0
    assert result["solar_wallet"] == 2.0
    assert result["last_invoice"]["amount"] == 45.0
    assert str(result["last_invoice"]["start"]) == "2026-01-01"
    assert str(result["last_invoice"]["end"]) == "2026-01-31"
    assert str(result["last_invoice"]["issued"]) == "2026-02-01"


def test_no_statements_returns_none_invoice():
    account = {
        "balance": 0,
        "ledgers": [
            {
                "ledgerType": ELECTRICITY_LEDGER,
                "balance": 300,
                "statements": {"edges": []},
            }
        ],
    }
    result = parse_account_summary(account)
    assert result["octopus_credit"] == 3.0
    assert result["last_invoice"]["amount"] is None


def test_empty_account_returns_empty():
    assert parse_account_summary({}) == {}


@pytest.mark.parametrize(
    "account",
    [
        None,
        {"balance": 0},
        {"balance": 0, "ledgers": None},
        {"balance": 0, "ledgers": []},
        # Neither of the two ledgers the sensors are built from.
        {"balance": 0, "ledgers": [{"ledgerType": "OTHER_LEDGER", "balance": 100}]},
    ],
)
def test_account_without_known_ledgers_returns_empty(account):
    assert parse_account_summary(account) == {}


def test_net_total_zero():
    result = parse_account_summary(_account(net_total=0))
    assert result["last_invoice"]["amount"] == 0.0


# --- Solar wallet and credit are read independently (issue 8, items 2 and 5) --


def test_solar_wallet_is_read_without_a_statement():
    account = {
        "balance": 0,
        "ledgers": [
            {
                "ledgerType": ELECTRICITY_LEDGER,
                "balance": 300,
                "statements": {"edges": []},
            },
            {"ledgerType": SOLAR_LEDGER, "balance": 1234},
        ],
    }
    result = parse_account_summary(account)
    assert result["solar_wallet"] == 12.34
    assert result["octopus_credit"] == 3.0
    assert result["last_invoice"] == NO_INVOICE


@pytest.mark.parametrize("statements", [{"edges": []}, None])
def test_no_solar_ledger_is_zero_with_or_without_a_statement(statements):
    with_statement = _account()
    del with_statement["ledgers"][1]
    assert parse_account_summary(with_statement)["solar_wallet"] == 0.0

    without_statement = {
        "ledgers": [
            {"ledgerType": ELECTRICITY_LEDGER, "balance": 300, "statements": statements}
        ]
    }
    assert parse_account_summary(without_statement)["solar_wallet"] == 0.0


def test_solar_balance_none_is_none_and_credit_is_kept():
    result = parse_account_summary(_account(elec_balance=500, solar_balance=None))
    assert result["solar_wallet"] is None
    assert result["octopus_credit"] == 5.0
    assert result["last_invoice"]["amount"] == 45.0


def test_solar_ledger_without_balance_is_none():
    account = _account()
    del account["ledgers"][1]["balance"]
    assert parse_account_summary(account)["solar_wallet"] is None


def test_electricity_balance_none_is_none_and_wallet_is_kept():
    result = parse_account_summary(_account(elec_balance=None, solar_balance=200))
    assert result["octopus_credit"] is None
    assert result["solar_wallet"] == 2.0
    assert result["last_invoice"]["amount"] == 45.0


def test_missing_electricity_ledger_keeps_solar_wallet():
    account = {
        "balance": 0,
        "ledgers": [
            {"ledgerType": SOLAR_LEDGER, "balance": 100, "statements": {"edges": []}}
        ],
    }
    assert parse_account_summary(account) == {
        "solar_wallet": 1.0,
        "octopus_credit": None,
        "last_invoice": NO_INVOICE,
    }


# --- Net, tax and gross totals (issue 8, item 1) -----------------------------


def _invoice_with(total_charges):
    account = _account()
    node = account["ledgers"][0]["statements"]["edges"][0]["node"]
    node["totalCharges"] = total_charges
    return parse_account_summary(account)["last_invoice"]


def test_all_three_totals_are_kept_in_euros():
    invoice = _invoice_with({"netTotal": 4500, "taxTotal": 1178, "grossTotal": 5678})

    assert invoice["net"] == 45.0
    assert invoice["tax"] == 11.78
    assert invoice["gross"] == 56.78


def test_amount_is_still_the_net_total():
    """Until a real invoice has shown which total is the invoiced one."""
    invoice = _invoice_with({"netTotal": 4500, "taxTotal": 1178, "grossTotal": 5678})

    assert invoice["amount"] == 45.0


def test_totals_the_api_did_not_send_are_none():
    invoice = _invoice_with({"netTotal": 4500, "grossTotal": None})

    assert invoice["net"] == 45.0
    assert invoice["tax"] is None
    assert invoice["gross"] is None


@pytest.mark.parametrize("total_charges", [None, {}, "n/a"])
def test_unusable_total_charges_gives_no_totals(total_charges):
    invoice = _invoice_with(total_charges)

    assert (invoice["net"], invoice["tax"], invoice["gross"]) == (None, None, None)


# --- An unknown amount is None, not 0 (issue 8, item 3) ----------------------


def test_net_total_missing():
    account = _account()
    account["ledgers"][0]["statements"]["edges"][0]["node"]["totalCharges"] = {}
    result = parse_account_summary(account)
    assert result["last_invoice"]["amount"] is None
    # The rest of the invoice is still reported.
    assert result["last_invoice"]["issued"] == date(2026, 2, 1)


@pytest.mark.parametrize("total_charges", [None, {"netTotal": None}, "n/a"])
def test_unusable_total_charges_is_none(total_charges):
    account = _account()
    account["ledgers"][0]["statements"]["edges"][0]["node"]["totalCharges"] = (
        total_charges
    )
    result = parse_account_summary(account)
    assert result["last_invoice"]["amount"] is None
    assert result["octopus_credit"] == 5.0


# --- Invoice dates are Spanish calendar days (issue 8, item 4) ---------------


def test_utc_timestamps_are_converted_to_madrid_dates():
    # Local midnight on 1 January is 23:00 UTC the day before (winter, UTC+1);
    # in summer (UTC+2) it is 22:00 UTC.
    result = parse_account_summary(
        _account(
            start_at="2025-12-31T23:00:00+00:00",
            end_at="2026-01-31T22:59:59Z",
            first_issued_at="2026-06-30T22:30:00+00:00",
        )
    )
    assert result["last_invoice"]["start"] == date(2026, 1, 1)
    assert result["last_invoice"]["end"] == date(2026, 1, 31)
    assert result["last_invoice"]["issued"] == date(2026, 7, 1)


def test_madrid_offset_timestamps_keep_their_date():
    result = parse_account_summary(
        _account(
            start_at="2026-07-01T00:00:00+02:00",
            end_at="2026-07-31T23:59:59+02:00",
            first_issued_at="2026-08-01T00:30:00+02:00",
        )
    )
    assert result["last_invoice"]["start"] == date(2026, 7, 1)
    assert result["last_invoice"]["end"] == date(2026, 7, 31)
    assert result["last_invoice"]["issued"] == date(2026, 8, 1)


def test_timestamps_without_offset_are_taken_as_they_are():
    result = parse_account_summary(
        _account(
            start_at="2026-01-01T00:00:00",
            end_at="2026-01-31T23:59:59",
            first_issued_at="2026-02-01",
        )
    )
    assert result["last_invoice"]["start"] == date(2026, 1, 1)
    assert result["last_invoice"]["end"] == date(2026, 1, 31)
    assert result["last_invoice"]["issued"] == date(2026, 2, 1)


@pytest.mark.parametrize("value", [None, "", "not a date", 20260101])
def test_unusable_timestamp_is_none(value):
    result = parse_account_summary(_account(start_at=value))
    assert result["last_invoice"]["start"] is None
    assert result["last_invoice"]["end"] == date(2026, 1, 31)


# --- Null fields give None, not an exception ---------------------------------


@pytest.mark.parametrize(
    "statements",
    [
        None,
        {},
        {"edges": None},
        {"edges": []},
        {"edges": [None]},
        {"edges": [{}]},
        {"edges": [{"node": None}]},
    ],
)
def test_missing_statement_gives_an_all_none_invoice(statements):
    account = _account()
    account["ledgers"][0]["statements"] = statements
    result = parse_account_summary(account)
    assert result["last_invoice"] == NO_INVOICE
    assert result["octopus_credit"] == 5.0
    assert result["solar_wallet"] == 2.0


def test_electricity_ledger_without_statements_key():
    account = {"ledgers": [{"ledgerType": ELECTRICITY_LEDGER, "balance": 300}]}
    assert parse_account_summary(account) == {
        "solar_wallet": 0.0,
        "octopus_credit": 3.0,
        "last_invoice": NO_INVOICE,
    }


def test_null_ledger_entries_are_skipped():
    account = _account()
    account["ledgers"].insert(0, None)
    result = parse_account_summary(account)
    assert result["octopus_credit"] == 5.0
    assert result["solar_wallet"] == 2.0


def test_statement_with_every_field_null():
    account = _account()
    account["ledgers"][0]["statements"]["edges"][0]["node"] = {
        "id": None,
        "firstIssuedAt": None,
        "startAt": None,
        "endAt": None,
        "totalCharges": None,
    }
    assert parse_account_summary(account)["last_invoice"] == NO_INVOICE


def test_payload_that_is_not_an_object_raises_type_error():
    # Not an empty account: the caller should treat this as a failed update.
    with pytest.raises(TypeError):
        parse_account_summary(["not", "an", "account"])
