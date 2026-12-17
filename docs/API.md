## Work with the local API

The installer needs no token. The studio exposes its schema at [/openapi.json](http://127.0.0.1:5210/openapi.json) and interactive documentation at [/docs](http://127.0.0.1:5210/docs). Change the port if necessary.

For a separate agent integration, the owner can issue and revoke a token in studio settings when allowed by the active mode. Treat that token as access to the entire workspace. Use an authorization header over a trusted local connection. Do not put tokens in URLs, Git, prompts or logs.

1. Read `GET /api/v1/actions` for the live arguments and `GET /api/v1/projects` to identify the project. Do not assume every installation exposes every action.
2. Read the current project before proposing a change. Use the current revision and a fresh UUID in the `Idempotency-Key` header for writes. Reuse the key only for the same request. Re-read after a conflict.
3. Before any paid job, obtain an explicit spending limit, preview the request and review the estimate and media with the owner. Missing estimates do not imply zero cost. Installing JetDraft never authorizes generation.

The default editing mode intentionally restricts automation. For contract details, see `server/production_api.py` and `test/test_authoring_api.py`.
