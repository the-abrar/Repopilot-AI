# RepoPilot AI — Phase 1

RepoPilot AI is a GitHub codebase-intelligence + automated PR reviewer.
Phase 1 delivers the FastAPI backend skeleton: async SQLAlchemy 2.0 models,
pgvector schema, configuration via pydantic-settings, health checks, and
route stubs for repos, chat, and GitHub webhooks.

## How to run Phase 1

### With Docker Compose (recommended)

```bash
cp backend/.env.example backend/.env
docker compose up -d db
# wait for db to be healthy, then:
docker compose up -d backend
curl http://localhost:8000/health
```

### Without Docker (local)

```bash
cd backend
python -m venv .venv
# activate .venv (Windows: .venv\Scripts\Activate.ps1)
pip install -r requirements.txt
cp .env.example .env
# edit .env to point DATABASE_URL at a running Postgres + pgvector instance
uvicorn app.main:app --reload
curl http://localhost:8000/health
```

### Verify

```bash
curl http://localhost:8000/health          # database: true
curl http://localhost:8000/api/repos       # []
open http://localhost:8000/docs            # 3 routers listed
pytest                                     # tests/test_github_url.py
```

## Roadmap

- Phase 2: GitHub fetching + code chunking
- Phase 3: Embeddings + RAG search + chat
- Phase 4: Architecture diagrams + SSE ingestion status
- Phase 5: GitHub webhook + PR review posting
- Phase 6: Frontend (Next.js)
