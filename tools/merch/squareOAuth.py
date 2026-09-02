"""
Background task to refresh square token as well as some common definitions.
"""
import logging as logging_module
import datetime

import requests
from huey import crontab
from huey.contrib.djhuey import db_periodic_task

from tools.SecretManager import SecretManager
from tools.models import SqaureOAuthToken

import settings

logger = logging_module.getLogger(__name__)

SQUARE_CONFIG = SecretManager.getSquareConfig()

class Constants:
    SQUARE_PERMS = ["MERCHANT_PROFILE_READ","PAYMENTS_WRITE","PAYMENTS_WRITE_IN_PERSON"]
    SQUARE_AUTH_ENDPOINT = "https://connect.squareupsandbox.com/oauth2/authorize?" if settings.DEBUG else "https://connect.squareup.com/oauth2/authorize?"
    SQUARE_OBTAIN_TOKEN_ENDPOINT = "https://connect.squareupsandbox.com/oauth2/token" if settings.DEBUG else "https://connect.squareup.com/oauth2/token"
    class ObtainResponseKeys:
        TOKEN = "access_token"
        EXPIRES_DATE = "expires_at"
        MERCHANT_ID = "merchant_id"
        REFRESH_TOKEN = "refresh_token"
    OBTAIN_EXPECTED_RESPONSE_KEYS = [
        ObtainResponseKeys.TOKEN,
        ObtainResponseKeys.EXPIRES_DATE,
        ObtainResponseKeys.MERCHANT_ID,
        ObtainResponseKeys.REFRESH_TOKEN
    ]

    SQUARE_REFRESH_ENDPOINT = "https://connect.squareupsandbox.com/oauth2/token" if settings.DEBUG else "https://connect.squareup.com/oauth2/token"
    REDIRECT_URL = f"https://{settings.FULL_DOMAIN}/square-redirect"
    class RefreshResponseKeys:
        TOKEN = "access_token"
        EXPIRES_DATE = "expires_at"
        MERCHANT_ID = "merchant_id"
        REFRESH_TOKEN = "refresh_token"
    EXPECTED_RESPONSE_KEYS = [
        RefreshResponseKeys.TOKEN,
        RefreshResponseKeys.EXPIRES_DATE,
        RefreshResponseKeys.MERCHANT_ID,
        RefreshResponseKeys.REFRESH_TOKEN
    ]

class MissingResponseKeyException(Exception):
    pass

@db_periodic_task(crontab(day_of_week="0", hour="0", minute="0"))
def refreshSquareToken():
    """
    Attempts to refresh the square token once a week.
    """
    logger.info("SquareRefresh: Beginning token refresh.")
    if SQUARE_CONFIG is None:
        logger.info("SquareRefresh: Square integration not configured")
        return
    if not SqaureOAuthToken.hasValidToken():
        logger.error("SquareRefresh: No valid token exists, can't refresh.")
        return
    try:
        oldToken = SqaureOAuthToken.getToken()
        r = requests.post(
            url=Constants.SQUARE_REFRESH_ENDPOINT,
            json={
                "client_id": SQUARE_CONFIG.clientId,
                "grant_type" : "refresh_token",
                "redirect_uri": Constants.REDIRECT_URL,
                "client_secret": SQUARE_CONFIG.clientSecret,
                "refresh_token": oldToken.refreshToken
            },
            timeout=10
        )
        r.raise_for_status()
        response = r.json()
        missingKeys = [x for x in Constants.EXPECTED_RESPONSE_KEYS if x not in response]
        if len(missingKeys) > 0:
            raise MissingResponseKeyException(f"Missing keys {missingKeys}")
        # Should be 30 days in UTC time
        expireDate = datetime.datetime.fromisoformat(response[Constants.RefreshResponseKeys.EXPIRES_DATE])
        newToken = SqaureOAuthToken(
            token=response[Constants.RefreshResponseKeys.TOKEN],
            refreshToken=response[Constants.RefreshResponseKeys.REFRESH_TOKEN],
            tokenExpire=expireDate,
            merchantId=response[Constants.RefreshResponseKeys.MERCHANT_ID]
        )
        newToken.save()
    except Exception as e:
        logger.error("SquareRefresh: Failed to refresh token due to exception: %s", e)
        return
    logger.info("SquareRefresh: Refresh successful")
