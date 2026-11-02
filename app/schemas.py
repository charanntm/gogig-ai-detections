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
    # The item_type each entry of imageUrls came from, same order/length.
    # Three shapes, by length:
    #   0   ordinary single-image call -- itemType above already says
    #       which photo it was.
    #   1   one piece of a SPLIT bundle: a propertyName with several
    #       item_types dispatched as several /analyze calls, each sent
    #       ONE photo and getting its OWN answer, merged into
    #       resultMetadata.responses[itemTypes[0]] so the pieces
    #       accumulate on one row instead of clobbering each other.
    #   2+  a COMBINED call: every photo sent together in ONE call, read
    #       by Claude in the SAME prompt, producing ONE combined answer
    #       for the whole propertyName -- resultMetadata then pairs each
    #       imageUrls entry with the itemTypes entry it came from (same
    #       order), so a reviewer can tell which photos fed that answer.
    #       A length that doesn't match imageUrls skips the pairing
    #       rather than guessing, but the result is still written.
    # See app/routers/analyze.py's is_bundle_piece / is_combined_multi.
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
