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
    # The item_type each entry of imageUrls came from, same order/length --
    # when a propertyName bundles several item_types' photos into one call,
    # Claude still gives one combined answer, but this lets resultMetadata
    # pair each image with the item_type it came from, so a reviewer can
    # tell which photos fed it. Empty (or mismatched length vs imageUrls)
    # falls back to not pairing -- the single-image case, where itemType
    # above already says which photo it was.
    itemTypes: list[str] = []


class AnalyzeAccepted(BaseModel):
    taskId: str
    itemType: str
    status: str = "pending"
    # Handle for GET /analyze/jobs/{taskId} -- identifies THIS enqueue among
    # several for the same task (a bundled propertyName fires one /analyze
    # per item_type, all sharing the taskId).
    jobId: str | None = None


class JobInfo(BaseModel):
    jobId: str
    taskId: str
    itemType: str
    propertyName: str
    itemTypes: list[str]
    imageCount: int
    state: str                      # queued | running | finished
    outcome: str | None = None      # success | no_result | failed
    errorType: str | None = None
    errorText: str | None = None
    queuedAt: float
    startedAt: float | None = None
    finishedAt: float | None = None
    elapsedSeconds: float | None = None


class JobsResponse(BaseModel):
    queued: int
    running: int
    finished: int
    jobs: list[JobInfo]
