"""Read the search result page size with an integer fallback."""

from os import environ

from flagsmith import Flagsmith
from flagsmith.exceptions import FlagsmithAPIError, FlagsmithFeatureDoesNotExistError


def search_page_size():
    client = Flagsmith(
        environment_key=environ["APP_FLAGSMITH_ENVIRONMENT_KEY"],
        api_url=environ["APP_FLAGSMITH_API_URL"],
    )
    try:
        raw = client.get_environment_flags().get_feature_value("search_page_size")
        if type(raw) is int:
            return raw
        return 10
    except (FlagsmithAPIError, FlagsmithFeatureDoesNotExistError):
        return 10
    finally:
        client.close()
