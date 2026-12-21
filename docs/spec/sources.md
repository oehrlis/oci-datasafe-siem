# Sources

Status: 2026-12-18. Only public documentation and the project's own findings paper. Each URL was checked for HTTP
200 on 2026-12-18; API reference entries live under the single-page API explorer, so the operation is named next to
the base URL. The implementing session should rely on these sources and on the installed SDK's own docstrings.

## Oracle Cloud Infrastructure

| Topic | Source | Used for |
| --- | --- | --- |
| OCI API reference (explorer) | <https://docs.oracle.com/en-us/iaas/api/> - Data Safe API 20181201: `ListAuditEvents`, `AuditEventSummary`, `ListTargetDatabases`, `ListAuditTrails`, `AuditTrailSummary`; Object Storage API 20160918: `GetObject`, `PutObject` (`if-match`, `if-none-match`); Monitoring API 20180401: `PostMetricData`; Logging Ingestion API 20200831: `PutLogs`; Secrets API 20190301: `GetSecretBundle` | Operations, parameters, filter fields, record fields, pagination (`opc-next-page`), conditional writes |
| OCI Python SDK - Data Safe client | <https://docs.oracle.com/en-us/iaas/tools/python/latest/api/data_safe/client/oci.data_safe.DataSafeClient.html> | Method signatures and keyword arguments (`scim_query`, `compartment_id_in_subtree`, `access_level`, `sort_by`, `sort_order`, `limit`, `page`) |
| OCI Python SDK - retry behaviour | <https://docs.oracle.com/en-us/iaas/tools/python/latest/sdk_behaviors/retries.html> | Bounding SDK retries (FR-2) |
| Data Safe activity auditing overview | <https://docs.oracle.com/en-us/iaas/data-safe/doc/activity-auditing-overview.html> | Audit collection concept, free monthly audit record allowance |
| Data Safe audit trails | <https://docs.oracle.com/en-us/iaas/data-safe/doc/audit-trails.html> | Trail states, start/stop, collection behaviour |
| Data Safe service limits | <https://docs.oracle.com/en-us/iaas/data-safe/doc/service-limits.html> | Limits that bound the design |
| IAM policy reference | <https://docs.oracle.com/en-us/iaas/Content/Identity/Reference/policyreference.htm> | Resource types and verbs (`data-safe-audit-events`, `target-databases`, `data-safe-audit-trails`, `objects`, `secret-bundles`, `log-content`, `metrics`, `repos`) |
| Dynamic groups | <https://docs.oracle.com/en-us/iaas/Content/Identity/Tasks/managingdynamicgroups.htm> | Matching rule for container instances |
| Calling services from an instance | <https://docs.oracle.com/en-us/iaas/Content/Identity/Tasks/callingservicesfrominstances.htm> | Principal-based authentication |
| Container Instances | <https://docs.oracle.com/en-us/iaas/Content/container-instances/home.htm> | Shapes, restart policy, resource principal, graceful shutdown |
| Custom metrics | <https://docs.oracle.com/en-us/iaas/Content/Monitoring/Tasks/publishingcustommetrics.htm> | Namespace and dimension rules |
| Monitoring query language | <https://docs.oracle.com/en-us/iaas/Content/Monitoring/Reference/mql.htm> | Alarm queries, `absent()` |
| Custom logs | <https://docs.oracle.com/en-us/iaas/Content/Logging/Concepts/custom_logs.htm> | Shipping the forwarder's own log |
| Object Storage versioning | <https://docs.oracle.com/en-us/iaas/Content/Object/Tasks/usingversioning.htm> | State bucket versioning |
| Terraform provider `oracle/oci` | <https://registry.terraform.io/providers/oracle/oci/latest/docs> | Resource types and arguments |

## Splunk HTTP Event Collector

| Topic | Source | Used for |
| --- | --- | --- |
| Using HEC | <https://docs.splunk.com/Documentation/Splunk/latest/Data/UsetheHTTPEventCollector> | Tokens, `Authorization: Splunk <token>`, endpoints |
| Event format | <https://docs.splunk.com/Documentation/Splunk/latest/Data/FormateventsforHTTPEventCollector> | Envelope fields `time`, `host`, `source`, `sourcetype`, `index`, `event`, `fields`; batching of concatenated events |
| Troubleshooting and status codes | <https://docs.splunk.com/Documentation/Splunk/latest/Data/TroubleshootHTTPEventCollector> | HTTP status and HEC `code` values used by the forwarder and the test sink |
| REST reference `services/collector` | <https://docs.splunk.com/Documentation/Splunk/latest/RESTREF/RESTinput> | Event and health endpoints, `max_content_length` |

## Own material

| Document | Used for |
| --- | --- |
| "Oracle Data Safe API - findings from continuous SIEM delivery" (project discussion paper, author Stefan Oehrli) | Findings F1-F10, carried over as behaviour only in [requirements-from-findings.md](requirements-from-findings.md) |
| OraDBA conventions: OCI naming rule, Bash header, Makefile standard | Naming and structure |
