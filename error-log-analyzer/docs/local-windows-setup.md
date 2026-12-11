# Running the TCS AI-Driven Application Error Log Analyzer on Windows

**Short answer: yes.** The analyzer runs on a Windows 10 or 11 laptop with Python 3.11 or newer. It needs no cloud service and no LLM. Three demo modes are available:

| Mode | What it shows | Needs |
| --- | --- | --- |
| `sample` | A fixed 90-minute incident from bundled sample logs: deployment, new error template, blast radius, guides | Python only, fully offline |
| `live` | Real time: a generator writes three applications' logs to files, the analyzer tails them every few seconds, and you inject incidents from the sidebar | Python only, fully offline |
| `docker` | Real time through real platforms: the generator writes to Splunk, Elasticsearch and Loki, and the analyzer reads them back through its read-only connectors | Python and Docker Desktop |

## Hardware

| | `sample` and `live` | `docker` |
| --- | --- | --- |
| RAM | 8 GB | 16 GB (Splunk and Elasticsearch use about 4 GB together) |
| Free disk | 2 GB | 10 GB (container images) |
| GPU | Not needed | Not needed |

A local LLM is optional. With [Ollama](https://ollama.com/download/windows) an 8B model needs about 8 GB more RAM, and a GPU makes it fast enough for a live demo.

## Install the prerequisites

In PowerShell:

```powershell
winget install Python.Python.3.12
```

```powershell
winget install Git.Git
```

Only for the `docker` mode:

```powershell
winget install Docker.DockerDesktop
```

Start Docker Desktop once after installing it and let it finish setting up WSL2.

## Start a demo

Open a new PowerShell window so the new commands are on the path, then:

```powershell
git clone https://github.com/cskaruppu/usecasewifriday.git
```

```powershell
cd usecasewifriday\error-log-analyzer\analyzer
```

```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\local\start-demo.ps1 -Mode sample
```

Change `-Mode sample` to `-Mode live` or `-Mode docker` for the other modes. The first run creates `.venv` and installs the packages, which takes a few minutes. Later runs start in seconds; add `-SkipInstall` to skip the package check.

The browser opens at <http://localhost:8501>. Sign in as `engineer` with password `engineer-demo`. The other demo users are `viewer`, `sre`, `km` (knowledge manager) and `admin`, each with the password `<name>-demo`. Press Ctrl+C in the PowerShell window to stop everything.

Without the script, the same steps are:

```powershell
py -3.12 -m venv .venv
```

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

```powershell
.\.venv\Scripts\python.exe -m error_log_analyzer sample
```

Use `demo` instead of `sample` for the live mode, or `demo --docker` once the containers are running.

### The `docker` mode

The script starts Elasticsearch, Splunk and Loki with `deploy\local\docker-compose.yml` and waits until they answer. Splunk takes one to two minutes the first time. The demo passwords are in `deploy\local\.env.example`; copy it to `deploy\local\.env` to change them. All ports are bound to 127.0.0.1, so nothing is reachable from the network.

| Platform | Address | Sign-in |
| --- | --- | --- |
| Splunk Web | <http://localhost:8000> | `admin` / `SPLUNK_PASSWORD` |
| Elasticsearch | <http://localhost:9200> | `elastic` / `ELASTIC_PASSWORD` |
| Kibana (optional) | <http://localhost:5601> | `elastic` / `ELASTIC_PASSWORD` |
| Loki | <http://localhost:3100> | none |

Kibana is not started by default. Start it with:

```powershell
docker compose -f deploy\local\docker-compose.yml --profile kibana up -d
```

The analyzer's API listens on port 8100, the UI on 8501 and the demo generator's control port on 8765.

In live mode, inject a failure from the sidebar (Demo scenarios), for example `jvm-heap-oom`, `node-heap-oom` or `memory-pressure` for out-of-memory crashes with Kubernetes OOMKilled restarts. The full list is in the analyzer README. Static out-of-memory sample logs are in `analyzer\data\sample_logs\out-of-memory\` (see `docs\sample-dumps\out-of-memory\README.md`).

## Add an LLM (optional)

Without an LLM, the analyzer runs in evidence mode: every guide is built from the cited log lines, runbooks and past incidents, offline and repeatable. An LLM improves the reasoning and wording. Set these variables in the PowerShell window before you start a demo.

For a local model with Ollama:

```powershell
ollama pull llama3.1:8b
```

```powershell
$env:LLM_PROVIDER = "ollama"; $env:LLM_MODEL = "ollama/llama3.1:8b"; $env:LLM_API_BASE = "http://localhost:11434"
```

For Azure OpenAI:

```powershell
$env:LLM_PROVIDER = "azure"; $env:LLM_MODEL = "azure/<deployment>"; $env:LLM_API_BASE = "https://<resource>.openai.azure.com"; $env:LLM_API_KEY = "<key>"
```

Any model that LiteLLM supports works the same way. Log text is masked before it reaches the model, whichever you choose.

## Connect your own Splunk, Elastic, Loki or ServiceNow

Copy `config\live.example.yaml` to `config\live.yaml`, keep the sources you need and set their addresses. Every option of every connector is in `config\examples\connectors.example.yaml`. Put credentials in environment variables, which the file refers to as `${NAME}`; never write them into the file. Use read-only accounts. Then check every connection:

```powershell
.\.venv\Scripts\python.exe -m error_log_analyzer check --config config\live.yaml
```

Check what each source returns, normalized and masked, then start real-time analysis:

```powershell
.\.venv\Scripts\python.exe -m error_log_analyzer sample-dump --config config\live.yaml --minutes 15
```

```powershell
.\.venv\Scripts\python.exe -m error_log_analyzer start --config config\live.yaml
```

[Connecting platforms](connecting-platforms.md) walks through each platform: the read-only account to create, the field mapping and troubleshooting. [Sample dumps](sample-dumps/) shows what each platform returns.

## Demo-day checklist

- **Run the demo once at the venue's network or with Wi-Fi off.** The `sample` and `live` modes need no network after installation.
- **Start the `docker` mode 5 minutes early** so Splunk is ready, or keep the containers running from the rehearsal.
- **Pull the Ollama model beforehand** if you use one, and keep evidence mode as the fallback: unset `LLM_PROVIDER` and restart.
- **Each start begins clean.** Demo state is cleared at every start; to keep it, start with `python -m error_log_analyzer demo --keep`.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| "running scripts is disabled on this system" | Start the script with `powershell -ExecutionPolicy Bypass -File …` as above |
| `pip install` fails behind a corporate proxy | `$env:HTTPS_PROXY = "http://proxy:port"`, then run the script again |
| A port is already in use (8100, 8501 or 8765) | Close the other program, or stop an earlier demo that is still running |
| Splunk never becomes ready | `docker compose -f deploy\local\docker-compose.yml logs splunk`; give Docker Desktop at least 6 GB of memory in its settings |
| Elasticsearch exits at start | Give Docker Desktop more memory; Elasticsearch is set to a 1 GB heap |
