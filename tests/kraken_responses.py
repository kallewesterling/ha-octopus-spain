"""Answers of the Octopus Spain API to a refused login, as octopy reports them.

Observed on 2026-12-24 by sending ``obtainKrakenToken`` with made-up
credentials to ``https://api.oees-kraken.energy/v1/graphql/``. Both answers
came with HTTP 200 and a GraphQL ``errors`` array. Only the fields that were
noted down are kept here; the real answers have more.

``RATE_LIMITED`` and ``TOKEN_NOT_ACCEPTED`` were not observed: they are built
from Kraken's error codes, and their messages are made up.
"""

from octopy.exceptions import GraphQLError
from octopy.graphql import _data_from_payload

REFUSED_EMAIL_AND_PASSWORD = {
    "errors": [
        {
            "message": "Invalid data.",
            "extensions": {
                "errorCode": "KT-CT-1138",
                "errorDescription": "Please make sure the credentials are correct.",
            },
        }
    ]
}
REFUSED_API_KEY = {
    "errors": [
        {
            "message": "Invalid data.",
            "extensions": {
                "errorCode": "KT-CT-1139",
                "errorDescription": "Authentication failed.",
            },
        }
    ]
}

# Kraken documents KT-CT-1199 as "Too many requests."; octopy has no class of
# its own for it, so it stays a plain GraphQLError.
RATE_LIMITED = {
    "errors": [
        {"message": "Too many requests.", "extensions": {"errorCode": "KT-CT-1199"}}
    ]
}
# KT-CT-1143 is the code the API answered a request with an invalid token
# with on 2026-12-24; the message was not noted down. octopy counts it among
# the codes that mean "log in again".
TOKEN_NOT_ACCEPTED = {
    "errors": [
        {
            "message": "Token not accepted (message made up).",
            "extensions": {"errorCode": "KT-CT-1143"},
        }
    ]
}


def octopy_error(payload: dict) -> GraphQLError:
    """Return the exception octopy raises for a GraphQL answer with errors.

    The answer goes through octopy's own handling, so the exception is of the
    class, and has the message and the codes, that the integration gets to
    see: ``AuthenticationError`` for the codes octopy knows as a refusal, a
    plain ``GraphQLError`` otherwise.
    """
    try:
        _data_from_payload(payload)
    except GraphQLError as err:
        return err
    raise AssertionError("octopy did not raise for an answer with errors")
