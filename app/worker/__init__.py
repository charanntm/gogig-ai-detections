"""The pull worker: runs a local vision model over the tasks gogig-detections
is waiting on.

Why it pulls instead of being called: this process runs on a laptop behind
NAT, so nothing in ECS can open a connection to it. gogig-detections'
`ai_analysis` action marks each task's TaskActionResults row `awaiting_ai` and
this worker claims the work over HTTP:

    GET  {DETECTIONS_BASE_URL}/ai-analysis/tasks    what to analyse
    POST {DETECTIONS_BASE_URL}/ai-analysis/results  the answer

It holds no database credentials and no copy of the prompts — the prompt and
the image URLs arrive with the work, and gogig-detections does all the
interpretation (parsing, flags, the row write). This worker's only job is the
model call.

One module per concern:

    settings.py        env config, validated at startup
    detections_api.py  the two HTTP calls above
    images.py          fetch an image URL and base64 it for the model
    ollama_runner.py   one prompt + images -> one answer
    runner.py          one task: run its calls, post its answers
    loop.py            poll, process, back off, shut down cleanly
    __main__.py        `python -m app.worker`
"""
