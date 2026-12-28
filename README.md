[**◈ C1CAD4**](https://github.com/c1cad4)　/　`AGENTS`　/　`LOCAL API`

# CybCore

**Save a fact with its source, then ask a team of agents to retrieve it.**

CybCore connects registration, permissions, shared SQLite memory and task execution. Search works without a model. The optional local model handles `/ask`.

### Run on macOS or Linux

Python 3.12+ and Git required. Bootstrap checks out pinned components beside this repository.

```sh
python3 scripts/bootstrap_components.py
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock.txt
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python run.py
```

Open [the local UI](http://127.0.0.1:8010) or [API docs](http://127.0.0.1:8010/docs). Keep the service on loopback.

**Retry rule** · Reuse the same `task_id` and payload to retrieve the stored result. Changing the payload returns HTTP 409.

### Check farm stock and order replay

Run `python3 -m unittest tests.test_farm_orders -v` from this checkout.
The [inventory exercise](integrations/FARM_ORDERS.md) uses simulated batches of eggs
and honey, cross-channel retries and operator-confirmed collection. A temporary
SQLite file keeps decisions and completed deliveries across process restarts.

### Check the offline hive pilot

Two independent clients request three and two units from the same four synthetic
hives. Run the [reservation tests](tests/test_hive_pilot.py) with Python 3.12+
and its standard library, without starting the API.

```sh
python3 -m unittest discover -s tests -p test_hive_pilot.py -v
```

The [pilot](integrations/hives.py) consumes the [Agent Task v1 envelope](contracts/agent-task-v1.schema.json)
in a temporary directory. It is separate from the memory API and does not
register a new HTTP route, contact Telegram, accept payments or reserve real stock.
See [task fields and retries](integrations/HIVES.md).

---

[API](app.py) · [Model adapter](local_model.py) · [Component pins](components.lock.json) · [License](LICENSE)
