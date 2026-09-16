
"""
Tests for the merch API and views
"""
import datetime
from unittest.mock import patch

from tools.merch.squareConfig import SquareConfig

from rest_framework.test import APIRequestFactory, APIClient
from django.test import TestCase

from tools.models import SqaureOAuthToken
from tools.tests.support import UserFactory

class GetSquareTokenTests(TestCase):
    MOCK_SQUARE_CONFIG = SquareConfig("aClientId", "aClientSecret") 
    TOKEN_VALUE = "aTokenValue"
    REFRESH_TOKEN = "refreshToken"
    MERCHANT_ID = "merchantID"
    VALID_PARAMS = {"clientId" : "aClientId"}
    INVALID_PARAMS = {"clientId" : "NotTheRightOne"}
    def setUp(self):
        self.factory = APIRequestFactory()
        self.client = APIClient()
        SqaureOAuthToken(
            token=GetSquareTokenTests.TOKEN_VALUE, 
            refreshToken=GetSquareTokenTests.REFRESH_TOKEN, 
            tokenExpire=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(days=10), 
            merchantId=GetSquareTokenTests.MERCHANT_ID
        ).save()

    @patch('tools.merch.merchAPIs.SQUARE_CONFIG', MOCK_SQUARE_CONFIG)
    def test_UnauthenticatedGetsError(self):
        response = self.client.get('/merch/getSquare', GetSquareTokenTests.VALID_PARAMS)
        responseContent = response.content.decode("utf-8")
        
        self.assertEqual(response.status_code, 401)
        self.assertFalse(GetSquareTokenTests.TOKEN_VALUE in responseContent)
        self.assertFalse(GetSquareTokenTests.REFRESH_TOKEN in responseContent)
        self.assertFalse(GetSquareTokenTests.MERCHANT_ID in responseContent)

    @patch('tools.merch.merchAPIs.SQUARE_CONFIG', MOCK_SQUARE_CONFIG)
    def test_NoPermissionGetsError(self):
        user = UserFactory.make(username="testUserNoPerms")
        self.client.force_authenticate(user=user)
        response = self.client.get('/merch/getSquare', GetSquareTokenTests.VALID_PARAMS)
        responseContent = response.content.decode("utf-8")

        self.assertEqual(response.status_code, 403)
        self.assertFalse(GetSquareTokenTests.TOKEN_VALUE in responseContent)
        self.assertFalse(GetSquareTokenTests.REFRESH_TOKEN in responseContent)
        self.assertFalse(GetSquareTokenTests.MERCHANT_ID in responseContent)

    @patch('tools.merch.merchAPIs.SQUARE_CONFIG', MOCK_SQUARE_CONFIG)
    def test_NoAvailableTokenGetsError(self):
        user = UserFactory.make(username="testUser", perms=("runMerch",))
        self.client.force_authenticate(user=user)
        token = SqaureOAuthToken.getToken()
        if token is not None:
            token.delete()
        response = self.client.get('/merch/getSquare', GetSquareTokenTests.VALID_PARAMS)
        responseContent = response.content.decode("utf-8")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(responseContent, '"No token"')

    @patch('tools.merch.merchAPIs.SQUARE_CONFIG', MOCK_SQUARE_CONFIG)
    def test_ExpiredTokenGetsError(self):
        user = UserFactory.make(username="testUser", perms=("runMerch",))
        self.client.force_authenticate(user=user)
        token = SqaureOAuthToken.getToken()
        token.tokenExpire = datetime.datetime.now(datetime.timezone.utc)-datetime.timedelta(days=10)
        token.save()

        response = self.client.get('/merch/getSquare', GetSquareTokenTests.VALID_PARAMS)
        responseContent = response.content.decode("utf-8")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(responseContent, '"No token"')

    @patch('tools.merch.merchAPIs.SQUARE_CONFIG', MOCK_SQUARE_CONFIG)
    def test_ValidTokenReturned(self):
        user = UserFactory.make(username="testUser", perms=("runMerch",))
        self.client.force_authenticate(user=user)
        
        response = self.client.get('/merch/getSquare', GetSquareTokenTests.VALID_PARAMS)
        responseContent = response.content.decode("utf-8")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(responseContent, f'"{GetSquareTokenTests.TOKEN_VALUE}"')
    
    @patch('tools.merch.merchAPIs.SQUARE_CONFIG', MOCK_SQUARE_CONFIG)
    def test_NoClientIdReturnsError(self):
        user = UserFactory.make(username="testUser", perms=("runMerch",))
        self.client.force_authenticate(user=user)
        
        response = self.client.get('/merch/getSquare')
        responseContent = response.content.decode("utf-8")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(responseContent, '"Invalid client id"')

    @patch('tools.merch.merchAPIs.SQUARE_CONFIG', MOCK_SQUARE_CONFIG)
    def test_NoWrongIdReturnsError(self):
        user = UserFactory.make(username="testUser", perms=("runMerch",))
        self.client.force_authenticate(user=user)
        
        response = self.client.get('/merch/getSquare', GetSquareTokenTests.INVALID_PARAMS)
        responseContent = response.content.decode("utf-8")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(responseContent, '"Invalid client id"')
