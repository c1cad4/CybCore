# Farm orders with synthetic stock

Use `integrations.farm_orders.FarmPilot` in a fresh test directory. Supply a
trusted millisecond clock, an `allowed(farm, actor, operation)` policy and a
`consented(farm, buyer, lot)` callback. The runner must bind the identities to
the session. Roles, consent and time never come from the order. Only explicit
True grants access. This offline exercise handles no live inventory, transfers,
delivery notifications, remote API requests or real customer records.

## Count once

The operator calls `record(stock, farm=..., operator=...)` with an immutable
opening for a previously uncounted batch. The grant is `stock.record`. Use
the same lot ID after a failure. Assigning different lot IDs to the same
physical goods would double count them. A real integration will need source
IDs, revisions and reconciliation before it may ingest physical inventory.

```json
{"simulation":true,"lot":"friday","product":"eggs","collected":150,
 "committed":20,"family":10,"waste":0,"measured_ms":1798416000000,"until_ms":1798423200000}
```

All counts are integers. Eggs are counted individually and sold in packs of
10. Honey is recorded in grams and packed in 500 g jars. The opening excludes
prior commitments, the family reserve and waste from available stock. A
missing or expired observation fails closed. Zero is valid. A snapshot lasts
at most 24 hours. `snapshot` and `experience` require `stock.read`.

## Ask, decide, confirm

`hold(task, farm=..., buyer=..., channel=...)` accepts [Agent Task v1](../contracts/agent-task-v1.schema.json)
with capability `farm.goods.hold` and JSON string input. Use literal
`simulation=true`, the lot, product, pack size, number of packs (`packs`)
and `expires_ms` within 15 minutes and the validity of the lot. The same
farm, buyer and task ID denote the same request via site and Telegram. Preserve
the original task including the serialized input on replay. A different
quantity or deadline needs a new ID. The original decision on insufficient
stock remains unchanged even after cancellation. A smaller quantity requires
a new explicit request. No partial allocation happens automatically.

A write transaction checks the available balance and records a single
decision. The runtime limit is cooperative. A hold consumes stock until its
deadline, cancellation or fulfilment. Only a separate operator can call
`review` with an independent proof ID and the `stock.fulfilled` or
`stock.cancelled` grant. A fulfilled order moves held stock to issued once.
Proof IDs are unique within each farm. Cancellation remains possible after
consent withdrawal. This is a trusted test acknowledgement, with no independent
transport verification or payment inference.

The operator can request a shortlist of at most 32 consented buyers. History
counts only confirmed handovers of that product by that farm in the last
30 days. Cancellation, expiry, self-review and retries add no credit. Counts
are used for ranking only. The test database has no retention worker and
should be discarded after use. No production permissions or HTTP routes change.
