# Hosting the Edgewise API

The API is packaged in the included Dockerfile and listens on the port supplied by the hosting platform (8000 locally by default).

## Required production settings
- `DATABASE_URL`: use a managed PostgreSQL connection string. Do not rely on the container's local SQLite file for production data because container filesystems may be temporary.
- `FRONTEND_ORIGINS`: comma-separated exact browser origins allowed to call the API. The default includes the published GitHub Pages origin and localhost for development.

## Before connecting the mobile app
1. Deploy this folder as a Docker web service.
2. Attach a persistent managed PostgreSQL database and set `DATABASE_URL`.
3. Set `FRONTEND_ORIGINS` to the exact published app origin.
4. Confirm `/health` returns `{"status":"ok","service":"edgewise-api"}`.
5. Only then configure the frontend API address and migrate existing local picks.

The API currently has no user accounts or per-user access control. Do not expose private or sensitive data through it until authentication and authorization are implemented. The first release is a single-user development foundation, not a public multi-user service.
