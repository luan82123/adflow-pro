# Deploy adflow-broker

The operator uploads this Worker with the Cloudflare REST API. Do not run `wrangler deploy` or `wrangler login` for this release.

- Worker name: `adflow-broker`
- Account workers.dev subdomain: `adflowpro` (account setting; there is no per-script binding for it)
- Public URL: `https://adflow-broker.adflowpro.workers.dev`
- TikTok redirect URI: `https://adflow-broker.adflowpro.workers.dev/oauth/callback`

There is no KV namespace. Do not create one. License keys live in D1 `adflow-licenses` (id `062a2add-adab-4808-a13d-564e0643a60a`, binding `LICENSE_DB`, table from `schema.sql`).

Build the bundle on a machine that has this repo, then upload the two files below. The bundle contains no secrets.

```bash
cd broker
npm ci
npm run bundle
```

`npm run bundle` writes:

- `broker/dist-deploy/worker.mjs`
- `broker/dist-deploy/metadata.json`

## API deploy

`compatibility_date` is `2026-03-10`. `compatibility_flags` is `[]`.

`metadata.json` bindings:

| name | type | meaning |
| --- | --- | --- |
| `TIKTOK_APP_ID` | plain_text | TikTok developer app id. The committed value stays the placeholder `0000000000000000000`. Set the real id with the jq step below before upload. While it is still the placeholder, `/healthz` reports `app_id_configured: false` and `/oauth/start` returns 503. |
| `TIKTOK_AUTH_BASE` | plain_text | TikTok authorize URL. Default `https://business-api.tiktok.com/portal/auth`. |
| `TIKTOK_API_BASE` | plain_text | Marketing API origin. Default `https://business-api.tiktok.com/open_api/v1.3`. |
| `TIKTOK_REDIRECT_URI` | plain_text | Redirect registered on the TikTok app. Default `https://adflow-broker.adflowpro.workers.dev/oauth/callback`. |
| `LICENSE_PUBLIC_KEY` | plain_text | Ed25519 public key that verifies AdFlow licenses. The committed value is `keys/prod_public.pem`. It is a public key. |
| `REVOKED_LICENSES` | plain_text | JSON array of sha256 hex digests of revoked license tokens. Default `[]`. |
| `PORT_MIN` | plain_text | Lowest localhost port the finish redirect may use. Default `1024`. |
| `PORT_MAX` | plain_text | Highest localhost port the finish redirect may use. Default `65535`. |
| `RL_IP_START` | ratelimit | 20 requests / 60s per `CF-Connecting-IP` on `POST /oauth/start`, before the license check. `namespace_id` `1004`. |
| `RL_START` | ratelimit | 10 requests / 60s per `installation_id` on `POST /oauth/start`, after the license check. `namespace_id` `1001`. |
| `RL_CALLBACK` | ratelimit | 20 requests / 60s per `CF-Connecting-IP` on `GET /oauth/callback`. `namespace_id` `1002`. |
| `RL_IP_REVOKE` | ratelimit | 5 requests / 60s per `CF-Connecting-IP` on `POST /token/revoke`, before the license check. `namespace_id` `1005`. |
| `RL_REVOKE` | ratelimit | 5 requests / 60s per `installation_id` on `POST /token/revoke`, after the license check. `namespace_id` `1003`. |

The rate-limit objects are inline in the script-upload metadata (`type: ratelimit`). They are not KV namespaces and they are not created in the dashboard first. `namespace_id` is an integer this repo chooses. The Workers upload schema accepts this binding, and the Rate Limiting docs do not mark it as a paid-only product. This repo has not performed a live upload. If the free-plan upload rejects `ratelimit`, delete the `ratelimit` objects from `metadata.json` and upload again. The Worker then uses an in-isolate counter with the same limits. That counter is not shared across Cloudflare locations.

Do not enable Workers Logs, Logpush, or Observability for this script. The callback URL contains `auth_code` and `state`. Those products would store that URL.

`keep_bindings` is `["secret_text"]` so a later upload does not delete secrets.

Secrets are not in `metadata.json` and not in `wrangler.toml`. Set them with the secrets API after the first upload. Names only:

| name | meaning |
| --- | --- |
| `TIKTOK_APP_SECRET` | Secret of the TikTok developer app. |
| `STATE_HMAC_KEY` | HMAC-SHA256 key for the OAuth state. Standard base64. Generate it locally; do not invent a short password. |
| `BROKER_SIGNING_KEY` | Ed25519 PKCS#8 private key, standard base64. Signs the sealed token. The matching public key goes in the exe, not in this Worker. |
| `LICENSE_SIGNING_KEY` | Production license private key (`private.pem`, PEM PKCS#8, or its base64 DER). Signs the `adflow1` license returned by `POST /license/activate`. Its public half is `keys/prod_public.pem`. Without it `/license/activate` answers 503 `not_configured`. |

Generate the two local keys without printing them:

```bash
cd broker
node scripts/gen-keys.mjs
```

The command prints only a temp file path. Split that file into one secret per file on the operator machine (`tiktok_app_secret.txt`, `state_hmac_key.txt`, `broker_signing_key.txt`). Do not commit those files and do not paste them into chat. Put the public PEM, not the private key, in `keys/broker_public.pem` when you are ready to ship the exe.

Set the real TikTok app id without editing the placeholder by hand. This keeps the committed file unchanged until you run it:

```bash
cd broker
jq --arg id "$TIKTOK_APP_ID" '(.bindings[] | select(.name == "TIKTOK_APP_ID") | .text) = $id' dist-deploy/metadata.json > dist-deploy/metadata.json.tmp
mv dist-deploy/metadata.json.tmp dist-deploy/metadata.json
```

`$TIKTOK_APP_ID` is the public app id. Do not put a secret in that variable.

Register this redirect URI on the TikTok app, exactly:

`https://adflow-broker.adflowpro.workers.dev/oauth/callback`

Upload the script. Replace `$ACCOUNT_ID` and `$CLOUDFLARE_API_TOKEN`. The token needs Workers Scripts write permission. Do not commit the token.

```bash
curl -sS -X PUT \
  "https://api.cloudflare.com/client/v4/accounts/$ACCOUNT_ID/workers/scripts/adflow-broker" \
  -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
  -F "metadata=@dist-deploy/metadata.json;type=application/json" \
  -F "worker.mjs=@dist-deploy/worker.mjs;filename=worker.mjs;type=application/javascript+module"
```

Run that from `broker/` so the `@` paths resolve.

Enable the workers.dev route. A script upload does not do this by itself. Previews stay off.

```bash
curl -sS -X POST \
  "https://api.cloudflare.com/client/v4/accounts/$ACCOUNT_ID/workers/scripts/adflow-broker/subdomain" \
  -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
  -H "Content-Type: application/json" \
  --data '{"enabled":true,"previews_enabled":false}'
```

Check it:

```bash
curl -sS \
  "https://api.cloudflare.com/client/v4/accounts/$ACCOUNT_ID/workers/scripts/adflow-broker/subdomain" \
  -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN"
```

Expect `enabled: true` and `previews_enabled: false`.

Set each secret from a file. `jq --rawfile` reads the file. The value is not an argument, so it does not land in the shell history.

```bash
jq -n --rawfile text tiktok_app_secret.txt '{name:"TIKTOK_APP_SECRET",text:$text,type:"secret_text"}' \
  | curl -sS -X PUT \
    "https://api.cloudflare.com/client/v4/accounts/$ACCOUNT_ID/workers/scripts/adflow-broker/secrets" \
    -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
    -H "Content-Type: application/json" \
    --data @-

jq -n --rawfile text state_hmac_key.txt '{name:"STATE_HMAC_KEY",text:$text,type:"secret_text"}' \
  | curl -sS -X PUT \
    "https://api.cloudflare.com/client/v4/accounts/$ACCOUNT_ID/workers/scripts/adflow-broker/secrets" \
    -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
    -H "Content-Type: application/json" \
    --data @-

jq -n --rawfile text broker_signing_key.txt '{name:"BROKER_SIGNING_KEY",text:$text,type:"secret_text"}' \
  | curl -sS -X PUT \
    "https://api.cloudflare.com/client/v4/accounts/$ACCOUNT_ID/workers/scripts/adflow-broker/secrets" \
    -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
    -H "Content-Type: application/json" \
    --data @-
```

### Smoke test

```bash
curl -fsS "https://adflow-broker.adflowpro.workers.dev/healthz"
```

Before the app id jq step, expect `{"ok":true,"version":"1","app_id_configured":false}`. After it, expect `"app_id_configured":true`.

Negative test. A start with no license must be 403:

```bash
curl -sS -o /tmp/adflow-broker-start.json -w "%{http_code}\n" \
  -X POST "https://adflow-broker.adflowpro.workers.dev/oauth/start" \
  -H "content-type: application/json" \
  -d "{}"
```

Expect `403` and a body `{"ok":false,"error":"license"}`.

## Point the exe at the Worker

The release exe always uses `https://adflow-broker.adflowpro.workers.dev`. `ADFLOW_BROKER_URL` is ignored there unless it is exactly that URL. Dev and test builds still honour `ADFLOW_BROKER_URL`, including `http://127.0.0.1:<port>` in mock and pytest.

Broker mode stays off until `keys/broker_public.pem` exists. That file is the public half of `BROKER_SIGNING_KEY`. Commit it only when the operator provides it, then rebuild the exe. Do not put the private key in the repo or the exe. Until the file exists, Cài đặt stays on bring-your-own App ID. `ADFLOW_BROKER_PUBLIC_KEY` overrides the file only in dev and test, not in the frozen exe.

In the app, an admin opens Cài đặt, chooses Kết nối qua AdFlow, confirms, and the setting `oauth_mode=broker` is stored with an audit row. The default mode remains `byo`.

TikTok Marketing API tokens are long-lived. This Worker has no `/token/refresh`. See `broker/README.md`.

## Rollback

List deployments:

```bash
curl -sS \
  "https://api.cloudflare.com/client/v4/accounts/$ACCOUNT_ID/workers/scripts/adflow-broker/deployments" \
  -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN"
```

Send 100% of traffic to the previous version id. That call does not roll back secrets.

```bash
curl -sS -X POST \
  "https://api.cloudflare.com/client/v4/accounts/$ACCOUNT_ID/workers/scripts/adflow-broker/deployments" \
  -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
  -H "Content-Type: application/json" \
  --data '{"strategy":"percentage","versions":[{"version_id":"<previous-version-id>","percentage":100}],"annotations":{"workers/message":"Rollback"}}'
```

If that version is gone, upload the previous `worker.mjs` again with the same `metadata.json` (`keep_bindings` keeps `secret_text`). Then repeat the smoke test.


## License key activation (`POST /license/activate`)

Body `{"key": "ADFLOW-XXXX-XXXX-XXXX", "installation_id": "<32 hex>"}`. First call binds the key to that machine (atomic `UPDATE … WHERE installation_id IS NULL`) and starts the `days` countdown; later calls from the same machine re-issue the same license; another machine gets 409 `key_used`. Rate limit `RL_ACTIVATE` 10/60s per IP.

Operator SQL (D1 console):

- New keys: `INSERT INTO license_keys (key, tier, days, customer) VALUES ('ADFLOW-…','pro',30,'Tên khách');`
- Move a key to a new machine: `UPDATE license_keys SET installation_id=NULL, activated_at=NULL, exp=NULL WHERE key='ADFLOW-…';`
- Extend: `UPDATE license_keys SET exp = exp + 30*86400 WHERE key='ADFLOW-…';` (customer re-enters the key to get the new expiry)
- Revoke: `UPDATE license_keys SET revoked=1 WHERE key='ADFLOW-…';` (blocks re-activation; an already-issued offline license still runs until its `exp`)
