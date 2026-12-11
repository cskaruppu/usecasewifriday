# Running LogSage locally on Windows

**Short answer: yes.** The MVP (use cases 1 to 3 on synthetic data) runs on a Windows 10 or 11 laptop with Python. Only the production pieces need a substitute for the demo: vLLM, Kafka, Keycloak and OpenShift AI. Everything else in the design is a pip package.

## Hardware

| | Minimum | Comfortable |
| --- | --- | --- |
| RAM | 16 GB | 32 GB |
| Free disk | 15 GB | 30 GB |
| GPU | None, if you use a cloud LLM API | NVIDIA with 8 GB+ VRAM, for a local model |
| Extras | — | WSL2 and Docker Desktop, only for the optional Loki and Langfuse containers |

## What changes on a laptop

| Design component | On a Windows laptop | Notes |
| --- | --- | --- |
| LLM serving (vLLM on OpenShift AI) | [Ollama for Windows](https://ollama.com/download/windows) with an 8B model such as `llama3.1:8b` or `qwen2.5:7b`, or a cloud API key (Azure OpenAI, Anthropic, OpenAI) behind LiteLLM | vLLM is Linux-only (WSL2 is possible). On CPU alone an 8B model can take a minute or more per guide, so use a GPU, a cloud API, or pre-computed guides for the live demo |
| LangChain, LangGraph, LiteLLM | Same, via pip | |
| Embeddings (bge-m3) | `bge-small-en-v1.5` on CPU via sentence-transformers; move to bge-m3 later | bge-m3 is about 2.3 GB and slower on CPU |
| Reranker | `bge-reranker-base` on CPU, or leave it out of the first cut | |
| Vector store (Qdrant or pgvector) | Qdrant local mode: `QdrantClient(path="./qdrant_data")` | No server to install |
| BM25 | `rank-bm25` | |
| Log parsing (Drain3, Grok) | Same, via pip | Pure Python |
| Masking (Presidio) | Same, plus the spaCy model `en_core_web_lg` (about 600 MB) or `en_core_web_sm` | |
| Streaming (Redis Streams, Kafka) | A Python generator that replays the synthetic logs with timestamps | Redis has no official native Windows build; use Docker or WSL2 only if you need it |
| Log sources (Splunk, Elastic, Loki) | File upload plus the synthetic stream for the core demo. Optionally Loki, Grafana and Grafana MCP in Docker Desktop | Splunk Enterprise has a Windows trial but is heavy on a laptop |
| Custom MCP servers (FastMCP) | Same, run as local processes | |
| Identity (Keycloak) | `streamlit-authenticator` with bcrypt passwords | As the design already plans for the MVP |
| LLM observability (Langfuse) | Leave out, or run it in Docker Desktop | |
| Platform (OpenShift AI) | Not needed for the demo | |

## Run the UI mockup (10 minutes)

The [UI mockup](../ui_mockup/) is a clickable Streamlit app with sample data. Use it to rehearse the demo flow before the pipeline exists.

In PowerShell:

```powershell
winget install Python.Python.3.12
```

```powershell
winget install Git.Git
```

Open a new PowerShell window so the new commands are on the path, then:

```powershell
git clone https://github.com/cskaruppu/usecasewifriday.git
```

```powershell
cd usecasewifriday
```

```powershell
py -3.12 -m venv .venv
```

```powershell
.\.venv\Scripts\Activate.ps1
```

If PowerShell refuses to run the activation script, allow local scripts for your user once, then activate again:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

```powershell
pip install -r error-log-analyzer\ui_mockup\requirements.txt
```

```powershell
streamlit run error-log-analyzer\ui_mockup\app.py
```

The app opens at http://localhost:8501.

## Packages for the full MVP

When the build starts, the MVP adds these to the mockup's requirements (pin versions at that point):

```text
langgraph  langchain  litellm  pydantic
drain3  presidio-analyzer  presidio-anonymizer  spacy
qdrant-client  rank-bm25  sentence-transformers
fastmcp  streamlit-authenticator
```

Use Python 3.11 or 3.12; they have the widest wheel coverage for spaCy and PyTorch on Windows.

## Demo-day checklist

- **Pre-compute the guides** for the demo scenarios. The design's guide cache serves known templates without an LLM call, so this is how the real system behaves, not a shortcut.
- **Download models beforehand**: run `ollama pull` for the chat model, and load the embedding model once so it is cached. Venue Wi-Fi is not a dependency you want.
- **Keep a cloud API key as a fallback** if the local model is slow. The demo uses synthetic data only, so no client data leaves the laptop either way.
- **Close other heavy apps.** A local 8B model, the embedding model and a browser together use most of 16 GB.
