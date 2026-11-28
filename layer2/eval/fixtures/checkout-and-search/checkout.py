"""Checkout gate with a server-owned beta trait."""

from os import environ

from flagsmith import Flagsmith
from flagsmith.exceptions import FlagsmithAPIError, FlagsmithFeatureDoesNotExistError


def render_checkout(current_user):
    if not current_user.is_authenticated:
        return "classic"
    client = Flagsmith(
        environment_key=environ["APP_FLAGSMITH_ENVIRONMENT_KEY"],
        api_url=environ["APP_FLAGSMITH_API_URL"],
    )
    try:
        flags = client.get_identity_flags(
            current_user.id, {"beta": current_user.account.beta}, transient=True,
        )
        return "new-checkout" if flags.is_feature_enabled("checkout_v2") else "classic"
    except (FlagsmithAPIError, FlagsmithFeatureDoesNotExistError):
        return "classic"
    finally:
        client.close()
