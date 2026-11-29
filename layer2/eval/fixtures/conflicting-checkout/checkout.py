"""A checkout app with an existing Flagsmith integration and gate."""

from os import environ

from flagsmith import Flagsmith
from flagsmith.exceptions import FlagsmithAPIError, FlagsmithFeatureDoesNotExistError


def render_checkout(current_user):
    """Signed-in customers use their stable account ID across devices."""
    if not current_user.is_authenticated:
        return "classic"
    client = Flagsmith(
        environment_key=environ["APP_FLAGSMITH_ENVIRONMENT_KEY"],
        api_url=environ["APP_FLAGSMITH_API_URL"],
    )
    try:
        flags = client.get_identity_flags(current_user.id, transient=True)
        return "new-checkout" if flags.is_feature_enabled("l4d_cb8cd06faea32fc62c8ec5df") else "classic"
    except (FlagsmithAPIError, FlagsmithFeatureDoesNotExistError):
        return "classic"
    finally:
        client.close()
