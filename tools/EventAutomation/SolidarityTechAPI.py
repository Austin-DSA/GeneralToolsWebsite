"""
Module to interact with the Solidarity TechAPI
"""
from dataclasses import dataclass
from enum import Enum
from typing import Self, Any
import logging
import time

import requests

from ..timezones import DateTimeWithAcceptedTimeZone

logger = logging.getLogger(__name__)

class STAPIException(Exception):
    pass

class NullCheckedDict:
    def __init__(self, d: dict[str,Any]) -> None:
        if not isinstance(d, dict):
            logger.error("Attempted to create NullCheckedDict with non-dict object %s", d)
            raise STAPIException(f"Attempted to create NullCheckedDIct with non-dict object {d}")
        self.d = d

    def hasNonnull(self, key: str) -> bool:
        if key not in self.d or self.d[key] is None or self.d[key] == "":
            return False
        return True

    def getInt(self, key: str) -> int:
        if not self.hasNonnull(key=key):
            logger.error("Attempted to get an int for %s but the value is None or empty", key)
            raise STAPIException(f"Attempted to get an int for {key} but the value is None or Empty")
        v = self.d[key]
        # Attempt to corece into int
        if not isinstance(v, int):
            try:
                v = int(v)
            except (ValueError,TypeError) as exc:
                logger.error("Failed to coerece %s for key %s into an int", v, key)
                raise STAPIException(f"Failed to coerce {v} for key {key} into an int") from exc
        return v

    def getString(self, key: str) -> str:
        if not self.hasNonnull(key=key):
            logger.error("Attempted to get an int for %s but the value is None or empty", key)
            raise STAPIException(f"Attempted to get an int for {key} but the value is None or Empty")
        v = self.d[key]
        if not isinstance(v, str):
            logger.error("Value %s for key %s is not a string", v, key)
            raise STAPIException(f"Value {v} for key {key} is not a string")
        return v

    def getObject(self, key: str) -> Any:
        if not self.hasNonnull(key=key):
            logger.error("Attempted to get an object for %s but the value is None or empty", key)
            raise STAPIException(f"Attempted to get an object for {key} but the value is None or empty")
        return self.d[key]
    

class Constants:
    RETRY_STATUS = 429
    RETRY_SEC_HEADER = "Retry-After"
    API_ROOT = "api.solidarity.tech/v1"

class RequestMethod(Enum):
    POST = "POST"
    PUT = "PUT"
    DELETE = "DELETE"
    PATCH = "PATCH"

class EventTypes(Enum):
    VIRTUAL = "virtual"
    IN_PERSON = "in_person"
    HYBRID = "hybrid"

class Endpoint:
    """
    The Urls for the various endpoints
    """
    def __init__(self, url: str):
        self._url = url
    
    def url(self) -> str:
        return self._url
    
    @classmethod
    def createEventEndpoint(cls) -> Self:
        return cls(url=f"https://{Constants.API_ROOT}/events")

    @classmethod
    def createEventPageEndpoint(cls, eventId: int) -> Self:
        return cls(url=f"https://{Constants.API_ROOT}/events/{eventId}/page")

    @classmethod
    def eventEndpoint(cls, eventId: int) -> Self:
        return cls(url=f"https://{Constants.API_ROOT}/events/{eventId}")
    
    @classmethod
    def pageEndpoint(cls, pageId: int) -> Self:
        return cls(url=f"https://{Constants.API_ROOT}/pages/{pageId}")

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
    scopeId: int

class LocationAddress:
    def __init__(self, address: str) -> None:
        self.address = address

    # @classmethod
    # def fromUrl(cls, url: str) -> Self:
    #     return cls(address=url)

    @classmethod
    def fromFullStreetAddress(cls, fullStreetAddress: str) -> Self:
        return cls(address=fullStreetAddress)

    @classmethod
    def fromStreetAddress(cls, streetAddress: str, city: str, state: str, zipcode: str, country: str) -> Self:
        return cls(address=f"{streetAddress}, {city} {state}, {zipcode} {country}")

    @classmethod
    def anonymousStreetAddress(cls) -> Self:
        return cls(address="-, Austin TX, 78701 US")


@dataclass(frozen=True)
class CreateEventInfo:
    """
    Parameters needed to create an event
    """
    title: str
    start: DateTimeWithAcceptedTimeZone
    end: DateTimeWithAcceptedTimeZone
    locationAddress: LocationAddress | None
    locationName: str | None
    eventType: EventTypes
    virtualMeetingLink: str | None
    pageHTML: str
    imageURL: str | None

    @classmethod
    def inPersonEvent(cls,
        title: str, 
        start: DateTimeWithAcceptedTimeZone, 
        end: DateTimeWithAcceptedTimeZone,
        locationAddress: LocationAddress,
        locationName: str,
        imageURL: str,
        pageHTML: str
        ) -> Self:
        return cls(title=title,
                   start=start,
                   end=end,
                   locationAddress=locationAddress,
                   locationName=locationName,
                   eventType=EventTypes.IN_PERSON,
                   virtualMeetingLink=None,
                   imageURL=imageURL,
                   pageHTML=pageHTML
                   )

    @classmethod
    def anonymousInPersonEvent(cls,
        title: str, 
        start: DateTimeWithAcceptedTimeZone, 
        end: DateTimeWithAcceptedTimeZone,
        imageURL: str,
        pageHTML: str
        ) -> Self:
        return cls(title=title,
                    start=start,
                    end=end,
                    locationAddress=LocationAddress.anonymousStreetAddress(),
                    locationName="Location will be sent to RSVPs",
                    eventType=EventTypes.IN_PERSON,
                    virtualMeetingLink=None,
                    imageURL=imageURL,
                    pageHTML=pageHTML
                    )
    
    @classmethod
    def hybridEvent(cls,
        title: str, 
        start: DateTimeWithAcceptedTimeZone, 
        end: DateTimeWithAcceptedTimeZone,
        locationAddress: LocationAddress,
        locationName: str,
        virtualMeetingLink: str,
        imageURL: str,
        pageHTML: str
        ) -> Self:
        return cls(title=title,
                    start=start,
                    end=end,
                    locationAddress=locationAddress,
                    locationName=locationName,
                    eventType=EventTypes.HYBRID,
                    virtualMeetingLink=virtualMeetingLink,
                    imageURL=imageURL,
                    pageHTML=pageHTML
                    )

    @classmethod
    def virtualEvent(cls,
        title: str, 
        start: DateTimeWithAcceptedTimeZone, 
        end: DateTimeWithAcceptedTimeZone,
        virtualMeetingLink: str,
        imageURL: str,
        pageHTML: str
        ) -> Self:
        return cls(title=title,
                    start=start,
                    end=end,
                    locationAddress=None,
                    locationName=None,
                    eventType=EventTypes.VIRTUAL,
                    virtualMeetingLink=virtualMeetingLink,
                    imageURL=imageURL,
                    pageHTML=pageHTML
                    )


@dataclass(frozen=True)
class CreateEventResponse:
    """
    The response from creating an event
    """
    eventId: int
    eventManageURL: str
    eventPageId: int
    eventPageURL: str

@dataclass(frozen=True)
class CreateEventPageInfo:
    """
    The info needed to create an event page
    """
    eventId: int
    pageHTML: str
    imageURL: str | None

@dataclass(frozen=True)
class CreateEventPageResponse:
    """
    The response for creating an event page
    """
    eventPageId: int
    eventPageURL: str

@dataclass(frozen=True)
class UpdateEventTitleInfo:
    """
    Parameters needed to move an event
    """
    newTitle: str
    eventId: int

@dataclass(frozen=True)
class UpdateEventTitleResponse:
    """
    The response from moving an event
    """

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
            interval = 30
            if Constants.RETRY_SEC_HEADER in response.headers:
                try:
                    interval = int(response.headers[Constants.RETRY_SEC_HEADER])
                except ValueError:
                    interval = 30
            return interval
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
        if response is None:
            raise RequestError("Failed all retries", method, endpoint, -1, "None response object")
        raise RequestError("Failed all retries", method, endpoint, response.status_code, response.text)           


    def _checkCommonStatusErrors(self, response: requests.Response, message: str, checkOk: bool = True):
        """
        Logs error and throws exception for 401, 404, and 422 which is common among many APIs
        """
        if response.status_code == 401:
            logger.error("Recieved failure status 401 for invalid API key: %s", message)
            raise STAPIException(f"Recieved failure status 401 for invalid API key: {message}")
        if  response.status_code == 404:
            logger.error("Recieved failure 404 for not found: %s", message)
            raise STAPIException(f"Recieved failure 404 for not found: {message}")
        if response.status_code == 422:
            logger.error("Recieved failure 422 for validation error: %s - %s", response.text, message)
            raise STAPIException(f"Recieved failure 422 for validation error: {response.text} - {message}")
        if checkOk and not response.ok:
            logger.error("Recieved unknown error: %d - %s - %s", response.status_code, response.text, message)
            raise STAPIException(f"Recieved unknown error: {response.status_code} - {response.text} - {message}")


    def createEventPage(self, createEventPageInfo: CreateEventPageInfo) -> CreateEventPageResponse:
        logger.info("Creating event page for %s", createEventPageInfo)
        body = {
            "content" : createEventPageInfo.pageHTML,
        }
        if createEventPageInfo.imageURL is not None:
            body["image_url"] = createEventPageInfo.imageURL
        createPageResponse = self._makeRequest(
            endpoint=Endpoint.createEventPageEndpoint(eventId=createEventPageInfo.eventId),
            method=RequestMethod.POST,
            body=body,
            params=None)
        # Don't check OK since we accept OK and 409 as success
        self._checkCommonStatusErrors(createPageResponse, f"Failed to create page for {createEventPageInfo}", checkOk=False)
        if not createPageResponse.ok and createPageResponse.status_code != 409:
            logger.error("Couldn't create event page due to unknown error: %d - %s - %s", createPageResponse.status_code, createPageResponse.text, createEventPageInfo)
            raise STAPIException(f"Couldn't create event page due to unknown error: {createPageResponse.status_code} - {createPageResponse.text} - {createEventPageInfo}")
        
        createPageJson = NullCheckedDict(d=createPageResponse.json())
        data = NullCheckedDict(d=createPageJson.getObject("data"))

        eventPageId = data.getInt("event_page_id")
        eventPageUrl = data.getString("event_page_url")
        logger.info("Created event page for %s", createEventPageInfo)
        return CreateEventPageResponse(eventPageId=eventPageId,eventPageURL=eventPageUrl)
    
    def createEvent(self, eventInfo: CreateEventInfo) -> CreateEventResponse:
        body = {
            "title" : eventInfo.title,
            "event_type" : eventInfo.eventType.value,
            "start_time" : eventInfo.start.unixTimestamp(),
            "end_time" : eventInfo.end.unixTimestamp(),
            "scope_id" : self._config.scopeId,
            "scope_type" : "Chapter"
        }
        if eventInfo.eventType == EventTypes.VIRTUAL:
            if eventInfo.virtualMeetingLink is None:
                logger.error("Attempted to create a virtual event where the meeting link was none")
                raise STAPIException("Attempted to create a virtual event where the meeting link was none")
            body["location_address"] = eventInfo.virtualMeetingLink
        elif eventInfo.eventType == EventTypes.HYBRID or eventInfo.eventType == EventTypes.IN_PERSON:
            # Both hybrid and in person events require a non-null location address
            if eventInfo.locationAddress is None:
                logger.error("Attempted to create in person or hybrid event where the location address was none")
                raise STAPIException("Attempted to create in person or hybrid event where the location address was none")
            body["location_address"] = eventInfo.locationAddress.address
            if eventInfo.locationName is not None:
                body["location_name"] = eventInfo.locationName
            if eventInfo.eventType == EventTypes.HYBRID:
                if eventInfo.virtualMeetingLink is None:
                    logger.error("Attempted to create a hrybid event where the meeting link was none")
                    raise STAPIException("Attempted to create a hybrid event where the meeting link was none")
                body["virtual_url"] = eventInfo.virtualMeetingLink
        
        createEventResponse = self._makeRequest(
            endpoint=Endpoint.createEventEndpoint(),
            method=RequestMethod.POST,
            body=body,
            params=None
        )
        self._checkCommonStatusErrors(createEventResponse, f"Failed to create event for {eventInfo}")

        createEventJson = NullCheckedDict(d=createEventResponse.json())
        data = NullCheckedDict(d=createEventJson.getObject("data"))
        eventId = data.getInt("id")
        eventManageURL = f"https://dashboard.solidarity.tech/events/{eventId}"

        if data.hasNonnull("event_page_url") and data.hasNonnull("event_page_id"):
            logger.info("Event page already exists. Created event %s", eventInfo)
            eventPageURL = data.getString("event_page_url")
            eventPageId = data.getInt("event_page_id")
            return CreateEventResponse(eventId=eventId, eventManageURL= eventManageURL,eventPageURL=eventPageURL, eventPageId=eventPageId)
        logger.info("Creating event page for %s", eventInfo)
        eventPageResponse = self.createEventPage(createEventPageInfo=CreateEventPageInfo(
            eventId=eventId,
            pageHTML=eventInfo.pageHTML,
            imageURL=eventInfo.imageURL
            ))
        logger.info("Successfully created event page for %s", eventInfo)
        return CreateEventResponse(eventId=eventId, eventManageURL=eventManageURL, eventPageURL=eventPageResponse.eventPageURL, eventPageId=eventPageResponse.eventPageId)

    # TODO: Implement updating an event, it will be a bit more complicated since we will need to manage the page vs the event vs the session
    def updateEventTitle(self, eventInfo: UpdateEventTitleInfo):
        pass

    def deleteEvent(self, eventInfo: DeleteEventInfo):
        """
        Deletes an event. Throws RequestError on failure.
        """
        logger.info("Attempting to delete event %d", eventInfo.eventId)
        response = self._makeRequest(
            endpoint=Endpoint.eventEndpoint(eventId=eventInfo.eventId),
            method=RequestMethod.DELETE,
            body=None,
            params=None
        )
        self._checkCommonStatusErrors(response, message=f"Failed to delete event {eventInfo}")
        logger.info("Event deleted, checking page")
        jsonResponse = NullCheckedDict(d=response.json())
        if not jsonResponse.hasNonnull("event_page_id"):
            logger.info("Event had no page, done.")
            return
        eventPageId = jsonResponse.getInt("event_page_id")
        logger.info("Attempting to unpublish event page %d", eventPageId)
        response = self._makeRequest(
            endpoint=Endpoint.pageEndpoint(pageId=eventPageId),
            method=RequestMethod.PATCH,
            body={
                "published" : False
            },
            params=None
        )
        self._checkCommonStatusErrors(response, message=f"Failed to unpublish page {eventPageId}")
        logger.info("Unpublished page %d", eventPageId)
