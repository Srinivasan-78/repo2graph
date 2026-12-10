# Repo map: mini_src

files: 5  nodes: 11  edges: 12
languages: python=3, md=1

## Most depended-on files
- pkg/audit.py (in=1)

## Most called symbols
- pkg/audit.py::audit_event (function, in=1)

## Top entry points
- `route_request` - pkg/gateway.py (reach 1)

---

### [cite: docs/notes.md:1-9] `docs/notes.md` (seed)
# Notes

The gateway dispatches an inbound request to a handler.
# Notes

The gateway dispatches an inbound request to a handler.
# Notes

The gateway dispatches an inbound request to a handler.


### [cite: pkg/audit.py:2-7] `audit_event` (seed)
def audit_event(name):
    """Append one entry to the tamper evident journal of handled events.

    The journal is append only so that a later reader can replay it verbatim.
    """
    return {"event": name}

### [cite: pkg/gateway.py:5-13] `route_request` (seed)
def route_request(request):
    """Dispatch one inbound request to its handler and record the outcome.

    The router keeps no state of its own, which makes it safe to call from any
    worker thread, and it deliberately never touches a socket or a clock.
    """
    handler = request.get("handler")
    audit_event(handler)
    return handler


