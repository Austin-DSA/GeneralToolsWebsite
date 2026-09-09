"""
REST/JWT APIs for the mobile apps
"""
import logging as logging_module

from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from tools.permissions import RUN_MERCH, RestAPIUserHasPermission

from tools.merch.squareOAuth import SQUARE_CONFIG
from tools.models import SqaureOAuthToken



logger = logging_module.getLogger(__name__)

class GetSquareToken(APIView):
    permission_classes = [IsAuthenticated, RestAPIUserHasPermission.createWithPerms([RUN_MERCH])]
        
    def get(self, request):
        # Double check the supplied client id matches what we have

        suppliedClientId = request.query_params.get("clientId")
        if suppliedClientId is None:
            logger.error("SqureRest: No client id supplied")
            return Response(data="Invalid client id", status=400)
        if suppliedClientId != SQUARE_CONFIG.clientId:
            logger.error("SquareRest: Incorrect client id supplied")
            return Response(data="Invalid client id", status=400)
        if not SqaureOAuthToken.hasValidToken():
            logger.error("SquareREST: Token requested but no token available.")
            return Response(data="No token", status=503)
        token = SqaureOAuthToken.getToken()
        if token is None:
            logger.error("SquareREST: Token requested but could not retrieve token")
            return Response(data="No token", status=503)
        return Response(data=token.token)
