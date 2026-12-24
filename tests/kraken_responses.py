"""Answers of the Octopus Spain API to a refused login, as octopy reports them.

Observed on 2026-12-24 by sending ``obtainKrakenToken`` with made-up
credentials to ``https://api.oees-kraken.energy/v1/graphql/``. Both answers
came with HTTP 200 and a GraphQL ``errors`` array. Only the fields that were
noted down are kept here; the real answers have more.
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


def octopy_error(payload: dict) -> GraphQLError:
    """Return the exception octopy raises for a GraphQL answer with errors.

    The answer goes through octopy's own handling, so the exception has the
    message the integration gets to see: octopy keeps each error's ``message``
    and drops the rest.
    """
    try:
        _data_from_payload(payload)
    except GraphQLError as err:
        return err
    raise AssertionError("octopy did not raise for an answer with errors")
