from pydantic import BaseModel, HttpUrl

from app.core.settings import NO_IMAGE_TYPE


class AnalyzeRequest(BaseModel):
    taskId: str
    prompt: str
    itemType: str = NO_IMAGE_TYPE
    imageUrls: list[HttpUrl] = []


class AnalyzeAccepted(BaseModel):
    taskId: str
    itemType: str
    status: str = "pending"
