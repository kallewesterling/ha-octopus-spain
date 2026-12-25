"""Why a login to Octopus failed: refused credentials, or a connection problem.

octopy (0.2.0 and later) keeps Kraken's error codes and raises
``AuthenticationError`` for the ones that mean "these credentials, or this
token, were not accepted". That class is what this module goes by.

Observed on 2026-12-24, by sending ``obtainKrakenToken`` with made-up
credentials to the Spanish API: Octopus answers with HTTP 200 and one GraphQL
error whose message is "Invalid data.", both for an email and password (error
code KT-CT-1138, "Please make sure the credentials are correct.") and for an
API key (KT-CT-1139, "Authentication failed."). octopy raises
``AuthenticationError`` for either code.

Assumed, not observed: that real credentials which stop working (a changed
password, a revoked API key) are refused with one of those codes too.
"""

from __future__ import annotations

from enum import Enum

from octopy.exceptions import AuthenticationError, OctopyException


class LoginFailure(Enum):
    """Why a login failed. The values are the config flow's error keys."""

    INVALID_AUTH = "invalid_auth"
    CANNOT_CONNECT = "cannot_connect"


def login_failure(err: OctopyException) -> LoginFailure:
    """Classify an error raised by ``AsyncKrakenGraphQLClient.login()``.

    The credentials were refused only if octopy says so, by raising its
    ``AuthenticationError``.

    Everything else is taken for a problem reaching Octopus: a network error,
    an HTTP error status (401, 429 and 5xx included), an answer that is not
    JSON or has no token, a timeout, and a GraphQL error with any other code
    or none, such as rate limiting. That is the safe side for an error nobody
    has seen yet. Taking a refusal for a connection problem only means
    retrying. Taking a connection problem for a refusal stops the updates
    until the user has typed their details in again.
    """
    if isinstance(err, AuthenticationError):
        return LoginFailure.INVALID_AUTH
    return LoginFailure.CANNOT_CONNECT
