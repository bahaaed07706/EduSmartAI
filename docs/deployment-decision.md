# Deployment decision record

Status: **decided, not yet executed.** Execution needs a platform account
(see "What is blocked" at the end).

Date: 2026-07-24
Branch: `release/v1-hardening` @ `abf747c`

---

## What this application actually requires

Measured from the repository, not assumed.

| Requirement | Measurement | Consequence |
|---|---|---|
| ML model artifacts | `Saved_Models/` = **16 MB**, of which `oulad_model_fixed.joblib` is **14.3 MB** | Must be loaded into memory at prediction time |
| Python dependency weight | pandas, numpy, scikit-learn 1.7.2, PyMuPDF, python-pptx | Installed footprint is several hundred MB |
| Database | SQLite, `backend/edusmart.db` = 300 KB | **Written at runtime** — every grade, attempt, submission |
| Uploaded files | `backend/uploads/` | **Written at runtime** by two endpoints |
| Retrieval index | TF-IDF built in-process on first chatbot query | Rebuilt from the database on boot; invalidated on material change |
| Frontend build | `build/` = 4.2 MB static | Trivially hostable anywhere |

Three of these — the database, the uploads directory, and the process-cached
index — assume **a writable filesystem that survives between requests**. That
single fact decides the architecture.

## Option A — Vercel

**Verdict: rejected for the backend. Viable for the frontend.**

Vercel Python Functions are serverless: each invocation gets an ephemeral
filesystem, and instances are recycled freely. Against the requirements above:

- **SQLite would silently lose data.** Writes land on an ephemeral disk; a
  student submits a quiz, the instance recycles, the attempt is gone. There is
  no safe way to keep SQLite here.
- **Uploads have nowhere to live.** `POST /files/upload` writes to disk. On
  Vercel that write succeeds and then disappears.
- **The 14.3 MB model plus pandas/numpy/scikit-learn pushes hard against the
  serverless function size limit,** and every cold start pays the joblib
  deserialisation cost. Prediction latency would be dominated by cold starts.
- The RAG index would rebuild on essentially every cold start.

Making Vercel work would mean migrating to managed Postgres *and* object
storage *and* accepting cold-start cost on the ML path. That is a real
architectural rewrite, not a deployment step.

Vercel remains a good host for the **static React frontend**.

## Option B — Render

**Verdict: chosen.**

- FastAPI runs as a normal long-lived Web Service — no cold start on the ML
  path, the model is deserialised once at boot and stays resident.
- A **persistent disk** can be mounted, which satisfies uploads directly.
- **Render Postgres** is available as a managed database.
- Native health checks and deploy-from-GitHub.
- The static frontend deploys as a Static Site in the same account.

This is the only option where the application's existing assumptions hold with
the *smallest* set of changes.

## Option C — Railway

**Verdict: viable, second choice.**

Functionally close to Render: long-lived service, managed Postgres, volumes,
GitHub deploys. It would also work. Render is chosen over it only because its
free/hobby static-site + web-service split maps more directly onto this repo's
two-app layout, and its persistent-disk model is the simpler of the two to
reason about for the uploads directory.

No strong technical argument separates them. If Render becomes unavailable,
Railway is a drop-in substitute for this decision.

---

## Chosen architecture

The two halves have genuinely different needs, so they are hosted differently.

```
React static bundle  ──HTTPS──>  FastAPI web service  ──>  Postgres (managed)
     (Vercel)                     (Render Web Service) ──>  S3 Object Storage
                                                               (uploads)
```

**Frontend on Vercel.** The build output is a 4.2 MB static bundle with no
server-side rendering and no server-side needs at all. That is exactly what a
CDN is for. Vercel also gives per-branch preview deployments for free, which is
useful for reviewing UI changes before merge. Config:
`edusmartai-frontend/vercel.json`.

**Backend on Render.** Long-lived service, S3 object storage (`STORAGE_BACKEND=s3`), managed Postgres.
Rationale in one sentence: **the API writes to database/storage and holds a 14 MB model in
memory, so it needs a persistent server, not a serverless function.** Config:
`render.yaml`.

Splitting them means the frontend redeploys in seconds without restarting the
API and reloading the model, and each side scales on its own terms. The cost is
one extra moving part: CORS must name the Vercel origin explicitly, and the app
refuses to boot in production if it is missing or a wildcard.

## Deployment Profiles: Demo vs. Durable Production

The system supports two explicit operational configurations:

### 1. Ephemeral Demo Profile (Free / Showcase)
Designed for live demos, evaluator testing, and ephemeral cloud instances (e.g., Render Free Tier):
- **Database**: Ephemeral SQLite (`sqlite:///./edusmart.db`).
- **File Storage**: Local filesystem (`STORAGE_BACKEND=local`, `UPLOAD_DIR=./uploads`).
- **Demo Reset**: Enabled (`DEMO_RESET_ON_BOOT=true`, `APP_MODE=demo`), allowing the instance to wipe and reseed synthetic demo data on container restart.
- **Safety**: Demo resets are only allowed when `APP_MODE=demo`.

### 2. Durable Production Profile (Enterprise / Live Operations)
Designed for real educational institutions with persistent academic records, student submissions, and audit logging:
- **Database**: Managed PostgreSQL instance (`DATABASE_URL=postgresql+psycopg://user:pass@host:5432/dbname`).
- **File Storage**: Durable Object Storage (`STORAGE_BACKEND=s3` with `S3_BUCKET_NAME`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `S3_REGION`, and optional `S3_ENDPOINT_URL`). Local filesystem storage is prohibited when `APP_MODE=production`.
- **Demo Reset**: Strictly prohibited (`DEMO_RESET_ON_BOOT=false`, `APP_MODE=production`). The application will fail-fast at boot if a destructive reset is attempted in production.
- **CORS & Headers**: Strict origin matching (`CORS_ORIGINS=https://app.edusmartai.com`), HSTS headers, and disabled `/docs` endpoints.
- **Security**: Mandatory strong `JWT_SECRET` (>= 16 chars) and durable token revocation persistence in the `revoked_tokens` database table.

---

## Required Environment Variables (By Profile)

| Variable Name | Required In Demo | Required In Production | Purpose / Description |
|---|---|---|---|
| `DATABASE_URL` | Optional (default SQLite) | **Required** (PostgreSQL) | Connection string for database engine. |
| `APP_MODE` | Optional (`demo`) | **Required** (`production`) | Enforces production safeguards against destructive reset. |
| `ENVIRONMENT` | `production` or `development` | `production` | Controls security headers, HSTS, and API docs visibility. |
| `DEMO_RESET_ON_BOOT` | Optional (`true`) | **Must be `false`** | Triggers synthetic data wipe/reseed on container boot. |
| `JWT_SECRET` | **Required** | **Required** | High-entropy signing secret (>= 16 characters). |
| `CORS_ORIGINS` | **Required** | **Required** | Comma-separated list of exact allowed frontend domains. |
| `STORAGE_BACKEND` | Optional (`local`) | **Required** (`s3`) | Storage driver (`local` for dev/demo, `s3` required for durable production). |
| `S3_BUCKET_NAME` | N/A | **Required** (when `STORAGE_BACKEND=s3`) | Destination bucket for durable uploads. |
| `S3_ENDPOINT_URL` | N/A | Optional (for Cloudflare R2 / Supabase) | S3-compatible API endpoint URL. |
| `S3_ACCESS_KEY_ID` | N/A | **Required** (when `STORAGE_BACKEND=s3`) | Access key for object storage provider. |
| `S3_SECRET_ACCESS_KEY` | N/A | **Required** (when `STORAGE_BACKEND=s3`) | Secret key for object storage provider. |
| `S3_REGION` | N/A | **Required** (`auto` or region) | Object storage region name. |
| `GROQ_API_KEY` | Optional | Optional | LLM API key for Groq-backed RAG chatbot synthesis. |

---

## What is blocked for Public Release

Live deployment execution requires signing in to the platform provider (Render/Vercel), authorizing the repository, provisioning managed PostgreSQL, and injecting the environment variables above via the provider's secure console. No real credentials or tokens are committed to this repository.
