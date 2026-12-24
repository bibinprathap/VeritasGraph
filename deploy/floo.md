# Deploy VeritasGraph Studio on Floo

[Floo](https://getfloo.com) runs production web apps for agents, with managed
Postgres, sign-in, scheduled jobs, file storage, secrets/env, and logs, all
managed through its MCP server and API. This guide runs VeritasGraph Studio on
Floo hosting and points the structured data layer at Floo managed Postgres,
instead of the Docker Compose / on-prem stack in
[`docker-compose.onprem.yml`](docker-compose.onprem.yml). It is the hosted
counterpart to the Docker and Azure paths in the README Deployment table.

## Architecture

```
Browser / API client
        |
        v
VeritasGraph Studio on Floo hosting   (veritasgraph serve, port 8200)
        |-- VG_STRUCTURED_DSN --> Floo managed Postgres (structured layer)
        |-- STUDIO_DATA_DIR  --> Floo file storage (SQLite graph store)
        `-- OLLAMA_HOST / VG_LLM_BASE_URL --> your Ollama or any
                                              OpenAI-compatible endpoint
```

Floo does not run your local model server: Ollama/vLLM stays where it is (or
you use a hosted OpenAI-compatible provider, see Provider support in the
README), and Studio reaches it over the network.

## 1. Connect your agent to Floo

Add the remote Floo MCP server to your agent (Claude Code, Cursor, or any MCP
client), using OAuth or your Floo API key as a Bearer token:

```json
{
  "mcpServers": {
    "floo": {
      "type": "http",
      "url": "https://api.getfloo.com/mcp",
      "headers": { "Authorization": "Bearer ${FLOO_KEY}" }
    }
  }
}
```

See https://getfloo.com/docs/guides/mcp for client-specific setup. Then ask
your agent to create a Floo app for this repository with a managed Postgres
database attached.

## 2. Configure environment variables

Set these as Floo secrets/env on the app (never commit them). They mirror
[`.env.structured.example`](../.env.structured.example) and the README
Configuration table:

| Variable | Value |
|----------|-------|
| `STUDIO_API_TOKENS` | `token:role,...`, each token at least 24 chars (e.g. `openssl rand -hex 24`). Required: Studio refuses to start without it, and auth must stay on for a hosted deployment. |
| `VG_STRUCTURED_DSN` | The Floo managed Postgres connection string, in SQLAlchemy form: `postgresql+psycopg://<user>:<password>@<host>:5432/<db>`. |
| `VG_SECRET_KEY` | Fernet key for the structured layer: `python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'` |
| `STUDIO_DATA_DIR` | A directory on Floo file storage, so the SQLite graph store survives redeploys. |
| `OLLAMA_HOST` | URL of your Ollama server, reachable from the hosted app. |
| `VG_LLM_BASE_URL` / `VG_EMBED_BASE_URL` | OpenAI-compatible chat and embedding endpoints (for example `https://api.openai.com/v1`, or your Ollama/vLLM `/v1` URL). |
| `VG_LLM_MODEL` / `VG_EMBED_MODEL` | Model names served by those endpoints. Embeddings must match your index (see the README warning). |
| `VG_LLM_ALLOW_REMOTE` | `1` if the model endpoint is a public/remote one; the structured layer refuses public endpoints otherwise. |

The structured store needs the `pgvector` extension (the on-prem stack uses
the `pgvector/pgvector:pg17` image for this). Confirm `pgvector` is enabled on
the Floo Postgres database before running migrations.

## 3. Deploy

Use this start command for the Floo app:

```bash
pip install -e ".[studio,structured]" && veritasgraph structured migrate && veritasgraph serve --host 0.0.0.0 --port 8200
```

`veritasgraph structured migrate` creates/upgrades the semantic store in the
managed Postgres database; Studio then serves the UI at `/studio` and the API
docs at `/docs` on port 8200, the same as the Docker Compose path.

## 4. Verify

1. Open the app URL, go to `/studio`, and paste the admin token from
   `STUDIO_API_TOKENS` when Studio asks for it.
2. Check the structured layer:

   ```bash
   veritasgraph structured status
   ```

3. Query the API with the same token:

   ```bash
   curl -s -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
     -d '{"question":"Which drugs inhibit CYP2C9?","mode":"governed"}' \
     https://<your-floo-app-url>/graphrag/query
   ```

Keep auth on, rotate any token that has been shared, and manage env vars,
logs, and redeploys through the Floo MCP server or API. Floo offers a 7-day
free trial.
