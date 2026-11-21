"""
Module abstracting the Zoom HTTPS API
"""

import typing
import dataclasses
import time
import datetime
import logging
import pytz
import requests
import requests.auth

from ..timezones import DateTimeWithAcceptedTimeZone, TZ_TO_ZOOM_TZ

logger = logging.getLogger(__name__)

# MARK: Constants

class ZoomAPIException(Exception):
    pass

class Constants:
    TIMEOUT = 60
    NEXT_PAGE_TOKEN_KEY = "next_page_token"
    AUTH_HEADER_KEY = "Authorization"

    class AccessToken:
        OAUTH_ENDPOINT = "https://zoom.us/oauth/token"
        OAUTH_CONTENT_TYPE = "application/x-www-form-urlencoded"

        GRANT_TYPE_KEY = "grant_type"
        GRANT_TYPE = "account_credentials"

        ACCOUNT_ID_KEY = "account_id"

        RESPONSE_ACCESS_TOKEN = "access_token"
        RESPONSE_TOKEN_TYPE = "token_type"
        RESPONSE_EXPIRES_IN = "expires_in"
        RESPONSE_SCOPE = "scope"
        RESPONSE_API_URL = "api_url"

    class Users:
        LIST_USERS_ENDPOINT = "https://api.zoom.us/v2/users"

        RESPONSE_ID_KEY = "id"
        RESPONSE_EMAIL_KEY = "email"
        RESPONSE_USERS_KEY = "users"
        RESPONSE_USERS_STATUS_KEY = "status"

        RESPONSE_USER_STATUS_ACTIVE = "active"

        class Features:
            @staticmethod
            def SETTINGS_ENDPOINT(userId: str) -> str:
                return f"https://api.zoom.us/v2/users/{userId}/settings"

            RESPONSE_FEATURE_KEY = "feature"
            RESPONSE_MEETING_CAPACITY = "meeting_capacity"

    class Meetings:
        @staticmethod
        def MEETING_ENDPOINT(userId: str) -> str:
            return f"https://api.zoom.us/v2/users/{userId}/meetings"

        @staticmethod
        def MEETING_DELETE_ENDPOINT(meetingId: int) -> str:
            return f"https://api.zoom.us/v2/meetings/{meetingId}"

        QUERY_PARAM_FROM_DATE = "from"
        QUERY_PARAM_TO_DATE = "to"
        QUERY_PARAM_TIMEZONE = "timezone"
        QUERY_PARAM_TYPE = "type"
        QUERY_PARAM_TYPE_UPCOMING = "upcoming"

        RESPONSE_MEETING_LIST_KEY = "meetings"

        RESPONSE_TOPIC_KEY = "topic"
        RESPONSE_DURATION_KEY = "duration"
        RESPONSE_JOIN_URL_KEY = "join_url"
        RESPONSE_ID_KEY = "id"
        RESPONSE_START_TIME_KEY = "start_time"
        RESPONSE_TIMEZONE_KEY = "timezone"
        RESPONSE_TYPE_KEY = "type"

        TYPE_INSTANT = 1
        TYPE_SCHEDULED = 2
        TYPE_RECURRING_NO_FIXED = 3
        TYPE_RECURRING_FIXED = 8

        CREATE_DURATION = "duration"
        CREATE_START_TIME = "start_time"
        CREATE_START_TIMEZONE = "timezone"
        CREATE_TYPE = "type"
        CREATE_TOPIC = "topic"


# Mark: Data Classes


@dataclasses.dataclass(init=False)
class AccessToken:
    token: str
    tokenType: str
    expireTime: datetime.datetime
    scope: str
    apiUrl: str

    def __init__(
        self, token: str, tokenType: str, expiresInSec: int, scope: str, apiUrl: str
    ) -> None:
        self.token = token
        self.tokenType = tokenType
        self.scope = scope
        self.apiUrl = apiUrl
        self.expireTime = datetime.datetime.now() + datetime.timedelta(
            seconds=expiresInSec
        )


@dataclasses.dataclass
class ZoomUser:
    @dataclasses.dataclass
    class Features:
        meetingCapacity: int

    email: str
    id: str
    status: str
    features: Features | None = None


@dataclasses.dataclass
class ZoomMeeting:
    id: str
    startTime: DateTimeWithAcceptedTimeZone
    duration: datetime.timedelta
    joinUrl: str
    ownerUserId: str
    topic: str


@dataclasses.dataclass
class ZoomConfig:
    accountId: str
    clientId: str
    clientSecret: str


# TODO: Handle Bad Responses gracefully

class ZoomAPI:
    def __init__(self, config: ZoomConfig) -> None:
        self._accountId = config.accountId
        self._clientId = config.clientId
        self._clientSecret = config.clientSecret
        self._accessToken = None
        self._cachedAccounts = None

    # MARK: Utilities

    def _headersForRequest(self) -> dict:
        token = self._accessToken.token if self._accessToken is not None else ""
        return {Constants.AUTH_HEADER_KEY: f"Bearer {token}"}

    # MARK: Access Token

    # Shouldn't call on these directly instead use _accessTokenRequired as a decorator
    def _refreshAccessToken(self) -> None:
        logger.info("ZoomAPI: Refreshing Access Token")
        # Found this never being read, commenting out for now as it may be needed later
        # authSecretsBase64 = base64.standard_b64encode(
        #     f"{self._clientId}:{self._clientSecret}".encode()
        # )
        auth = requests.auth.HTTPBasicAuth(self._clientId, self._clientSecret)
        body = {
            Constants.AccessToken.GRANT_TYPE_KEY: Constants.AccessToken.GRANT_TYPE,
            Constants.AccessToken.ACCOUNT_ID_KEY: self._accountId,
        }
        req = requests.post(
            url=Constants.AccessToken.OAUTH_ENDPOINT, data=body, auth=auth, timeout=Constants.TIMEOUT
        )
        req.raise_for_status()
        responseDict = req.json()
        self._accessToken = AccessToken(
            token=responseDict[Constants.AccessToken.RESPONSE_ACCESS_TOKEN],
            tokenType=responseDict[Constants.AccessToken.RESPONSE_TOKEN_TYPE],
            expiresInSec=int(
                responseDict[Constants.AccessToken.RESPONSE_EXPIRES_IN]
            ),  # This should be an int, but in case it is a string convert, should be cheap if already an int
            scope=responseDict[Constants.AccessToken.RESPONSE_SCOPE],
            apiUrl=responseDict[Constants.AccessToken.RESPONSE_API_URL],
        )
        logger.info(
            "ZoomAPI: Refreshed Access Token. Will expire at %s",
            str(self._accessToken.expireTime),
        )

    # If the token exists and is within its lifetime it is valid
    # Count being close to the access time as invalid to reduce chance of expiring happening during a critical section
    def _isAccessTokenValid(self) -> bool:
        return self._accessToken is not None and datetime.datetime.now() < (
            self._accessToken.expireTime - datetime.timedelta(minutes=2)
        )

    @staticmethod
    def _accessTokenRequired(func):
        def inner(self, *args, **kwargs):
            if not self._isAccessTokenValid(): # pylint: disable=protected-access
                logger.info("ZoomAPI: Access token invalid")
                self._refreshAccessToken() # pylint: disable=protected-access
            return func(self, *args, **kwargs)

        return inner

    # MARK: Accounts

    @_accessTokenRequired
    def _fetchAccounts(self) -> list[ZoomUser]:
        def processJsonResponseIntoUsers(responseDict: dict) -> list[ZoomUser]:
            if Constants.Users.RESPONSE_USERS_KEY not in responseDict:
                logger.error(
                    "ZoomAPI: No users list in response, returning empty account list"
                )
                return []
            users = []
            for user in responseDict[Constants.Users.RESPONSE_USERS_KEY]:
                newUser = ZoomUser(
                    email=user[Constants.Users.RESPONSE_EMAIL_KEY],
                    id=user[Constants.Users.RESPONSE_ID_KEY],
                    status=user[Constants.Users.RESPONSE_USERS_STATUS_KEY],
                )

                if newUser.status != Constants.Users.RESPONSE_USER_STATUS_ACTIVE:
                    logger.info(
                        "ZoomAPI: User %s is not active, instead %s. Skipping.",
                        newUser.email,
                        newUser.status,
                    )
                    continue

                logger.info("ZoomAPI: Found user %s, getting features", newUser.email)
                req = requests.get(
                    Constants.Users.Features.SETTINGS_ENDPOINT(newUser.id),
                    headers=self._headersForRequest(),
                    timeout=Constants.TIMEOUT
                )
                req.raise_for_status()
                responseDict = req.json()
                newUser.features = ZoomUser.Features(
                    meetingCapacity=responseDict[
                        Constants.Users.Features.RESPONSE_FEATURE_KEY
                    ][Constants.Users.Features.RESPONSE_MEETING_CAPACITY]
                )

                users.append(newUser)
            return users

        logger.info("ZoomAPI: Fetching accounts")
        accounts = []
        req = requests.get(
            Constants.Users.LIST_USERS_ENDPOINT, headers=self._headersForRequest(), timeout=Constants.TIMEOUT
        )
        req.raise_for_status()
        responseDict = req.json()
        accounts.extend(processJsonResponseIntoUsers(responseDict=responseDict))

        while (
            Constants.NEXT_PAGE_TOKEN_KEY in responseDict
            and responseDict[Constants.NEXT_PAGE_TOKEN_KEY] != ""
        ):
            logger.info("ZoomAPI: Moving onto next page of account list")
            params = {
                Constants.NEXT_PAGE_TOKEN_KEY: responseDict[
                    Constants.NEXT_PAGE_TOKEN_KEY
                ]
            }
            req = requests.get(
                Constants.Users.LIST_USERS_ENDPOINT,
                headers=self._headersForRequest(),
                params=params,
                timeout=Constants.TIMEOUT
            )
            req.raise_for_status()
            responseDict = req.json()
            accounts.extend(processJsonResponseIntoUsers(responseDict=responseDict))

        logger.info("ZoomAPI: No next page, finishing fetching accounts")
        return accounts

    def _accounts(self) -> list[ZoomUser]:
        if self._cachedAccounts is None:
            logger.info("ZoomAPI: No accounts in cache")
            self._cachedAccounts = self._fetchAccounts()
        else:
            logger.info("ZoomAPI: Returning Cached ids")
        return self._cachedAccounts

    # MARK: Meetings
    @_accessTokenRequired
    def _fetchMeetingsForAccountAndTime(
        self, account: ZoomUser, fromDate: DateTimeWithAcceptedTimeZone, toDate: DateTimeWithAcceptedTimeZone
    ) -> list[ZoomMeeting]:
        if fromDate.zoneName != toDate.zoneName:
            logger.error(
                "ZoomAPI: Asked to fetch meetings with fromDate with timezone %s and toDate timezone %s. Timezones must match.",
                fromDate.zoneName,
                toDate.zoneName
                )
            raise ZoomAPIException(f"ZoomAPI: Asked to fetch meetings with fromDate with timezone {fromDate.zoneName} and toDate timezone {toDate.zoneName}. Timezones must match.")
        def processJsonResponIntoMeetings(responseDict: dict) -> list[ZoomMeeting]:
            if Constants.Meetings.RESPONSE_MEETING_LIST_KEY not in responseDict:
                logger.error(
                    "ZoomAPI: No meeting list in response, returning empty meeting list"
                )
                return []
            meetings = []
            for meeting in responseDict[Constants.Meetings.RESPONSE_MEETING_LIST_KEY]:
                # We don't care about instant meetings or recurring meetings with no fixed time
                meetingType = meeting[Constants.Meetings.RESPONSE_TYPE_KEY]
                if (
                    meetingType == Constants.Meetings.TYPE_INSTANT
                    or meetingType == Constants.Meetings.TYPE_RECURRING_NO_FIXED
                ):
                    logger.info(
                        "ZoomAPI: Found meeting %s that is type %d, has no scheduled time so skipping",
                        meeting[Constants.Meetings.RESPONSE_TOPIC_KEY],
                        meetingType,
                    )
                    continue

                startTime = datetime.datetime.fromisoformat(
                    meeting[Constants.Meetings.RESPONSE_START_TIME_KEY]
                )

                zoneName = meeting[Constants.Meetings.RESPONSE_TIMEZONE_KEY]
                if zoneName is None or zoneName == "":
                    zoneName = "UTC"
                newMeeting = ZoomMeeting(
                    id=meeting[Constants.Meetings.RESPONSE_ID_KEY],
                    startTime=DateTimeWithAcceptedTimeZone.fromLocalized(localizedDateTime=startTime, zoneName=zoneName),
                    duration=datetime.timedelta(
                        minutes=meeting[Constants.Meetings.RESPONSE_DURATION_KEY]
                    ),
                    joinUrl=Constants.Meetings.RESPONSE_JOIN_URL_KEY,
                    ownerUserId=account.id,
                    topic=meeting[Constants.Meetings.RESPONSE_TOPIC_KEY],
                )

                logger.info(
                    "ZoomAPI: Found meeting %s at %s, getting features",
                    newMeeting.topic,
                    startTime,
                )
                meetings.append(newMeeting)
            return meetings

        logger.info(
            "ZoomAPI: Fetching meetings for %s from %s to %s",
            account.email,
            fromDate,
            toDate,
        )
        meetings = []
        params = {
            Constants.Meetings.QUERY_PARAM_FROM_DATE: fromDate.wallIso(),
            Constants.Meetings.QUERY_PARAM_TO_DATE: toDate.wallIso(),
            Constants.Meetings.QUERY_PARAM_TIMEZONE: TZ_TO_ZOOM_TZ[fromDate.zoneName],
            Constants.Meetings.QUERY_PARAM_TYPE: Constants.Meetings.QUERY_PARAM_TYPE_UPCOMING,
        }
        req = requests.get(
            Constants.Meetings.MEETING_ENDPOINT(account.id),
            headers=self._headersForRequest(),
            params=params,
            timeout=Constants.TIMEOUT
        )
        req.raise_for_status()
        responseDict = req.json()
        meetings.extend(processJsonResponIntoMeetings(responseDict=responseDict))

        while (
            Constants.NEXT_PAGE_TOKEN_KEY in responseDict
            and responseDict[Constants.NEXT_PAGE_TOKEN_KEY] != ""
        ):
            logger.info("ZoomAPI: Moving onto next page of meeting list")
            params[Constants.NEXT_PAGE_TOKEN_KEY] = responseDict[
                Constants.NEXT_PAGE_TOKEN_KEY
            ]
            req = requests.get(
                Constants.Meetings.MEETING_ENDPOINT(account.id),
                headers=self._headersForRequest(),
                params=params,
                timeout=Constants.TIMEOUT
            )
            req.raise_for_status()
            responseDict = req.json()
            meetings.extend(processJsonResponIntoMeetings(responseDict=responseDict))

        logger.info("ZoomAPI: No next page, finishing fetching meetings")
        return meetings

    # MARK: Public APIs

    # Returns the list of tuples
    # 0 - The account this record is for
    # 1 - List of conflicting meetings, if empty then account is available
    def getAccountsAndAvailablilityForTime(
        self, startTime: DateTimeWithAcceptedTimeZone, duration: datetime.timedelta
    ) -> list[tuple[ZoomUser, list[ZoomMeeting]]]:
        # Can't check for conflicts in the past
        # Return false as if there is a conflict
        if startTime.utc() < datetime.datetime.now(pytz.utc):
            logger.error("ZoomAPI: Passed in time %s that is in the past", str(startTime))
            raise ZoomAPIException(f"ZoomAPI: Passed in time {startTime} that is in the past")  # ??

        # Look for potential conflicts within 3 hours on each side
        logger.info(
            "ZoomAPI: Check availability for meeting starting at %s for duration %s",
            startTime,
            duration,
        )

        fromDate = DateTimeWithAcceptedTimeZone(wallTime=startTime.wallTime-datetime.timedelta(hours=3),zoneName=startTime.zoneName)
        toDate = DateTimeWithAcceptedTimeZone(wallTime=startTime.wallTime+datetime.timedelta(hours=3)+duration, zoneName=startTime.zoneName)

        results = []
        for account in self._accounts():
            # Get potential conflicts
            potentialConflicts = self._fetchMeetingsForAccountAndTime(
                account=account, fromDate=fromDate, toDate=toDate
            )
            confirmedConflicts = []
            # Check for conflicts
            logger.info("ZoomAPI: Checking conflicts for account %s", account.email)
            for potentialConflict in potentialConflicts:
                # If the potential conflict ends before the meeting starts then there is no conflict
                if potentialConflict.startTime.utc() + potentialConflict.duration < startTime.utc():
                    continue
                # If the potential conflict starts after the meeting ends then there is no conflict
                if startTime.utc() + duration < potentialConflict.startTime.utc():
                    continue
                # Otherwise there must be overlap and so we have a conflict
                logger.info(
                    "ZoomAPI: Found conflict by meeting %s at %s for %s duration",
                    potentialConflict.topic,
                    potentialConflict.startTime,
                    potentialConflict.duration,
                )
                confirmedConflicts.append(potentialConflict)
            results.append((account, confirmedConflicts))
        logger.info("ZoomAPI: Done checking availability")
        return results

    @_accessTokenRequired
    def deleteMeeting(self, meetingId: int) :
        logger.info("ZoomAPI: Deleteing meeting %d", id)
        req = requests.delete(Constants.Meetings.MEETING_DELETE_ENDPOINT(meetingId), headers=self._headersForRequest(), timeout=Constants.TIMEOUT)
        req.raise_for_status()

    @_accessTokenRequired
    def createMeeting(
        self,
        title: str,
        start: DateTimeWithAcceptedTimeZone,
        duration: datetime.timedelta,
        user: ZoomUser,
    ) -> typing.Tuple[str,int]:
        logger.info(
            "ZoomAPI: Creating meeting %s at %s that lasts %s for user %s",
            title,
            str(time),
            str(duration),
            user.email,
        )
        # headers = self._headersForRequest()
        # headers[Content-Type: application/json]
        req = requests.post(
            Constants.Meetings.MEETING_ENDPOINT(user.id),
            headers=self._headersForRequest(),
            json={
                Constants.Meetings.CREATE_TOPIC: title,
                Constants.Meetings.CREATE_START_TIME: start.wallIso(),
                Constants.Meetings.CREATE_START_TIMEZONE: TZ_TO_ZOOM_TZ[start.zoneName],
                Constants.Meetings.CREATE_DURATION: duration.seconds // 60,
                Constants.Meetings.CREATE_TYPE: Constants.Meetings.TYPE_SCHEDULED,
            },
            timeout=Constants.TIMEOUT
        )
        req.raise_for_status()
        logger.info("ZoomAPI: Created meeting")
        response = req.json()
        return (response[Constants.Meetings.RESPONSE_JOIN_URL_KEY], response[Constants.Meetings.RESPONSE_ID_KEY])
