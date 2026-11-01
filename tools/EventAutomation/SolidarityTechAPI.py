"""
Module to interact with a 
"""
from dataclasses import dataclass
from enum import Enum
from typing import Self
import logging
import time

import requests

logger = logging.getLogger(__name__)

class Constants:
    RETRY_STATUS = 429
    RETRY_SEC_HEADER = "Retry-After"
    API_ROOT = "api.solidarity.tech/v1"

class RequestMethod(Enum):
    POST = "POST"
    PUT = "PUT"
    DELETE = "DELETE"
    PATCH = "PATCH"

class Endpoint:
    """
    The Urls for the various endpoints
    """
    def __init__(self, url: str):
        self._url = url
    
    def url(self) -> str:
        return self._url
    
    @staticmethod
    def createEventEndpoint() -> Self:
        pass

    @staticmethod
    def createEventPageEndpoint(eventId: int) -> Self:
        pass

    @staticmethod
    def eventEndpoint(eventId: int) -> Self:
        return Endpoint(url=f"https://{Constants.API_ROOT}/events/{eventId}")
    
    @staticmethod
    def pageEndpoint(pageId: int) -> Self:
        return Endpoint(url=f"https://{Constants.API_ROOT}/pages/{pageId}")

class RequestError(Exception):
    def __init__(self, message: str, requestMethod: RequestMethod, endpoint: Endpoint, status: int, response: str):
        super().__init__(message)

        self.endpoint = endpoint
        self.requestMethod = requestMethod
        self.status = status
        self.response = response
    
    def __str__(self) -> str:
        orig = super().__str__()
        return f"SolidarityTechAPI: [{self.status}]Recieved \"{self.response}\" for {self.requestMethod} on {self.endpoint.url()}: {orig}"

@dataclass(frozen=True)
class APIConfig:
    """
    Config object for the API instance
    """
    token: str

@dataclass(frozen=True)
class CreateEventInfo:
    """
    Parameters needed to create an event
    """
    pass

@dataclass(frozen=True)
class CreateEventResponse:
    """
    The response from creating an event
    """
    pass

@dataclass(frozen=True)
class MoveEventInfo:
    """
    Parameters needed to move an event
    """
    pass

@dataclass(frozen=True)
class MoveEventResponse:
    """
    The response from moving an event
    """
    pass

@dataclass(frozen=True)
class DeleteEventInfo:
    """
    Parameters needed to delete an event
    """
    eventId: int


# Solidarity Tech allows for "Event Sessions" where one event can have multiple instances
# This looked interesting for things like Campaign meetings or other regularly occuring meetings
# However it seems the sessions share the exact same public page
# This would be a problem if someone wants to add sessions to an event since the zoom would be stale
# So instead just treat everything as a new event for now
# Maybe in the future we can add a UI for configuring multiple sessions at once, but it would need to be done at creation
class SolidarityTechAPI:
    def __init__(self, config: APIConfig):
        self._config = config

    def _heardersForRequest(self, hasContent: bool) -> dict[str,str]:
        headers = {
            "Authorization": f"Bearer {self._config.token}",
            "accept": "application/json"
        }
        if hasContent:
            headers["content-type"] = "application/json"
        return headers

    # Returns 0 if no retry is needed, otherwise returns the number of seconds to wait before retrying
    def _checkForRetry(self, response: requests.Response) -> int:
        if response.ok:
            return 0
        # 429 means throttle limit was hit
        # There should be a header that tells us how long to wait
        # If it doesn't exist wait 30 seconds
        if response.status_code == Constants.RETRY_STATUS:
            if Constants.RETRY_SEC_HEADER in response.headers:
                return response.headers[Constants.RETRY_SEC_HEADER]
            else:
                return 30
        # If we got any other error just wait 5 seconds
        return 5
    
    def _makeRequest(
        self, 
        endpoint: Endpoint, 
        method: RequestMethod, 
        body: dict | None, 
        params: dict | None
    ) -> requests.Response:
        headers = self._heardersForRequest(hasContent=body is not None)
        numRetries = 0
        maxRetries = 3
        response = None # Declare out here so we can ref last response at end of function
        while numRetries < maxRetries:
            logger.info(
                "Beginning attempt %d for %s request on %s with params %s and body %s",
                numRetries, 
                method.value,
                endpoint.url(),
                params,
                body
            )
            response = requests.request(
                method=method.value, 
                url=endpoint.url(),
                params=params,
                json=body,
                timeout=30,
                headers=headers
            )
            retrySleep = self._checkForRetry(response=response)
            if retrySleep == 0:
                logger.info(
                    "Successful response for %s request on %s. Returning %s",
                    method.value,
                    endpoint.url(),
                    response.text
                )
                return response
            if retrySleep < 0:
                logger.error("Got negative retry sleep %d. Bailing.", retrySleep)
                break
            # Could potentially change the conditions to be a little nicer, but this works
            # Don't want to make confusing logs that say we will sleep when we don'tuple
            # Also don't want unnecessary sleeps if we were going to bail anyway
            numRetries += 1
            if numRetries < maxRetries:
                logger.error(
                    "Got back an error %d and response %s for %s request on %s. Sleeping %d then retrying again.",
                    response.status_code,
                    response.text,
                    method.value,
                    endpoint.url,
                    retrySleep
                )
                time.sleep(retrySleep)
        # If we get here then we have failed all retries
        logger.error(
            "Failed all retries for %s request on %s with params %s and body %s.",
            method.value,
            endpoint.url(),
            params,
            body
        )
        raise RequestError("Failed all retries", method, endpoint, response.status_code, response.text)           

    
    def createEvent(self, eventInfo: CreateEventInfo, createPage=True) -> CreateEventResponse:
        pass

    def moveEvent(self, eventInfo: MoveEventInfo) -> MoveEventResponse:
        pass

    def deleteEvent(self, eventInfo: DeleteEventInfo):
        logger.info("Attempting to delete event %d", eventInfo.eventId)
        response = self._makeRequest(
            endpoint=Endpoint.eventEndpoint(eventId=eventInfo.eventId),
            method=RequestMethod.DELETE,
            body=None,
            params=None
        )
        jsonResponse = response.json()
        eventPageId = jsonResponse["event_page_id"]
        logger.info("Attempting to unpublish event page %d", eventPageId)
        self._makeRequest(
            endpoint=Endpoint.pageEndpoint(pageId=eventPageId),
            method=RequestMethod.PATCH,
            body={
                "published" : False
            },
            params=None
        )
