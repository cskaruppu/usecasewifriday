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

To try it without touching a real instance, request a free Personal Developer Instance from the ServiceNow Developer Program and seed it with the demo knowledge. The seeding script shows what it would create and writes only with `--yes`:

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
