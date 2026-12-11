# Sample dumps: what each platform returns and what the analyzer keeps

Everything here is **synthetic demo data**: three fictional applications from the demo generator, with generated names, emails and IP addresses. It was produced with the analyzer's own command, which you can run against your own platforms (see [Connecting platforms](../connecting-platforms.md)):

```powershell
python -m error_log_analyzer sample-dump --config config\demo-docker.yaml --minutes 5 --rows 25 --raw
```

| Folder | Platform | How it was captured |
| --- | --- | --- |
| [splunk-demo](splunk-demo/) | Splunk Enterprise 9.4 | Live: the Splunk connector's search export against the Splunk container of the Docker demo |
| [elastic-demo](elastic-demo/) | Elasticsearch 8.17 | Live: the Elasticsearch connector's `_search` against the Docker demo |
| [loki-demo](loki-demo/) | Grafana Loki 3.4 | Live: the Loki connector's `query_range` against the Docker demo |
| [servicenow-events](servicenow-events/) | ServiceNow Event Management | **Illustrative**: no ServiceNow instance was available, so four `em_event` records were written in the Table API response format and served to the real ServiceNow connector. Run the same command against your instance, or a free developer instance, for real output |
| [files](files/) | Log files | The bundled sample logs in three formats: JSON (payments-api), plain text with Python tracebacks (order-service), logfmt (auth-gateway) |
| [out-of-memory](out-of-memory/) | Log files | Out-of-memory failures in all three runtimes (JVM heap, Node.js heap, Python workers) with Kubernetes OOMKilled restarts, from the demo generator's `batch` command (see the folder's README) |
| [one-request-three-platforms.json](one-request-three-platforms.json) | Splunk, Elasticsearch, Loki | One failing request looked up by trace id on all three platforms |

Each platform folder holds:

* `query.txt`: the native query the connector sent (SPL, Elasticsearch query DSL, LogQL, Table API query)
* `raw-http.json`: every HTTP request and the platform's response, unmasked (`raw-lines.log` for files)
* `events.jsonl`: the same events in the analyzer's common schema, **after masking**. This is what the analyzer stores and reasons over

## Field coverage

How many events had each field of the common schema filled in. The analyzer needs `service` and `level`; `trace_id` enables the blast-radius view; `version` and `env` enable the release guard.

| Source | Events | Services | Levels | service | level | trace_id | host | env | version | stack_trace | Masked |
|---|---|---|---|---|---|---|---|---|---|---|---|
| elastic-demo | 25 | payments-api | ERROR 19, WARN 6 | 100% | 100% | 92% | 100% | 100% | 100% | 76% | none |
| splunk-demo | 25 | order-service | ERROR 25 | 100% | 100% | 100% | 100% | 100% | 100% | 100% | none |
| loki-demo | 25 | auth-gateway | ERROR 12, WARN 13 | 100% | 100% | 96% | 0% | 100% | 100% | 0% | EMAIL 21, IP 26 |
| servicenow-events | 4 | auth-gateway, order-service, payments-api, payments-db | ERROR 1, FATAL 1, WARN 2 | 100% | 100% | 25% | 100% | 100% | 50% | 0% | none |
| payments-api-json | 8 | payments-api | ERROR 8 | 100% | 100% | 100% | 100% | 100% | 100% | 100% | none |
| order-service-text | 8 | order-service | ERROR 8 | 100% | 100% | 100% | 0% | 100% | 100% | 100% | none |
| auth-gateway-logfmt | 8 | auth-gateway | ERROR 1, WARN 7 | 100% | 100% | 87% | 0% | 100% | 100% | 0% | EMAIL 6, IP 9 |

Host is empty for Loki and the plain-text and logfmt files because those lines carry no host name; it is optional. Masking replaced the generated emails and IP addresses in the auth-gateway lines.

## One request, three platforms

The demo sends each application's logs to a different platform. One failing request (trace id `5e97c39f136a3e4786d5406af3bb0866`) appears on all three within 3 milliseconds. This is what the blast-radius view follows: the failure starts in payments-api (connection pool exhausted after the 2.3.1 release) and reaches order-service and auth-gateway.

| Time (UTC) | Platform | Service | Level | Message |
|---|---|---|---|---|
| 07:01:09.158 | elasticsearch | payments-api | ERROR | HikariPool-1 - Connection is not available, request timed out after 30000ms |
| 07:01:09.159 | splunk | order-service | ERROR | Payment call failed: 503 Service Unavailable |
| 07:01:09.160 | splunk | order-service | INFO | POST /api/orders -> 502 in 30016ms |
| 07:01:09.161 | loki | auth-gateway | ERROR | upstream order-service returned 502 |

## Raw record and normalized event, per platform

### Splunk

The search export streams one JSON object per result. The analyzer reads `_raw`, `_time`, `host` and the service field (`source` in this demo, because the generator sends each application's name as the HEC source).

```json
{
  "_time": "2026-12-11T07:03:59.403000+00:00",
  "_raw": "2026-12-11 07:03:59,403 ERROR order-service 1.8.0 prod [trace_id=d41c3be42926f47b481c6f5171d97686 span_id=581cebcb8b4b16dc] order.payments_client - Refund lookup failed: 503 Service Unavailable\nTraceback (most recent call last):\n  File \"/app/order/payments_client.py\", line 121, in get_refund\n    resp.raise_for_status()\n  File \"/usr/local/lib/python3.12/site-packages/requests/models.py\", line 1024, in raise_for_status\n    raise HTTPError(http_error_msg, response=self)\nrequests.exceptions.HTTPError: 503 Server Error: Service Unavailable for url: http://payments-api:8080/v2/refunds/RF-222806",
  "host": "order-service-wt7xxvnsx-66sx9",
  "source": "order-service",
  "sourcetype": "ela:text",
  "index": "main"
}
```

Normalized:

```json
{
  "timestamp": "2026-12-11T07:03:59.403000Z",
  "level": "ERROR",
  "service": "order-service",
  "message": "Refund lookup failed: 503 Service Unavailable",
  "trace_id": "d41c3be42926f47b481c6f5171d97686",
  "host": "order-service-wt7xxvnsx-66sx9",
  "env": "prod",
  "version": "1.8.0",
  "stack_trace": "Traceback (most recent call last): …",
  "attributes": {
    "exception_type": "requests.exceptions.HTTPError",
    "splunk.index": "main",
    "splunk.source": "order-service",
    "splunk.sourcetype": "ela:text"
  }
}
```

### Elasticsearch

A `_search` hit with an ECS document. Fields are read from `@timestamp`, `log.level`, `service.name`, `message` and `trace.id`; the defaults can be changed per index.

```json
{
  "@timestamp": "2026-12-11T07:01:09.158Z",
  "log": {
    "level": "ERROR",
    "logger": "com.zaxxer.hikari.pool.HikariPool"
  },
  "service": {
    "name": "payments-api",
    "version": "2.3.1",
    "environment": "prod"
  },
  "host": {
    "name": "payments-api-fp874mrk6-h7l9j"
  },
  "message": "HikariPool-1 - Connection is not available, request timed out after 30000ms",
  "trace": {
    "id": "5e97c39f136a3e4786d5406af3bb0866"
  },
  "span": {
    "id": "e8e2bc2b515d3770"
  },
  "error": {
    "stack_trace": "java.sql.SQLTransientConnectionException: HikariPool-1 - Connection is not available, request timed out after 30000ms.\n\tat com.zaxxer.hikari.pool.HikariPool.createTimeoutException(HikariPool.java:696)\n\tat com.zaxxer.hikari.pool.HikariPool.getConnection(HikariPool.java:181)\n\tat com.zaxxer.hikari.pool.HikariPool.getConnection(HikariPool.java:146)\n\tat com.zaxxer.hikari.HikariDataSource.getConnection(HikariDataSource.java:100)\n\tat org.springframework.jdbc.datasource.DataSourceUtils.fetchConnection(DataSourceUtils.java:160)\n\tat org.springframework.orm.jpa.vendor.HibernateJpaDialect.beginTransaction(HibernateJpaDialect.java:164)\n\tat org.springframework.orm.jpa.JpaTransactionManager.doBegin(JpaTransactionManager.java:420)\n\tat com.example.payments.service.PaymentService.authorize(PaymentService.java:142)\n\tat com.example.payments.web.PaymentController.create(PaymentController.java:57)\n\tat java.base/java.lang.Thread.run(Thread.java:1583)"
  },
  "process": {
    "thread": {
      "name": "http-nio-8080-exec-9"
    }
  }
}
```

Normalized:

```json
{
  "timestamp": "2026-12-11T07:01:09.158000Z",
  "level": "ERROR",
  "service": "payments-api",
  "message": "HikariPool-1 - Connection is not available, request timed out after 30000ms",
  "trace_id": "5e97c39f136a3e4786d5406af3bb0866",
  "host": "payments-api-fp874mrk6-h7l9j",
  "env": "prod",
  "version": "2.3.1",
  "stack_trace": "java.sql.SQLTransientConnectionException: HikariPool-1 - Connection is not available, request timed out after 30000ms. …",
  "attributes": {
    "event.dataset": "payments-api.log",
    "process.thread.name": "http-nio-8080-exec-9",
    "exception_type": "java.sql.SQLTransientConnectionException",
    "es.index": "logs-demo",
    "es.id": "1BPnY6IBJorxE_T-4cQG"
  }
}
```

### Grafana Loki

`query_range` returns streams: labels, then `[nanosecond timestamp, line]` pairs. The service comes from the `service_name` label, and the line itself (logfmt here) is parsed for level, trace id and attributes.

```json
{
  "stream": {
    "detected_level": "error",
    "env": "prod",
    "service_name": "auth-gateway"
  },
  "values": [
    [
      "1796972469161359000",
      "ts=2026-12-11T07:01:09.161Z level=error service=auth-gateway version=3.2.0 env=prod trace_id=5e97c39f136a3e4786d5406af3bb0866 span_id=15b5cec79e6bf355 msg=\"upstream order-service returned 502\" method=POST route=/api/orders status=502 latency_ms=30019 user=remy.nielsen46@example.com ip=203.0.113.28"
    ]
  ]
}
```

Normalized and masked (the email and IP address are replaced):

```json
{
  "timestamp": "2026-12-11T07:01:09.161359Z",
  "level": "ERROR",
  "service": "auth-gateway",
  "message": "upstream order-service returned 502",
  "trace_id": "5e97c39f136a3e4786d5406af3bb0866",
  "env": "prod",
  "version": "3.2.0",
  "attributes": {
    "method": "POST",
    "route": "/api/orders",
    "status": "502",
    "latency_ms": "30019",
    "user": "<EMAIL>"
  }
}
```

### ServiceNow Event Management (illustrative record)

A Table API row with display values. Severity maps to level (Critical → FATAL, Major → ERROR, Minor and Warning → WARN), `additional_info` JSON supplies service, trace id, environment and version, and the bound configuration item names the service when `additional_info` does not.

```json
{
  "time_of_event": "2026-12-11 07:01:30",
  "source": "Dynatrace",
  "node": "payments-api-fp874mrk6-h7l9j",
  "resource": "HikariPool-1",
  "type": "Connection pool exhausted",
  "severity": "Critical",
  "description": "HikariPool-1 - Connection is not available, request timed out after 30000ms (active 10/10, 41 waiting)",
  "additional_info": "{\"service\": \"payments-api\", \"env\": \"prod\", \"version\": \"2.3.1\", \"trace_id\": \"5e97c39f136a3e4786d5406af3bb0866\", \"pool.max\": 10, \"pool.waiting\": 41}",
  "cmdb_ci": "payments-api"
}
```

Normalized:

```json
{
  "timestamp": "2026-12-11T07:01:30Z",
  "level": "FATAL",
  "service": "payments-api",
  "message": "HikariPool-1 - Connection is not available, request timed out after 30000ms (active 10/10, 41 waiting)",
  "trace_id": "5e97c39f136a3e4786d5406af3bb0866",
  "host": "payments-api-fp874mrk6-h7l9j",
  "env": "prod",
  "version": "2.3.1",
  "attributes": {
    "em.source": "Dynatrace",
    "em.type": "Connection pool exhausted",
    "em.resource": "HikariPool-1",
    "em.message_key": "payments-api|HikariPool-1|pool-exhausted",
    "em.event_class": "Dynatrace"
  }
}
```
