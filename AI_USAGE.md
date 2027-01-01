# AI usage

I used OpenAI Codex to build and test the ledger project. Here’s how I worked through it.

1. **Set the scope.** I gave Codex the HTML brief and starter project and asked it to build a fresh implementation, run it locally, and document how to use it and explain it .
2. **Build on the starter.** Codex kept FastAPI, Pydantic, SQLite, pytest, and the tenant API-key workflow. It stored money as integer minor units and implemented reversals as new entries linked to the original transaction.
3. **Add validation, reporting, and access controls.** Codex added batched row validation, reports, and a support role that can only view balances. It also implemented request retries so that the same idempotency key and payload replay the original result. Reusing the key with a changed payload returns a conflict.
4. **Verify the behavior locally.** Codex ran the automated tests and walked through the API over HTTP. The tests cover tenant isolation, retries, historical reporting, concurrent writes, and recovery from a failed audit insert.
