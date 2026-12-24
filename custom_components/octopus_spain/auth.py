"""Why a login to Octopus failed: refused credentials, or a connection problem.

octopy 0.1.0 reduces a GraphQL ``errors`` array to its messages, so Kraken's
error codes (``extensions.errorCode``) are lost, and it has no exception for a
refused login. Until it has, the type of the exception and one message are all
there is to go by. Once octopy exposes the error codes, or raises an
authentication error of its own, this module is the place to switch to them.
"""
from __future__ import annotations

from enum import Enum

from octopy.exceptions import GraphQLError, OctopyException

# What a request to Octopus is known to fail with: everything octopy raises on
# purpose, and the timeout of the whole request, which it does not wrap.
API_ERRORS = (OctopyException, TimeoutError)

# Kraken reports rate limiting (error code KT-CT-1199) as a GraphQL error too.
# The code does not reach us, so the message is matched instead.
_RATE_LIMITED = "too many requests"


class LoginFailure(Enum):
    """Why a login failed. The values are the config flow's error keys."""

    INVALID_AUTH = "invalid_auth"
    CANNOT_CONNECT = "cannot_connect"


def is_rate_limited(err: BaseException) -> bool:
    """Return True if ``err`` is Octopus saying that there were too many requests."""
    return isinstance(err, GraphQLError) and _RATE_LIMITED in str(err).lower()


def login_failure(err: OctopyException | TimeoutError) -> LoginFailure:
    """Classify an error raised by ``AsyncKrakenGraphQLClient.login()``.

    Octopus answers a login it refuses with GraphQL errors, so a GraphQLError
    means that the credentials were not accepted, unless it is rate limiting.
    Everything else is about reaching Octopus, not about the credentials: a
    network error, an HTTP error status (429 and 5xx included), an answer that
    is not JSON or has no token, and a timeout.
    """
    if isinstance(err, GraphQLError) and not is_rate_limited(err):
        return LoginFailure.INVALID_AUTH
    return LoginFailure.CANNOT_CONNECT
