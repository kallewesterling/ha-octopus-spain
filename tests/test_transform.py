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
GAS_LEDGER = "SPAIN_GAS_LEDGER"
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
    gross_total=4500,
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
                                "totalCharges": {"grossTotal": gross_total},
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
        _account(elec_balance=500, solar_balance=200, gross_total=4500)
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
        # None of the ledgers the sensors are built from.
        {"balance": 0, "ledgers": [{"ledgerType": "OTHER_LEDGER", "balance": 100}]},
    ],
)
def test_account_without_known_ledgers_returns_empty(account):
    assert parse_account_summary(account) == {}


def test_gross_total_zero():
    result = parse_account_summary(_account(gross_total=0))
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
def test_no_solar_ledger_means_no_solar_wallet(statements):
    """Not 0: an account without the ledger has no wallet to show a balance of."""
    with_statement = _account()
    del with_statement["ledgers"][1]
    assert "solar_wallet" not in parse_account_summary(with_statement)

    without_statement = {
        "ledgers": [
            {"ledgerType": ELECTRICITY_LEDGER, "balance": 300, "statements": statements}
        ]
    }
    assert "solar_wallet" not in parse_account_summary(without_statement)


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


def test_amount_is_the_gross_total():
    """The amount that was billed: on real invoices it is what Octopus invoiced."""
    invoice = _invoice_with({"netTotal": 4500, "taxTotal": 1178, "grossTotal": 5678})

    assert invoice["amount"] == 56.78


def test_totals_the_api_did_not_send_are_none():
    invoice = _invoice_with({"netTotal": 4500, "grossTotal": None})

    assert invoice["net"] == 45.0
    assert invoice["tax"] is None
    assert invoice["gross"] is None
    # The net total does not stand in for the amount billed.
    assert invoice["amount"] is None


@pytest.mark.parametrize("total_charges", [None, {}, "n/a"])
def test_unusable_total_charges_gives_no_totals(total_charges):
    invoice = _invoice_with(total_charges)

    assert (invoice["net"], invoice["tax"], invoice["gross"]) == (None, None, None)


# --- Balances: balanceDetails replaces the deprecated balance -----------------
#
# Kraken has deprecated ``balance`` in favour of
# ``balanceDetails.amountAsMinorUnits``. octopy 0.3.0 asked for both; from
# 0.3.1 it asks only for the new one and fills ``balance`` in from it. With
# real accounts the two were the same number and the new one an integer. The
# values differ here only to show which one is read.


def _with_balance_details(electricity, solar):
    account = _account(elec_balance=500, solar_balance=200)
    account["ledgers"][0]["balanceDetails"] = electricity
    account["ledgers"][1]["balanceDetails"] = solar
    return parse_account_summary(account)


def test_balances_are_read_from_balance_details():
    result = _with_balance_details(
        {"amountAsMinorUnits": 700}, {"amountAsMinorUnits": 300}
    )

    assert result["octopus_credit"] == 7.0
    assert result["solar_wallet"] == 3.0


def test_balance_details_as_a_string_of_digits_is_accepted():
    """The schema types the field BigInt, which some servers send as a string."""
    result = _with_balance_details(
        {"amountAsMinorUnits": "700"}, {"amountAsMinorUnits": "-300"}
    )

    assert result["octopus_credit"] == 7.0
    assert result["solar_wallet"] == -3.0


def test_a_zero_in_balance_details_is_a_balance_of_zero():
    result = _with_balance_details({"amountAsMinorUnits": 0}, {"amountAsMinorUnits": 0})

    assert result["octopus_credit"] == 0.0
    assert result["solar_wallet"] == 0.0


@pytest.mark.parametrize(
    "details",
    [None, {}, {"amountAsMinorUnits": None}, "n/a", {"amountAsMinorUnits": "n/a"}],
)
def test_unusable_balance_details_fall_back_to_balance(details):
    result = _with_balance_details(details, details)

    assert result["octopus_credit"] == 5.0
    assert result["solar_wallet"] == 2.0


def test_no_balance_at_all_is_none():
    account = _account(elec_balance=None, solar_balance=None)
    account["ledgers"][0]["balanceDetails"] = None

    result = parse_account_summary(account)

    assert result["octopus_credit"] is None
    assert result["solar_wallet"] is None


# --- Invoices: what Spanish ledgers are billed with ---------------------------
#
# A ledger has statements or invoices. On the real accounts looked at on
# 2026-12-25 the electricity ledgers had invoices only. The invoices below have
# the shape of those, with made-up values: timestamps in UTC, the charges
# running from one Spanish midnight to another, invoicedAmount the gross total
# with a minus sign.


def _invoice_node(issued, start, end, gross=4840, invoice_id=1002):
    net = round(gross / 1.21)
    return {
        "node": {
            "id": invoice_id,
            "firstIssued": issued,
            "invoicedAmount": -gross,
            "earliestChargeAt": start,
            "latestChargeAt": end,
            "totalCharges": {
                "netTotal": net,
                "taxTotal": gross - net,
                "grossTotal": gross,
            },
        }
    }


MARCH_INVOICE = _invoice_node(
    "2026-03-12T21:15:00.123456+00:00",
    "2026-02-08T23:00:00+00:00",
    "2026-03-09T23:00:00+00:00",
)
FEBRUARY_INVOICE = _invoice_node(
    "2026-02-11T21:14:00.654321+00:00",
    "2026-01-08T23:00:00+00:00",
    "2026-02-08T23:00:00+00:00",
    gross=3630,
    invoice_id=1001,
)


def _invoiced_account(invoices, statements=()):
    account = _account()
    account["ledgers"][0]["statements"] = {"edges": list(statements)}
    account["ledgers"][0]["invoices"] = {"edges": list(invoices)}
    return account


def test_last_invoice_is_read_from_the_invoices_of_a_ledger_without_statements():
    result = parse_account_summary(_invoiced_account([MARCH_INVOICE]))

    assert result["last_invoice"] == {
        "amount": 48.4,
        "net": 40.0,
        "tax": 8.4,
        "gross": 48.4,
        # In Spanish time: issued at 22:15 on the 12th. The charges run from
        # midnight on 9 February to midnight on 10 March, so 9 March is the
        # last day billed.
        "issued": date(2026, 3, 12),
        "start": date(2026, 2, 9),
        "end": date(2026, 3, 9),
    }
    # The balances do not depend on where the bill comes from.
    assert result["octopus_credit"] == 5.0
    assert result["solar_wallet"] == 2.0


@pytest.mark.parametrize(
    "invoices",
    [
        pytest.param([MARCH_INVOICE, FEBRUARY_INVOICE], id="newest-first"),
        pytest.param([FEBRUARY_INVOICE, MARCH_INVOICE], id="oldest-first"),
    ],
)
def test_the_most_recently_issued_invoice_is_the_last_one(invoices):
    """Chosen by its issue date, not by its place in the list."""
    result = parse_account_summary(_invoiced_account(invoices))

    assert result["last_invoice"]["issued"] == date(2026, 3, 12)
    assert result["last_invoice"]["amount"] == 48.4


def test_a_newer_invoice_wins_over_a_statement():
    statement = _account()["ledgers"][0]["statements"]["edges"][0]  # issued 1 Feb
    result = parse_account_summary(_invoiced_account([MARCH_INVOICE], [statement]))

    assert result["last_invoice"]["issued"] == date(2026, 3, 12)
    assert result["last_invoice"]["amount"] == 48.4


def test_a_newer_statement_wins_over_an_invoice():
    statement = _account(first_issued_at="2026-04-01T10:00:00+02:00")["ledgers"][0][
        "statements"
    ]["edges"][0]
    result = parse_account_summary(_invoiced_account([MARCH_INVOICE], [statement]))

    assert result["last_invoice"]["issued"] == date(2026, 4, 1)
    assert result["last_invoice"]["amount"] == 45.0


def test_an_invoice_without_an_issue_date_does_not_hide_a_dated_one():
    undated = _invoice_node(
        None, "2026-03-09T23:00:00+00:00", "2026-04-09T22:00:00+00:00", gross=9999
    )
    result = parse_account_summary(_invoiced_account([undated, MARCH_INVOICE]))

    assert result["last_invoice"]["amount"] == 48.4


def test_an_undated_invoice_is_used_when_it_is_the_only_bill():
    undated = _invoice_node(
        None, "2026-03-09T23:00:00+00:00", "2026-04-09T22:00:00+00:00", gross=9999
    )
    result = parse_account_summary(_invoiced_account([undated]))

    assert result["last_invoice"]["amount"] == 99.99
    assert result["last_invoice"]["issued"] is None
    assert result["last_invoice"]["start"] == date(2026, 3, 10)


@pytest.mark.parametrize(
    "invoices", [None, {}, {"edges": None}, {"edges": []}, {"edges": [None, {}]}, "n/a"]
)
def test_unusable_invoices_leave_the_statement_in_place(invoices):
    account = _account()
    account["ledgers"][0]["invoices"] = invoices

    assert parse_account_summary(account)["last_invoice"]["amount"] == 45.0


def test_a_ledger_with_neither_kind_of_bill_has_no_invoice():
    assert parse_account_summary(_invoiced_account([]))["last_invoice"] == NO_INVOICE


# --- The end of a bill is the last day it covers --------------------------------
#
# The charges of the real invoices seen run from one Spanish midnight to
# another, and the next invoice starts at the instant this one ends. The
# midnight a bill ends at belongs to the next one.


@pytest.mark.parametrize(
    ("end", "last_day"),
    [
        pytest.param("2026-03-09T23:00:00+00:00", date(2026, 3, 9), id="winter-utc"),
        pytest.param("2026-08-12T22:00:00+00:00", date(2026, 8, 12), id="summer-utc"),
        pytest.param("2026-03-10T00:00:00+01:00", date(2026, 3, 9), id="madrid-offset"),
        pytest.param("2026-03-10T00:00:00", date(2026, 3, 9), id="no-offset"),
        # Not midnight: the day the bill ends in is still being billed.
        pytest.param("2026-03-09T22:59:59+00:00", date(2026, 3, 9), id="last-second"),
        pytest.param("2026-03-10T11:00:00+00:00", date(2026, 3, 10), id="midday"),
    ],
)
def test_end_is_the_last_day_billed(end, last_day):
    invoice = _invoice_node(
        "2026-03-12T21:15:00+00:00", "2026-02-08T23:00:00+00:00", end
    )
    result = parse_account_summary(_invoiced_account([invoice]))

    assert result["last_invoice"]["end"] == last_day
    # The start is the first day billed, midnight or not.
    assert result["last_invoice"]["start"] == date(2026, 2, 9)


def test_end_of_a_statement_follows_the_same_rule():
    result = parse_account_summary(
        _account(
            start_at="2025-12-31T23:00:00+00:00", end_at="2026-01-31T23:00:00+00:00"
        )
    )

    assert result["last_invoice"]["start"] == date(2026, 1, 1)
    assert result["last_invoice"]["end"] == date(2026, 1, 31)


def test_issue_date_at_midnight_is_not_moved():
    invoice = _invoice_node(
        "2026-03-11T23:00:00+00:00",
        "2026-02-08T23:00:00+00:00",
        "2026-03-09T23:00:00+00:00",
    )
    result = parse_account_summary(_invoiced_account([invoice]))

    assert result["last_invoice"]["issued"] == date(2026, 3, 12)


# --- Gas: a ledger of its own, with its own balance and invoices -----------------


def _gas_ledger(balance=700, invoices=(FEBRUARY_INVOICE,)):
    return {
        "ledgerType": GAS_LEDGER,
        "balance": balance,
        "statements": {"edges": []},
        "invoices": {"edges": list(invoices)},
    }


def test_gas_ledger_gives_a_gas_credit_and_a_last_gas_invoice():
    account = _account()
    account["ledgers"].append(_gas_ledger())

    result = parse_account_summary(account)

    assert result["gas_credit"] == 7.0
    assert result["last_gas_invoice"] == {
        "amount": 36.3,
        "net": 30.0,
        "tax": 6.3,
        "gross": 36.3,
        "issued": date(2026, 2, 11),
        "start": date(2026, 1, 9),
        "end": date(2026, 2, 8),
    }
    # The electricity ledger is read as before.
    assert result["octopus_credit"] == 5.0
    assert result["last_invoice"]["amount"] == 45.0
    assert result["solar_wallet"] == 2.0


def test_no_gas_ledger_means_no_gas_values():
    result = parse_account_summary(_account())

    assert "gas_credit" not in result
    assert "last_gas_invoice" not in result


def test_gas_ledger_without_invoices_has_an_empty_last_gas_invoice():
    account = _account()
    account["ledgers"].append(_gas_ledger(balance=None, invoices=()))

    result = parse_account_summary(account)

    assert result["gas_credit"] is None
    assert result["last_gas_invoice"] == NO_INVOICE


def test_account_with_only_a_gas_ledger_is_not_empty():
    """Seen for real: an account whose invoices are all on its gas ledger."""
    result = parse_account_summary({"ledgers": [_gas_ledger()]})

    assert result == {
        "octopus_credit": None,
        "last_invoice": NO_INVOICE,
        "gas_credit": 7.0,
        "last_gas_invoice": {
            "amount": 36.3,
            "net": 30.0,
            "tax": 6.3,
            "gross": 36.3,
            "issued": date(2026, 2, 11),
            "start": date(2026, 1, 9),
            "end": date(2026, 2, 8),
        },
    }


def test_electricity_invoices_are_not_mixed_with_gas_invoices():
    """Each ledger's last bill is its own, also when the other's is newer."""
    account = _invoiced_account([FEBRUARY_INVOICE])
    account["ledgers"].append(_gas_ledger(invoices=(MARCH_INVOICE,)))

    result = parse_account_summary(account)

    assert result["last_invoice"]["issued"] == date(2026, 2, 11)
    assert result["last_gas_invoice"]["issued"] == date(2026, 3, 12)


# --- An unknown amount is None, not 0 (issue 8, item 3) ----------------------


def test_gross_total_missing():
    account = _account()
    account["ledgers"][0]["statements"]["edges"][0]["node"]["totalCharges"] = {}
    result = parse_account_summary(account)
    assert result["last_invoice"]["amount"] is None
    # The rest of the invoice is still reported.
    assert result["last_invoice"]["issued"] == date(2026, 2, 1)


@pytest.mark.parametrize("total_charges", [None, {"grossTotal": None}, "n/a"])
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
