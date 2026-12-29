# Telemetry

_Written by hand: the sidecar is Go, so the otel-contract plugin does not observe it. Edit `telemetry.yaml` (`packages/rpst_sidecar/`); `go test` keeps the span and logger names in step with the code. With `OTLP_LOGS_ENABLED=true` the logs below are also exported over OTLP (body = the message alone, severity INFO, WARN or ERROR, scope = the logger name)._

## Metrics

| name | type | unit | description | labels |
|---|---|---|---|---|

## Spans

| name | kind | description | attributes |
|---|---|---|---|
| `rpst_sidecar.exchange` | client | The token-exchange request to the identity domain; `http.status_code` is the answer's status and is absent when there was no answer (an unreadable input file, a refused connection). Error status on any failure, carrying the same redacted message as the log | `http.status_code` (≤ 20 values, bounded by HTTP status codes the identity domain's token endpoint answers with) |
| `rpst_sidecar.refresh` | internal | One refresh, the exchange and the write of `rpst` and `private.pem` (every refresh of the loop, or the single run of `--once`). `outcome` says how it ended; `lifetime_minutes` is set only on success; `exhausted` is set only on a failure that is the 3rd in a row (the last try of a `--once` run, the third failure of a loop) and is never `false`. Off unless `OTLP_TRACES_ENABLED` is true. Error status on any failure | `exhausted` ∈ {true}<br>`lifetime_minutes` (unbounded: the token's lifetime in minutes, normally the requested 180; span attribute only, never a metric label)<br>`namespace` (≤ 20 values, bounded by namespaces that run a pod with an rpst sidecar)<br>`outcome` ∈ {exchange_failed, ok, write_failed}<br>`pod` (unbounded: one value per pod, replaced on every roll; span attribute only, never a metric label)<br>`service_account` (≤ 50 values, bounded by ServiceAccounts that federate their token to OCI through an rpst sidecar) |

## Logs

| logger | levels | structured fields |
|---|---|---|
| `rpst_sidecar.main` | ERROR, INFO, WARNING | - |
