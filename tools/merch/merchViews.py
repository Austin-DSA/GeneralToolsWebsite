"""
Module for the user facing views for merch management as well as the Square oAuth redirect URI
"""
import logging as logging_module
import hashlib
import datetime
import urllib.parse

import requests
from django.contrib.auth.decorators import login_required, permission_required
from django.views.decorators.http import require_GET
from django.shortcuts import render, redirect
import settings

from tools.permissions import RUN_MERCH
from tools.models import User, SqaureOAuthToken
from tools.utils import ThreadSafeSet
from tools.merch import squareOAuth

logger = logging_module.getLogger(__name__)

VALID_CRSF_TOKENS = ThreadSafeSet()

def _generateCRSFToken(user: User) -> str:
    # Generate CSRF based off user, current time, and a secret salt
    return hashlib.sha256(f"{datetime.datetime.utcnow().isoformat()}:{user.getUserNameString()}:{settings.SQUARE_SALT}".encode("utf-8")).hexdigest()

def _buildAuthUrlParameters(csrfToken: str) -> dict[str,str] | None:
    if squareOAuth.SQUARE_CONFIG is None:
        return None
    return {
        "client_id" : squareOAuth.SQUARE_CONFIG.clientId,
        "scope": " ".join(squareOAuth.Constants.SQUARE_PERMS),
        "session" : "false",
        "state" : csrfToken
    }


@login_required
@permission_required(RUN_MERCH)
def initiateSquareTokenAquisition(request):
    """
    View that will initiate the Square oAuth request and let the user log into square to authorize.
    This should only happen rarely as a huey task will keep the token fresh in the background.
    """
    crsfToken = _generateCRSFToken(request.user)
    params = _buildAuthUrlParameters(crsfToken)
    if params is None:
        logger.info("Merch: Could not build square params. Square integration not setup.")
        return render(request, "tools/merch/error.html", {"errorStr" : "Square Integration is not enabled."})
    url = squareOAuth.Constants.SQUARE_AUTH_ENDPOINT+urllib.parse.urlencode(params)
    VALID_CRSF_TOKENS.addItem(crsfToken)
    logger.info("Merch: Redirecting %s to square auth url %s", request.user.getUserNameString(), url)
    return redirect(url)

@require_GET
@login_required
@permission_required(RUN_MERCH)
def squareOAuthRedirectEndpoint(request):
    """
    The redirect endpoint Square will contact once authorization is done.
    Needs a valid state param and a code for us to get a token.
    """
    logger.info("Merch: Redirect URI called")
    # Check CRSF token matches
    crsfToken = request.GET.get("state")
    if crsfToken is None or not VALID_CRSF_TOKENS.hasItem(crsfToken):
        logger.info("Merch: Invalid redirect URI as the crsf token is invalid: %s", crsfToken if crsfToken is not None else "None")
        return render(request, "tools/merch/error.html", {"errorStr" : "Invalid Square oAuth redirect request"})
    VALID_CRSF_TOKENS.removeItem(crsfToken)

    code = request.GET.get("code")
    if code is None:
        error = request.GET.get("error")
        errorDescription = request.GET.get("error_description")
        if error is None:
            error = "Auth code was not found"
        if errorDescription is None:
            errorDescription = "No extra details found"
        logger.info("Merch: Error in redirect: %s -%s", error, errorDescription)
        return render(request, "tools/merch/error.html", {"errorStr" : f"Error:{error} \n{errorDescription}"})
    if squareOAuth.SQUARE_CONFIG is None:
        logger.info("Merch: In Redirect yet square not configured.")
        return render(request, "tools/merch/error.html", {"errorStr" : "Square Integration is not enabled."})
    # Actually obtain the token
    try:
        r = requests.post(
            url=squareOAuth.Constants.SQUARE_OBTAIN_TOKEN_ENDPOINT,
            json={
                "client_id": squareOAuth.SQUARE_CONFIG.clientId,
                "client_secret": squareOAuth.SQUARE_CONFIG.clientSecret,
                "code" : code,
                "grant_type" : "authorization_code"
            },
            timeout=10
        )
        r.raise_for_status()
        response = r.json()
        missingKeys = [x for x in squareOAuth.Constants.OBTAIN_EXPECTED_RESPONSE_KEYS if x not in response]
        if len(missingKeys) > 0:
            raise squareOAuth.MissingResponseKeyException(f"Missing keys {missingKeys}")
        # Should be 30 days in UTC time
        expireDate = datetime.datetime.fromisoformat(response[squareOAuth.Constants.ObtainResponseKeys.EXPIRES_DATE])
        if expireDate.tzinfo is not None:
            expireDate = expireDate.replace(tzinfo=None)
        newToken = SqaureOAuthToken(
            token=response[squareOAuth.Constants.ObtainResponseKeys.TOKEN],
            refreshToken=response[squareOAuth.Constants.ObtainResponseKeys.REFRESH_TOKEN],
            tokenExpire=expireDate,
            merchantId=response[squareOAuth.Constants.ObtainResponseKeys.MERCHANT_ID]
        )
        newToken.save()
    except Exception as e:
        logger.error("Merch: Failed to obtain token due to exception: %s", e)
        return render(request, "tools/merch/error.html", {"errorStr" : "Faield to obtain token. Please check logs for why."})

    return redirect("merch-page")


@login_required
@permission_required(RUN_MERCH)
def merchPage(request):
    """
    Main merch page
    """
    validTokenExists = SqaureOAuthToken.hasValidToken()
    return render(request, "tools/merch/merch.html", {"validTokenExists": validTokenExists})
