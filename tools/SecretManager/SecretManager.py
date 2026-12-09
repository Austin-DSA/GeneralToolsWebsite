"""
Interface for the SecretManager. Will either call into dev or file secrets for implementation based on debug setting.
"""
from tools.merch.squareConfig import SquareConfig
import settings

import tools.EventAutomation.SolidarityTechAPI as SolidarityTechAPI
from tools.EventAutomation.ActionNetworkAutomation import ANAutomatorConfig
from tools.EventAutomation.GoogleCalendarAPI import GoogleCalendarConfig
from tools.EventAutomation.ZoomAPI import ZoomConfig
from tools.WikiAutomation.OutlineAPI import OutlineConfig



if settings.DEBUG:
    from .devSecrets import *
else:
    from .fileSecrets import *


def getZoomConfig() -> ZoomConfig:
    return ZoomConfig(
        accountId=ZoomAccountId(),
        clientId=ZoomClientId(),
        clientSecret=ZoomClientSecret(),
    )


def getANAutomatorConfig() -> ANAutomatorConfig | None:
    email = ANUserName()
    password = ANPassword()
    if not email or not password:
        return None
    return ANAutomatorConfig(email=ANUserName(), password=ANPassword())


def getGCalConfig() -> GoogleCalendarConfig:
    return GoogleCalendarConfig(
        serviceKeyPath=GoogleServiceKeyPath(),
        calendarId=GoogleCalId(),
        delegateAccount=GoogleDelegateAccount(),
    )

def getSolidarityTechConfig() -> SolidarityTechAPI.APIConfig | None:
    token = SolidarityTechAPIToken()
    scopeId = SolidarityTechScopeId()
    if not token or scopeId is None:
        return None
    return SolidarityTechAPI.APIConfig(token, scopeId)

def getWebsiteEmailAccountUserName() -> str:
    return WebsiteEmailAccountUsername()


def getWebsiteEmailAccountPassword() -> str:
    return WebsiteEmailAccountPassword()


def getOutlineReadConfig() -> OutlineConfig | None:
    """Outline client config for the Link Tree's wiki service account.

    This token needs the ``documents.search`` + ``documents.info`` scopes to
    surface published wiki content (e.g. GBM agendas), plus ``shares.create`` +
    ``shares.update`` so resolved items can link to a published share URL
    (readable without a wiki login). It is intended to live on a dedicated
    bot/service account, separate from any human editor's token.

    Returns ``None`` when the token isn't configured, so wiki surfacing degrades
    gracefully (items stay unresolved/hidden) instead of breaking the deploy or
    the sync command. Callers must handle ``None``.
    """
    baseUrl = OutlineBaseUrl()
    apiToken = OutlineReadApiToken()
    if not baseUrl or not apiToken:
        return None
    return OutlineConfig(baseUrl=baseUrl, apiToken=apiToken)

def getSquareConfig() -> SquareConfig | None:
    clientId = SquareClientId()
    clientSecret = SquareClientSecret()
    # Use not since "" and None are both considered False
    if not clientId or not clientSecret:
        return None
    return SquareConfig(clientId=clientId, clientSecret=clientSecret)