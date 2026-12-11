"""
Defines the models for Square Integration
"""
import datetime
from django.db import models


class SqaureOAuthToken(models.Model):
    """
    Singleton model representing the current SquareOAuthToken and the refresh token
    This allows for one user to setup the initial token request. Then a background job can keep refreshing it.
    """
    token = models.TextField()
    refreshToken = models.TextField()
    tokenExpire = models.DateTimeField()
    merchantId = models.TextField()

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args,**kwargs)

    # Don't override delete since we may need to revoke the token

    @staticmethod
    def getToken() -> "SqaureOAuthToken | None":
        """
        Returns the current token or none
        """
        return SqaureOAuthToken.objects.filter(pk=1).first()

    @staticmethod
    def hasValidToken() -> bool:
        """
        Returns true if the current tokene exists and hasn't expired
        """
        token = SqaureOAuthToken.getToken()
        if token is None:
            return False
        return token.tokenExpire > datetime.datetime.now(datetime.timezone.utc)
