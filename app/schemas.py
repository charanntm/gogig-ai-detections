from pydantic import BaseModel, HttpUrl

from app.core.settings import NO_IMAGE_TYPE, PROPERTY_NAME


class AnalyzeRequest(BaseModel):
    taskId: str
    prompt: str
    itemType: str = NO_IMAGE_TYPE
    imageUrls: list[HttpUrl] = []
    # Which TaskActionResults.propertyName this result belongs under (e.g.
    # "findLeads", "wallPaintingAnalysis") -- lets one task get several
    # distinct analyses, each its own row. Defaults to the original fixed
    # name so an older caller that doesn't send this still behaves exactly
    # as before.
    propertyName: str = PROPERTY_NAME


class AnalyzeAccepted(BaseModel):
    taskId: str
    itemType: str
    status: str = "pending"
