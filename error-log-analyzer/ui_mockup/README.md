# LogSage UI mockup

A clickable Streamlit prototype of the LogSage screens, built on synthetic sample data. Use it to rehearse the demo and agree on the screens before the pipeline is built. Every number in it is illustrative.

## Run it

Windows (PowerShell), from the repository root:

```powershell
py -3.12 -m venv .venv
```

```powershell
.\.venv\Scripts\Activate.ps1
```

```powershell
pip install -r error-log-analyzer\ui_mockup\requirements.txt
```

```powershell
streamlit run error-log-analyzer\ui_mockup\app.py
```

macOS or Linux:

```bash
python3 -m venv .venv && source .venv/bin/activate
```

```bash
pip install -r error-log-analyzer/ui_mockup/requirements.txt
```

```bash
streamlit run error-log-analyzer/ui_mockup/app.py
```

See [Running LogSage locally on Windows](../docs/local-windows-setup.md) for the full laptop setup.

## Screens

| Page | What it shows | Use case |
| --- | --- | --- |
| Live triage | Error-rate chart with the deploy marker, clusters ranked by priority, confidence and guide status. Select a row to open its guide | 1, 4 |
| Upload and analyze | Detected format, masked preview with highlighted placeholders, parsed schema, pipeline stages and timings. A real file gets regex masking and format detection | 1 |
| Resolution guide | Root cause, hypotheses with evidence chips, highlighted log lines, numbered steps with sources, the four confidence signals, similar incidents, context and actions. `tpl-0042` is a high-confidence guide; `tpl-0044` is a low-confidence escalation with a developer handoff note | 2, 5 |
| Ask the logs | Chat answers that show the query they ran (LogQL, KB search) and their sources | 3 |
| Knowledge | KB search, gap list and drafts from accepted fixes | 7 |
| Insights | Diagnosis time against the manual baseline, confidence calibration, top recurring templates, issues by application | 8 |
| Admin | MCP connections, roles, masking rules, prompt versions | — |

Screenshots are in [docs/images/mockups](../docs/images/mockups/).

## Files

```text
ui_mockup/
├── app.py            # navigation, sidebar filters, theme
├── components.py     # shared CSS, confidence bands, chart colors
├── mock_data.py      # all sample data: swap these functions for API calls later
├── views/            # one file per page
├── assets/logo.svg
└── .streamlit/config.toml
```

To turn the mockup into the real UI, replace the functions and constants in `mock_data.py` with calls to the FastAPI backend; the pages read only from that module.
