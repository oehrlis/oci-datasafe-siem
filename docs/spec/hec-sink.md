# HEC test sink - functional specification

Status: draft 1, 2026-12-18. Location in the repository: `tools/hec-sink/`. Built from the public Splunk HEC
documentation only ([sources.md](sources.md)); no Splunk software is needed.

## Purpose

A small, deterministic stand-in for a Splunk HTTP Event Collector for three uses:

1. **Unit and integration tests** of the forwarder (in-process or as a local server).
2. **CI** without network access to any Splunk.
3. **Lab equivalence runs**: two forwarders send to one sink each (Container Instance); the sink writes JSON
   Lines to a file that is uploaded to Object Storage and compared by script ([scripts.md](scripts.md)).

## Interface

| Endpoint | Behaviour |
| --- | --- |
| `POST /services/collector/event` | Accepts one or more JSON event objects in the body, concatenated or newline-separated. Optional `/1.0` suffix accepted |
| `GET /services/collector/health` | `200 {"text":"HEC is healthy","code":17}` while running, `503` with code 18 when configured as unhealthy |
| `GET /sink/stats` | Test helper: counts of requests, accepted events, rejected requests by status |
| `POST /sink/control` | Test helper (disabled unless `--control` is set): change the failure plan at run time |

Responses follow the HEC documentation: JSON body with `text` and `code`.

| Situation | Status | Body (`code`, `text`) |
| --- | --- | --- |
| Accepted | 200 | `0`, `Success` |
| No `Authorization` header | 401 | `2`, `Token is required` |
| Header not of the form `Splunk <token>` | 401 | `3`, `Invalid authorization` |
| Unknown token | 403 | `4`, `Invalid token` |
| Body empty | 400 | `5`, `No data` |
| Body not parseable as JSON objects | 400 | `6`, `Invalid data format` |
| Event object without `event` field, or with an empty `event` | 400 | `12`, `Event field is required` / `13`, `Event field cannot be blank` |
| Body larger than the configured maximum | 413 | `Content-Length of <n> too large (maximum is <m>)` |
| Failure plan says "busy" | 503 | `9`, `Server is busy` |
| Failure plan says "throttle" | 429 | - |

Validation is all-or-nothing per request, as with the real HEC: a request with one invalid event is rejected as a
whole and nothing of it is stored. The `invalid-event-number` field of the HEC response is included for code 6, 12
and 13 (zero-based index of the first bad event).

## Configuration

Command-line options (environment variables with prefix `HECSINK_` as alternatives):

| Option | Default | Meaning |
| --- | --- | --- |
| `--listen` | `127.0.0.1:8088` | Address and port |
| `--token` | - (required, repeatable) | Accepted tokens |
| `--out` | `out/events.jsonl` | Output file; one line per accepted event: the event object as received plus `_sink` with `received_at` (UTC), `request_seq`, `token_suffix` (last 4 characters) |
| `--max-bytes` | `1000000` | Maximum body size |
| `--tls-cert` / `--tls-key` | - | Serve HTTPS when both are given (self-signed certificates for tests) |
| `--fail-plan` | - | Deterministic failure plan, see below |
| `--reject-field` | - | `name=value`: any event whose `event.<name>` equals the value makes the whole request fail with 400 code 6 (poison record simulation) |
| `--latency-ms` | `0` | Delay before each response |
| `--control` | off | Enable `POST /sink/control` |

Failure plan: comma-separated list of `<request range>:<status>`, applied by request sequence number (1-based),
e.g. `1-3:503,10:429,20-21:500`. Requests outside every range are processed normally. The plan makes retry and
back-pressure tests reproducible without timing tricks.

## Non-functional requirements

- Python standard library only (no framework), single file plus a thin package for tests; usable in-process from
  tests (start on port 0, read the bound port).
- Output writes are flushed per request; the file is append-only and safe to read while the sink runs.
- Container image for the lab (same base image rules as the forwarder, non-root, port 8088).
- Logs one JSON line per request: sequence, status, event count, bytes, duration.

## Acceptance criteria

1. A request with three valid events returns 200 code 0 and adds three lines to the output file.
2. Missing, malformed and unknown tokens produce 401/401/403 with codes 2/3/4.
3. With `--fail-plan 1-2:503`, the first two requests get 503 code 9 and store nothing; the third with the same
   body gets 200.
4. With `--reject-field id=X`, a request containing an event with `event.id == "X"` gets 400 code 6 and stores
   nothing; a request without it is stored.
5. A body above `--max-bytes` gets 413.
6. The sink's own test suite runs without network access other than loopback.
