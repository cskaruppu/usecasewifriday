# Connecting Splunk, Elastic, Loki, ServiceNow and other platforms

This guide connects the TCS AI-Driven Application Error Log Analyzer to your own log platforms for real-time analysis. To see what each platform returns and what the analyzer keeps, look at the [sample dumps](sample-dumps/).

## How real-time works

The analyzer pulls. It installs nothing on your platforms, and they send nothing to it.

- **Polling.** Every `poll_seconds` (15 in the starter config), each source is asked for events since its previous poll. The window overlaps the previous one by 30 seconds so that late-indexed events are not missed, and duplicates are dropped.
- **Latency.** A new error reaches the triage board within one poll interval plus your platform's indexing delay, usually seconds. Guides are written once related errors have had `guide_delay_seconds` to arrive.
- **Read-only.** Connectors send GET requests, or POST only to search endpoints (Splunk search export, Elasticsearch `_search`). Any other request is refused in code, whatever the credentials allow.
- **Bounded.** Each query is capped by time window (`max_window_hours`, default 24) and row count (`max_rows`, default 5000). Only WARN, ERROR and FATAL events are analyzed by default.
- **Masked before storing.** Emails, card numbers, IBANs, tokens, keys, passwords and IP addresses are replaced before anything is stored or sent to an LLM. Masked events are kept locally for `retention_hours` (48 by default) as evidence.

## Connect in six steps

All commands run from `error-log-analyzer\analyzer` with the virtual environment that `start-demo.ps1` created. Replace `python` with `.\.venv\Scripts\python.exe` if the environment is not activated.

1. **Create a read-only account or token** on each platform. See [Platform by platform](#platform-by-platform).

2. **Copy the starter config** and keep the sources you need:

   ```powershell
   copy config\live.example.yaml config\live.yaml
   ```

   Every option of every connector is documented in [`config/examples/connectors.example.yaml`](../analyzer/config/examples/connectors.example.yaml).

3. **Set the secrets as environment variables** in the PowerShell window. The config refers to them as `${NAME}`; never write a secret into the file.

   ```powershell
   $env:SPLUNK_TOKEN = "<token>"; $env:ES_API_KEY = "<encoded API key>"
   ```

4. **Test every connection:**

   ```powershell
   python -m error_log_analyzer check --config config\live.yaml
   ```

5. **Check the field mapping** on a few real events:

   ```powershell
   python -m error_log_analyzer sample-dump --config config\live.yaml --minutes 15 --rows 20
   ```

   This writes `sample-dump\README.md`, listing per source how many events had a service, level, trace id, version and environment. If `service` or `level` is not 100%, point the connector's field options at your field names (below) and run it again. The events it writes are masked. Add `--raw` to also save the platforms' unmasked responses, only where your data-handling rules allow.

6. **Start real-time analysis:**

   ```powershell
   python -m error_log_analyzer start --config config\live.yaml
   ```

   The UI opens at <http://localhost:8501>. State is kept between starts; add `--reset` to start clean. The **Connections** page shows each source's last poll, events read and any error; admins also get a **Test** button per source and the audit log.

Before anyone else uses it, change the demo passwords: `python -m error_log_analyzer set-password <user>`. To keep the same signing key for sign-in tokens across machines, set `ELA_JWT_SECRET`; otherwise the analyzer generates one under `state\`.

## Integrations page

Admins can connect any platform from the UI instead of editing YAML: Splunk, Elasticsearch / ELK / OpenSearch, Grafana Loki, ServiceNow (events, or knowledge, incidents, CMDB and changes), a generic HTTP / REST API, log files, and the ServiceNow and Microsoft Teams hand-off targets.

1. Sign in as `admin` and open **Integrations**.
2. Choose **Add** and pick a type. The form shows the same options as the config file, with the defaults filled in. Log sources also take an optional **Client** and **Cloud**, used as the default tenant and cloud for that source's events, and Splunk, Elastic and Loki take the Splunk Web, Kibana or Grafana URL for "open in" links.
3. Press **Test**. The analyzer builds a temporary connector and checks reachability and credentials, the same way `check` does. Nothing is saved, and hand-off targets create nothing: ServiceNow reads one `sys_user` row, and for Teams only the URL is checked.
4. Press **Save**. The integration takes effect at once, without a restart: a source is polled from the next cycle, a knowledge provider's articles and incidents are loaded, and a hand-off target's button appears on the guides.

**Where it is saved.** In `state\integrations.yaml` (the `integrations_file` setting). It has the same shape as the main config (`sources`, `knowledge`, `handoff`, `llm`) and is merged into it at every start; an entry there replaces a config entry with the same name. Integrations from the main config file are listed on the page too, but you change or remove them in that file. Deleting an integration that was added on the page stops it at once.

**How secrets are handled.** The file never contains a secret.

- In a password field you can type a reference such as `${SPLUNK_TOKEN}` to a variable that is already set. The reference is stored as it is.
- If you type the secret itself, it is kept in the analyzer's environment for this run only, as `ELA_<NAME>_<FIELD>` (for example `ELA_ELK_PROD_API_KEY` for the `api_key` of an integration named `elk-prod`), and the file stores `${ELA_ELK_PROD_API_KEY}`. The page then shows one PowerShell command per variable, such as `setx ELA_ELK_PROD_API_KEY "<value you entered>"`. Run it with your value so the integration still works after a restart.
- Secrets are never shown again, logged or returned by the API. The page shows the `${VAR}` reference, or `********`. Leaving `********` in a field when you edit an integration keeps the stored secret.
- A password inside a URL (`https://user:password@host`) is refused; use the user name and password fields.

### Hand-off to ServiceNow and Teams

On a resolution guide, users with the `engineer`, `sre` or `admin` role can share the diagnosis:

- **Create ticket** creates one ServiceNow incident with the title, severity (as impact and urgency), category, service, client, probable root cause, confidence, impact, the reasons for the fix, the numbered resolution steps under the heading **FOR HUMAN EXECUTION ONLY — the analyzer has not run and will not run any of these steps**, the cited evidence, the hand-off note and a link back to the guide. While an earlier ticket for the same error is still open, it is returned instead of a duplicate.
- **Post to Teams** posts the same diagnosis as an Adaptive Card to a channel.

Both show a preview of exactly what will be sent first. Nothing is sent automatically, the analyzer never runs, schedules or triggers any step, and every hand-off is in the audit log. Earlier hand-offs are listed on the guide, and ServiceNow tickets can be refreshed to show their state and assignee.

Configure them on the Integrations page (**ServiceNow incident (hand-off)** and **Microsoft Teams (hand-off)**) or in the config:

```yaml
handoff:
  servicenow:
    instance: ${SN_INSTANCE:-}          # dev316857 or https://dev316857.service-now.com
    username: ${SN_USERNAME:-}          # a user with the itil role
    password: ${SN_PASSWORD:-}          # or token: ${SN_TOKEN:-}
    table: incident
    assignment_group: ""                # default group
    assignment_group_map: {}            # owner team (from the CMDB) -> group
    caller_id: ""
  teams:
    webhook_url: ${TEAMS_WEBHOOK_URL:-}
ui_url: http://localhost:8501           # the link in tickets and cards
```

To get a Teams webhook URL: in Teams, open the channel's **...** menu, choose **Workflows**, pick the template **Post to a channel when a webhook request is received**, choose the team and channel, and copy the URL it shows. Anyone with that URL can post to the channel, so the analyzer treats it as a secret. For your ServiceNow developer instance, see [Connecting your ServiceNow developer instance](servicenow-pdi.md).

## AI model (Claude or local Ollama)

A model is optional. Without one the analyzer runs in **evidence mode**: guides are built from the evidence alone, every claim is cited, and nothing leaves the machine. With a model, guides read better and borderline errors are classified more reliably.

Choose the model on the **Integrations** page (AI model settings, admin only) or in the config's `llm:` section. **Test** sends one tiny request with the settings in the form and saves nothing; **Save** switches the running analyzer at once and stores the choice in `state\integrations.yaml` under `llm:`.

**Claude (Anthropic API).** Choose provider **Claude**. The default model is `claude-opus-5-5`; `claude-sonnet-5-5` and `claude-haiku-5-5` cost less. The API key comes from the settings page or from the `ANTHROPIC_API_KEY` environment variable:

```powershell
$env:ANTHROPIC_API_KEY = "<your key>"; setx ANTHROPIC_API_KEY "<your key>"
```

A key typed on the settings page follows the same rule as other secrets: it is kept as `ELA_LLM_API_KEY` for this run, the file stores `${ELA_LLM_API_KEY}`, and the page shows the `setx` command to keep it. Claude needs the Anthropic SDK, which `start-demo.ps1` installs from `requirements.txt`; in another environment run `pip install anthropic`.

```yaml
llm:
  provider: anthropic
  model: claude-opus-5-5
  api_key: ${ANTHROPIC_API_KEY}
```

**Ollama (local, no key).** Install [Ollama](https://ollama.com/download/windows), then pull a model:

```powershell
ollama pull llama3.1:8b
```

Choose provider **Ollama**, with API base `http://localhost:11434` and no key. The settings page lists the models you have pulled. Nothing leaves the machine.

```yaml
llm:
  provider: ollama
  model: ollama/llama3.1:8b
  api_base: http://localhost:11434
```

**Fallback chain.** You can add fallback models on the same page (or under `llm_fallbacks:` in the config). They are tried in order when the main model does not answer: it is down, times out, or rejects the key. A model that fails is skipped for `cooldown_seconds` (default 120) and then tried again. A model that declines a request is not retried on another one. Mark a tier `privilege: minimal` to keep it away from tool use (no live platform queries) and to have its guides marked "verify first". The page shows each tier's state (ready, cooling down, switched off), and **Test** can check one tier at a time. Keys follow the same rule: a key typed for fallback 1 is kept as `ELA_LLM_FALLBACK_1_API_KEY`, and the file stores the reference. The fallback list in `state\integrations.yaml` replaces the config's list as a whole.

```yaml
llm_fallbacks:
  - name: gateway
    provider: openai_compatible
    model: <model name on the gateway>
    api_base: https://<gateway host>
    api_key: ${ELA_GENAILAB_API_KEY}
    ca_bundle: C:\certs\corporate-root.pem   # only behind a TLS-inspecting proxy
    privilege: minimal
  - name: local
    provider: ollama
    model: ollama/llama3.1:8b
    api_base: http://localhost:11434
```

Whichever model you use, emails, card numbers, IBANs, tokens, keys, passwords and IP addresses are masked before any text is sent to it.

## Platform by platform

### Splunk Enterprise or Splunk Cloud

The connector runs a search through the REST search export endpoint on the management port (8089): `POST /services/search/v2/jobs/export`, falling back to `/services/search/jobs/export` on older versions. [Splunk sample](sample-dumps/splunk-demo/).

1. In Splunk Web, create a role that inherits from `user`, has the `search` capability, and can search only the indexes holding application logs.
2. Create a user with that role, then an authentication token for it under **Settings > Tokens**. Token authentication must be enabled on that page.
3. Configure it:

   ```yaml
   - name: splunk
     type: splunk
     url: https://splunk.example.com:8089
     token: ${SPLUNK_TOKEN}
     index: [app_logs]
     service_field: service
   ```

- `service_field` names the field holding the application name. If your events have none, use `source` or `sourcetype`, as the Docker demo does.
- Levels are matched as words in the raw event (`ERROR`, `level=error`, …). If you extract a level field, set `level_field` and only that field is filtered.
- **Splunk Cloud:** the REST API on port 8089 must be reachable from the analyzer's IP address. Ask your Splunk administrator to allow it for search-head API access.
- **Busy indexes:** set `levels: [WARN, ERROR, FATAL]` on the source so each poll fetches only what is analyzed. Without it a poll fetches every level, and if it reaches `max_rows` the oldest events in the window are skipped; the Connections page then shows a warning for the source.
- **Ask the logs** can run native SPL for users with the `sre` or `admin` role. Commands that write or call out (`collect`, `outputlookup`, `delete`, `sendemail`, `map`, …) are refused, as are macros and custom time ranges, and every search ends with `| head N`.

#### Real data from a Splunk with no application logs in it

There is no shared public Splunk with live application data to point the analyzer at: a Splunk trial is your own, empty instance. Every Splunk does log itself, though. [`config/splunk-internal.yaml`](../analyzer/config/splunk-internal.yaml) reads Splunk's own warnings and errors (`index=_internal sourcetype=splunkd`): failed logins, TLS and certificate problems, disk and licence warnings, crashing scripted inputs. That is real, live data, with each Splunk component shown as a service.

```powershell
$env:SPLUNK_URL = "https://127.0.0.1:8089"   # your Splunk's management port
$env:SPLUNK_TOKEN = "<token>"                # or $env:SPLUNK_USERNAME / $env:SPLUNK_PASSWORD
python -m error_log_analyzer check --config config\splunk-internal.yaml
python -m error_log_analyzer start --config config\splunk-internal.yaml
```

To show it working live, sign in to Splunk Web with a wrong password a few times. Within one poll (15 seconds) a `Login failed` cluster appears or grows. Splunk writes these at WARN, from a component not in the CMDB, so the analyzer rates them P4 Low and says why. Tested against the Docker Splunk: the first poll read the last hour's 22 warnings; six wrong-password logins showed up on the next poll, 10 seconds later.

Where to get a Splunk for this:

| Option | Notes |
| --- | --- |
| The Docker Splunk in this kit | Already running if you used `start-demo.ps1 -Mode docker`. Its password is the demo default. |
| Splunk Enterprise free trial on Windows | Install it from splunk.com on the demo laptop. The management port is `https://127.0.0.1:8089`, and the admin account you create can read `_internal`. |
| Splunk Cloud Platform free trial | Searching it needs port 8089 on the trial stack. Trial stacks may not open that port to outside addresses. If `check` times out against `https://<stack>.splunkcloud.com:8089`, use a Splunk Enterprise trial instead. |
| Your company's or a client's Splunk | Needs a read-only role and token (steps above) and the owner's approval. Keep raw dumps off real data. |

### Elasticsearch, Elastic Cloud and OpenSearch (ELK)

The connector sends a bool query to `POST /<index>/_search`. [Elasticsearch sample](sample-dumps/elastic-demo/).

1. Create an API key that can only read the log indices, for example in Kibana **Dev Tools**:

   ```json
   POST /_security/api_key
   {
     "name": "error-log-analyzer",
     "role_descriptors": {
       "log_read": {"indices": [{"names": ["logs-*"], "privileges": ["read", "view_index_metadata"]}]}
     }
   }
   ```

2. Use the `encoded` value from the response as `ES_API_KEY`.
3. Configure it:

   ```yaml
   - name: elastic
     type: elasticsearch          # opensearch for OpenSearch
     url: https://elastic.example.com:9200
     index: logs-*
     api_key: ${ES_API_KEY}
   ```

- The defaults follow the Elastic Common Schema: `@timestamp`, `log.level`, `service.name`, `message`, `trace.id`. For other mappings, set `timestamp_field`, `level_field`, `service_field`, `message_field` and `trace_field`.
- For Elastic Cloud, use the deployment's Elasticsearch endpoint as `url`.
- OpenSearch takes the same options with `type: opensearch`, usually with `username` and `password`.
- For a private certificate authority, set `ca_bundle` to its PEM file. Keep `verify_tls: true` outside a lab.

### Grafana Loki and Grafana Cloud

The connector sends LogQL to `GET /loki/api/v1/query_range`. [Loki sample](sample-dumps/loki-demo/).

```yaml
- name: loki
  type: loki
  url: https://loki.example.com
  username: ${LOKI_USERNAME}
  password: ${LOKI_PASSWORD}
  tenant: ${LOKI_TENANT}       # X-Scope-OrgID, for multi-tenant Loki
  service_label: service_name
  selector: '{env="prod"}'
```

- `service_label` is the stream label holding the application name. `selector` limits which streams are read.
- On Grafana Cloud, the username is the Loki instance id and the password is an access-policy token with `logs:read`.

### ServiceNow

ServiceNow plays two roles, both read-only through the Table API (GET only):

- **Log source:** Event Management events (`em_event`, or `em_alert`). [ServiceNow sample](sample-dumps/servicenow-events/).
- **Knowledge provider:** knowledge articles, resolved incidents, CMDB applications and change requests. These feed the guides' citations, the past-incident matches, application criticality and owners, and the release guard.

1. Create an integration user with read access only: Event Management read (for example `evt_mgmt_user`) for events; `knowledge` for articles; `itil` (read) for incidents and changes; `cmdb_read` for the CMDB.
2. Set the user's time zone, or set `timezone` in the config to match it, because the Table API returns dates in the user's time zone.
3. Configure the sections you need (both are in `config/live.example.yaml`): a `type: servicenow` entry under `sources:` for events, and one under `knowledge:` with `serves: [kb, incidents, cmdb, changes]` for the rest.

ServiceNow is also a hand-off target: **Create ticket** on a guide creates an incident with the diagnosis (see [Hand-off to ServiceNow and Teams](#hand-off-to-servicenow-and-teams)). That is the only write, and only when a person presses the button.

To try it without touching a real instance, request a free Personal Developer Instance from the ServiceNow Developer Program and seed it with the demo knowledge; [Connecting your ServiceNow developer instance](servicenow-pdi.md) walks through it step by step. The seeding script shows what it would create and writes only with `--yes`:

```powershell
python -m error_log_analyzer.demo.seed_servicenow --instance https://dev12345.service-now.com
```

### Datadog, Dynatrace, New Relic, Sumo Logic, Graylog and other HTTP APIs

`type: http` reads any JSON search API. You describe the request (URL, parameters or body with placeholders such as `{start_iso}` and `{max_rows}`), where the results are (`results_path`) and how fields map (`field_map`). [`connectors.example.yaml`](../analyzer/config/examples/connectors.example.yaml) has Datadog and Dynatrace entries. They have not been tested against the live services, so confirm the field names with `sample-dump --raw` on test data first.

### Any MCP server

`type: mcp` calls a log-search tool on an MCP server, over stdio or streamable HTTP. Vendor servers such as the Splunk MCP Server or Grafana's `mcp-grafana` plug in by configuration; the example file has entries for both. Run `check` first: it lists the server's tools so you can confirm the tool and argument names.

### Log files and folders

`type: file` tails files, folders, globs and `.gz` files, for example a network share or the output of a log shipper. The format (JSON, logfmt, syslog or plain text with stack traces) is detected per file. [File samples](sample-dumps/files/).

## Security checklist

- A dedicated read-only account or token per platform, limited to the log indexes, streams or tables needed.
- Secrets only in environment variables. They are masked in the UI, in logs, in error messages and in `sample-dump` output.
- TLS verification left on, with `ca_bundle` for private certificate authorities.
- The analyzer's own roles decide who sees raw evidence lines (`engineer` and above) and who can run live platform queries (`sre`, `admin`). Every query, guide and rating is in the audit log (Connections page, admin role).
- Raw dumps (`sample-dump --raw`) only for synthetic or test data.

## Troubleshooting

| Symptom in `check` or on the Connections page | Likely cause |
| --- | --- |
| `returned 401` | Wrong token or password, or token authentication is disabled (Splunk) |
| `returned 403` | The role lacks search rights on that index or table |
| `TLS certificate not trusted` | Set `ca_bundle` to your certificate authority's PEM file |
| `is unreachable` or `timed out` | Firewall, VPN or proxy: set `HTTPS_PROXY`, or `proxy:` on the source |
| Connected, but no events | The time window or levels exclude them; run `sample-dump --minutes 240` to look further back |
| Warning: the poll returned the row cap | Set `levels: [WARN, ERROR, FATAL]` on the source, raise `max_rows`, or narrow the index or query |
| Events all show service `unknown` | Set `service_field` (Splunk, Elastic) or `service_label` (Loki) to your field |
| ServiceNow events an hour or more out | `timezone` does not match the integration user's profile |
