"""Why a login to Octopus failed: refused credentials, or a connection problem.

octopy 0.1.0 reduces a GraphQL ``errors`` array to its messages joined with
"; ", so Kraken's error codes (``extensions.errorCode``) are lost, and it has
no exception for a refused login. Until it has, the type of the exception and
its message are all there is to go by. Once octopy exposes the error codes, or
raises an authentication error of its own, this module is the place to switch
to them.

Observed on 2026-12-24, by sending ``obtainKrakenToken`` with made-up
credentials to the Spanish API: Octopus answers with HTTP 200 and one GraphQL
error whose message is "Invalid data.", both for an email and password (error
code KT-CT-1138, "Please make sure the credentials are correct.") and for an
API key (KT-CT-1139, "Authentication failed."). octopy raises
``GraphQLError("Invalid data.")`` for either.

Assumed, not observed: that real credentials which stop working (a changed
password, a revoked API key) are refused in the same way, and what Octopus
says when it rate limits a request (see ``_RATE_LIMITED``).
"""

from __future__ import annotations

from enum import Enum

from octopy.exceptions import GraphQLError, OctopyException

# What a request to Octopus is known to fail with: everything octopy raises on
# purpose, and the timeout of the whole request, which it does not wrap.
API_ERRORS = (OctopyException, TimeoutError)

# The message of the GraphQL error with which Octopus refuses a login, in
# lower case. Seen on 2026-12-24 for both sign-in methods (module docstring).
_REFUSED = "invalid data"

# Kraken's documentation says that rate limiting is reported as a GraphQL
# error with code KT-CT-1199. The code does not reach us and the message has
# not been seen: this text is a guess. It only decides whether _query repeats
# a request, where a wrong guess costs one request too many.
_RATE_LIMITED = "too many requests"


class LoginFailure(Enum):
    """Why a login failed. The values are the config flow's error keys."""

    INVALID_AUTH = "invalid_auth"
    CANNOT_CONNECT = "cannot_connect"


def is_rate_limited(err: BaseException) -> bool:
    """Return True if ``err`` looks like Octopus asking for fewer requests."""
    return isinstance(err, GraphQLError) and _RATE_LIMITED in str(err).lower()


def login_failure(err: OctopyException | TimeoutError) -> LoginFailure:
    """Classify an error raised by ``AsyncKrakenGraphQLClient.login()``.

    The credentials were refused only if the error is the one Octopus has been
    seen to refuse a login with: a GraphQLError that says "Invalid data.".

    Everything else is taken for a problem reaching Octopus: a network error,
    an HTTP error status (429 and 5xx included), an answer that is not JSON or
    has no token, a timeout, and a GraphQLError with any other message, such
    as rate limiting. That is the safe side for an error nobody has seen yet.
    Taking a refusal for a connection problem only means retrying, as before.
    Taking a connection problem for a refusal stops the updates until the user
    has typed their details in again.
    """
    if isinstance(err, GraphQLError) and _REFUSED in str(err).lower():
        return LoginFailure.INVALID_AUTH
    return LoginFailure.CANNOT_CONNECT
