# AdFlow token broker

Cloudflare Worker that holds the shared TikTok app secret. The desktop app calls it when `oauth_mode=broker`. The default mode is `byo`, which keeps the current bring-your-own app id and secret.

Public URL: `https://adflow-broker.adflowpro.workers.dev`

TikTok redirect URI: `https://adflow-broker.adflowpro.workers.dev/oauth/callback`

## No refresh

TikTok Marketing API access tokens are long-term. They do not expire and the response has no `refresh_token`. This Worker does not implement `/token/refresh`.

- [Obtain a long-term access token](https://business-api.tiktok.com/portal/docs/obtain-a-long-term-access-token/v1.3)
- [Authentication](https://business-api.tiktok.com/portal/docs/marketing-api-authentication/v1.3)

Revoke uses `POST /oauth2/revoke_token/` with JSON `{app_id, secret, access_token}` and the `Access-Token` header required by the current docs.

## Local

```bash
cd broker
npm ci
npm test
```

`npm test` rebuilds `dist-deploy/worker.mjs` and runs vitest, including a test that calls that bundle. Secrets for local tests are generated in the vitest config. `wrangler.toml` and `.dev.vars.example` contain no real secrets. Copy `.dev.vars.example` to `.dev.vars` only on a machine that will run `wrangler dev`. `.dev.vars` is gitignored.

Deploy steps for the operator are in [DEPLOY.md](DEPLOY.md). Do not deploy from this repo's agent or CI.
