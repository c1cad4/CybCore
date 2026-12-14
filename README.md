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

---

[API](app.py) · [Model adapter](local_model.py) · [Component pins](components.lock.json) · [License](LICENSE)
