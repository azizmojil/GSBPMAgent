# GSBPM Agent

GSBPM Agent is a survey quality-assurance service that maps SaaS events to the
[Generic Statistical Business Process Model (GSBPM)](https://statswiki.unece.org/display/GSBPM)
and assesses whether the supplied evidence adheres to the selected activity.

## Architecture: Diamond Swarm

The Django API processes each authenticated event through a robust LangGraph "Diamond" architecture:

1. **Ingest & Normalize**: Redact sensitive values from the payload and normalize the data.
2. **Phase Classification**: Classify the event against the local GSBPM reference deterministically.
3. **Irrelevance Interceptor**: If the semantic match confidence falls below `0.1`, the workflow bypasses the LLM and instantly returns a rejection for irrelevant payloads.
4. **Horizontal Phase Agents**: Events are routed dynamically to one of 8 specialized GSBPM Phase Agents. These experts determine the exact subprocess and activity, then prompt the LLM to output a strict JSON assessment (including a `verdict_of_relevance` and `adherence_status`).
5. **Validation & Review Gate**: Converges back into a single pipeline where a risk validator flags the event for human review if the confidence is low or the action contains high-impact terms (`approve`, `delete`, `destroy`, `publish`, or `release`).
6. **Format & Return**: Packages the classification, reasoning, and gaps into the final API response.

Events are isolated by tenant, deduplicated by event ID, checkpointed in SQLite,
and retained for a configurable period. Common sensitive fields are redacted
before payloads are persisted or sent to a model.

## Requirements

- Python 3.10 or later
- SQLite
- Optional inference backend:
  - Gemini API (Recommended for fast JSON evaluation)
  - [Ollama](https://ollama.com/) with `qwen2.5:3b`
  - A GGUF model supported by `llama-cpp-python`
  - A Hugging Face Transformers model

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
```

Configure at least one tenant API key. For local HTTP development, disable the
production HTTPS redirect:

```bash
export GSBPM_API_KEYS='{"tenant-a":"replace-with-a-secret"}'
export DJANGO_SECRET_KEY='replace-with-a-secret'
export DJANGO_DEBUG=true
export DJANGO_SECURE_SSL_REDIRECT=false
```

Select a model backend (Gemini is recommended for optimal strict JSON parsing):

```bash
# Gemini API
export GSBPM_LLM_BACKEND=gemini
export GEMINI_API_KEY="your-api-key"

# Alternatives:
# export GSBPM_LLM_BACKEND=ollama
# export OLLAMA_URL=http://localhost:11434
# export OLLAMA_MODEL=qwen2.5:3b
#
# export GSBPM_LLM_BACKEND=llama-cpp
# export GGUF_MODEL_PATH=/absolute/path/to/model.gguf
# 
# export GSBPM_LLM_BACKEND=transformers
# export TRANSFORMERS_MODEL=Qwen/Qwen2.5-0.5B-Instruct
```

Start the API:

```bash
python manage.py runserver
```

## API usage

Submit an event to `POST /api/v1/events/` with the tenant credentials in the
request headers:

```bash
curl -X POST http://127.0.0.1:8000/api/v1/events/ \
  -H 'Content-Type: application/json' \
  -H 'X-Tenant-ID: tenant-a' \
  -H 'X-API-Key: replace-with-a-secret' \
  -d '{
    "event_id": "evt-1",
    "action": "Collect data",
    "payload": {"records": 42, "email": "person@example.test"},
    "actor": {"id": "user-1", "role": "analyst"},
    "tenant_id": "tenant-a",
    "timestamp": "2026-07-14T18:22:00Z",
    "correlation": {"correlation_id": "corr-1", "trace_id": "trace-1"}
  }'
```

The response contains the selected GSBPM phase, subprocess, and activity,
together with the adherence assessment (`verdict_of_relevance`) and whether human review is required.
Resubmitting the same event ID for a tenant returns the original result.

Record classification feedback with:

```bash
curl -X POST http://127.0.0.1:8000/api/v1/events/evt-1/feedback/ \
  -H 'Content-Type: application/json' \
  -H 'X-Tenant-ID: tenant-a' \
  -H 'X-API-Key: replace-with-a-secret' \
  -d '{"correct": true}'
```

When `correct` is `false`, include `expected_phase_id`; expected subprocess and
activity IDs may also be supplied.

## Generating Architecture Diagrams

You can generate a Mermaid PNG of the LangGraph Diamond Swarm Architecture directly to your workspace using the built-in management command:

```bash
python manage.py generate_graph_image --output gsbpm_architecture.png
```

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `GSBPM_API_KEYS` | `{}` | JSON object mapping tenant IDs to API keys |
| `GSBPM_LLM_BACKEND` | unset | `gemini`, `ollama`, `llama-cpp`, or `transformers` |
| `GSBPM_CONFIDENCE_THRESHOLD` | `0.35` | Minimum confidence before human review |
| `GSBPM_EVENT_RETENTION_DAYS` | `30` | Event retention period |
| `GSBPM_CHECKPOINT_PATH` | `langgraph-checkpoints.sqlite3` | Workflow checkpoint database |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1,testserver` | Allowed HTTP hosts |
| `DJANGO_SECURE_SSL_REDIRECT` | `true` | Redirect HTTP requests to HTTPS |

## Tests

```bash
python manage.py test
```
