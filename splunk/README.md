# splunk

Search-time configuration for a Splunk app that receives the events of this repository through the HTTP Event
Collector (HEC).

## Contents

| File | Purpose |
| --- | --- |
| `default/props.conf` | The five sourcetypes, JSON field extraction and CIM field aliases |

## Sourcetypes

| Sourcetype | Sender | Content |
| --- | --- | --- |
| `oci:datasafe:audit` | forwarder (`src/dsiem_forwarder/`) | One Data Safe audit record, camelCase field names of the REST API (`auditEventTime`, `timeCollected`, `targetName`, `dbUser`, ...) |
| `oci:datasafe:forwarder` | forwarder | Heartbeat: position, horizon, lag, counters, partition |
| `oci:datasafe:notice` | forwarder | Audit trail health: `trail_free_limit_stop`, `trail_not_started`, `trail_stopped`; start without state object at the horizon: `fresh_start_at_horizon` |
| `oci:datasafe:alert` | alert function (`functions/alert-forwarder/`) | Data Safe alert (OCI Event `generateauditalert`) |
| `oci:datasafe:event` | alert function | Other Data Safe OCI Events: assessment drift, control-plane changes, free limit warning (`auditcollectionwarning`) |

The HEC envelope sets `time` (audit: `auditEventTime`, alert path: the OCI Event `eventTime`, heartbeat and
notices: send time), so `props.conf` needs no timestamp extraction.

## Environments

Every event carries `dsiem_env`, and the HEC `source` is `oci:datasafe:<environment>`. Separate environments by
this field, for example `source="oci:datasafe:prod"`, never by forwarder name. Events from compartments that are not
mapped arrive with `dsiem_env=unknown`.

## CIM aliases

| Alias | Audit | Alert path |
| --- | --- | --- |
| `user` | `dbUser` | - |
| `src` | `clientIp` | - |
| `dest` | `targetName` | `dsiem_target_name` (from `DSIEM_TARGET_LOOKUP`) |
| `db_type` | `databaseType` | `dsiem_target_type` (from `DSIEM_TARGET_LOOKUP`) |

## Deploy

```bash
mkdir -p "$SPLUNK_HOME/etc/apps/oci-datasafe-siem/default"
cp splunk/default/props.conf "$SPLUNK_HOME/etc/apps/oci-datasafe-siem/default/"
"$SPLUNK_HOME/bin/splunk" restart
```

For Splunk Cloud, package the directory as an app and install it through **Apps > Manage Apps**.

## Example searches

```text
sourcetype="oci:datasafe:forwarder" | timechart max(lag_sec) by dsiem_forwarder
sourcetype="oci:datasafe:notice" | stats latest(_time) as last_seen by notice, targetName
sourcetype="oci:datasafe:audit" source="oci:datasafe:prod" | stats count by dest, user, operation
```
