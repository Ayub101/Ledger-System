# Tenant Ledger
1. From this folder, create an environment with Python 3.11+ using `python3.11 -m venv .venv` (or use another 3.11+ executable), then run `.venv/bin/python -m pip install -r requirements.txt`.
2. Start the local demo with `LEDGER_DEMO=1 .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000`.
3. Open [Swagger UI](http://127.0.0.1:8000/docs) and authorize with `tenant-a-demo-key`, or run `.venv/bin/python scripts/demo.py` in another terminal.
4. Run `.venv/bin/python -m pytest -q`. See [usage](docs/USAGE.md), [architecture](docs/ARCHITECTURE.md), and the [interview walkthrough](docs/INTERVIEW.md).
