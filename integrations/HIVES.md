# Shared hive inventory exercise

This is a local simulation with no external services. Create a `HivePilot` in a
fresh temporary directory. Inject a trusted millisecond clock and a local
`allowed(farm, actor, capability)` policy. Call `execute(task, farm=..., actor=...)`
with the farm and actor from the calling context. Never infer either permission
or identity from the submitted task. The example has no authentication service.

## Agent Task v1 profile

Use the [v1 schema](../contracts/agent-task-v1.schema.json) from
[CybCore PR 1](https://github.com/c1cad4/CybCore/pull/1). This profile narrows
the schema. Task, issuer and assignee IDs admit 1–64 ASCII letters, digits,
underscores and hyphens. Issuer must match the authenticated actor and assignee
must match the selected farm. Supply positive integer limits of at most 5000 ms
and 65536 bytes. Runtime is a cooperative guard on waiting and work before
commit, with SQLite lock contention subject to the timeout. This does not
provide hard process isolation.

A synthetic request at 2026-12-28 00:00 UTC looks like this.

```json
{
  "version": 1,
  "task_id": "hive-a",
  "issuer": "demo-north",
  "assignee": "demo-farm",
  "capability": "farm.hives.hold",
  "input": "{\"simulation\":true,\"offer\":\"hive2\",\"start\":\"2027-01-01\",\"quantity\":3,\"expires_ms\":1798416600000}",
  "budget": {"max_runtime_ms": 3000, "max_output_bytes": 1024}
}
```

The input is a JSON string of at most 1024 UTF-8 bytes. Additional fields,
duplicate input keys and any value other than true for simulation are rejected.

- `farm.hives.hold` requires an offer of `hive2` or `hive3`, a start date
  (YYYY-MM-DD, farm day UTC+10), a whole quantity of 1–4 and a hold deadline
  strictly in the future within 15 minutes of the simulation clock. Both
  rental terms use the same four synthetic units. The start day is included
  and the second or third anniversary is excluded. February 29 maps to
  February 28 if necessary. The hold deadline is independent of rental dates.
- `farm.hives.cancel` takes only `simulation` and `hold_id`, the task ID of
  the original hold in the same farm and actor scope. Use a new task ID
  for the cancellation. A missing, expired or foreign hold is unavailable.

## Outcomes

A single SQLite write transaction serializes allocation and receipt creation.
A hold is all or nothing. An insufficient response reports availability at
the time of decision. A customer who agrees to a smaller quantity submits a
new request. A hold grants no ownership and creates no payment obligation.

Repeat an identical task after an unknown result. The same farm, actor and
task ID replay the original decision with any subsequent cancellation or
expiry reflected in state. Changed input, including the serialized input
string or budget, raises `TaskConflict`. Policy is checked again on replay.
Authorization, validation or output budget failures do not persist a receipt.
Use a disposable directory for this exercise. No retention policy or
production inventory source is configured.
