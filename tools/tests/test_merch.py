
"""
Tests for the merch API and views
"""
import datetime

from rest_framework.test import APIRequestFactory, APIClient
from django.test import TestCase

from tools.models import SqaureOAuthToken
from tools.tests.support import UserFactory

class GetSquareTokenTests(TestCase):
    TOKEN_VALUE = "aTokenValue"
    REFRESH_TOKEN = "refreshToken"
    MERCHANT_ID = "merchantID"
    def setUp(self):
        self.factory = APIRequestFactory()
        self.client = APIClient()
        SqaureOAuthToken(
            token=GetSquareTokenTests.TOKEN_VALUE, 
            refreshToken=GetSquareTokenTests.REFRESH_TOKEN, 
            tokenExpire=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(days=10), 
            merchantId=GetSquareTokenTests.MERCHANT_ID
        ).save()

    def test_UnauthenticatedGetsError(self):
        response = self.client.get('/merch/getSquare')
        responseContent = response.content.decode("utf-8")
        
        self.assertEqual(response.status_code, 401)
        self.assertFalse(GetSquareTokenTests.TOKEN_VALUE in responseContent)
        self.assertFalse(GetSquareTokenTests.REFRESH_TOKEN in responseContent)
        self.assertFalse(GetSquareTokenTests.MERCHANT_ID in responseContent)

    def test_NoPermissionGetsError(self):
        user = UserFactory.make(username="testUserNoPerms")
        self.client.force_authenticate(user=user)
        response = self.client.get('/merch/getSquare')
        responseContent = response.content.decode("utf-8")

        self.assertEqual(response.status_code, 403)
        self.assertFalse(GetSquareTokenTests.TOKEN_VALUE in responseContent)
        self.assertFalse(GetSquareTokenTests.REFRESH_TOKEN in responseContent)
        self.assertFalse(GetSquareTokenTests.MERCHANT_ID in responseContent)

    def test_NoAvailableTokenGetsError(self):
        user = UserFactory.make(username="testUser", perms=("runMerch",))
        self.client.force_authenticate(user=user)
        token = SqaureOAuthToken.getToken()
        if token is not None:
            token.delete()
        response = self.client.get('/merch/getSquare')
        responseContent = response.content.decode("utf-8")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(responseContent, '"No token"')

    def test_ExpiredTokenGetsError(self):
        user = UserFactory.make(username="testUser", perms=("runMerch",))
        self.client.force_authenticate(user=user)
        token = SqaureOAuthToken.getToken()
        token.tokenExpire = datetime.datetime.now(datetime.timezone.utc)-datetime.timedelta(days=10)
        token.save()

        response = self.client.get('/merch/getSquare')
        responseContent = response.content.decode("utf-8")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(responseContent, '"No token"')

    def test_ValidTokenReturned(self):
        user = UserFactory.make(username="testUser", perms=("runMerch",))
        self.client.force_authenticate(user=user)
        
        response = self.client.get('/merch/getSquare')
        responseContent = response.content.decode("utf-8")
        print(responseContent)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(responseContent, f'"{GetSquareTokenTests.TOKEN_VALUE}"')
