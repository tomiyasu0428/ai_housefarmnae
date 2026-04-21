## Doc Status

- Status: `CURRENT`
- Role: Cloudflare 側実装の正本
- Last reviewed: `2026-04-10`
- Read after: [project-nae-pi-cloudflare-role-split.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-pi-cloudflare-role-split.md)

# Project Nae Cloudflare Gateway

This Worker is the public ingress layer for Project Nae.

For V1 it does one narrow job:

- receive LINE Messaging API webhooks
- forward the payload to Raspberry Pi / OpenClaw
- receive image uploads from Raspberry Pi and store them in R2
- keep Cloudflare as the public HTTPS entrance, not the primary database

Current fallback mode:

- use a long random webhook path token
- accept LINE traffic on that secret path if LINE signature verification is unreliable
- keep Pi-side forwarding protected by `PI_FORWARD_TOKEN` and `PI_SIGNING_SECRET`

## Why this split exists

- Cloudflare:
  public HTTPS entrypoint, webhook reception, external-facing ingress
- Raspberry Pi:
  OpenClaw, SQLite, camera jobs, sensor aggregation, AI decisions, ESP32 / SwitchBot control

This matches the role split in
[project-nae-pi-cloudflare-role-split.md](../project-nae-pi-cloudflare-role-split.md).

## Endpoints

- `POST /line/webhook/<token>`
  public LINE webhook receiver in current fallback mode
- `POST /line/webhook`
  reserved for a future strict signature-verified mode when fallback token mode is disabled
- `POST /api/image-upload`
  authenticated Raspberry Pi image upload endpoint for resized JPEGs
- `GET /media/images/...`
  public HTTPS image delivery endpoint backed by R2, suitable for LINE image messages
- `GET /health`
  simple health check without returning the secret webhook path

## Required secrets

Set these with Wrangler:

```bash
cd cloudflare
wrangler secret put LINE_CHANNEL_SECRET
wrangler secret put WEBHOOK_PATH_TOKEN
wrangler secret put PI_FORWARD_TOKEN
wrangler secret put PI_FORWARD_URL
wrangler secret put PI_SIGNING_SECRET
wrangler secret put IMAGE_UPLOAD_TOKEN
```

- `LINE_CHANNEL_SECRET`
  LINE Developers Console の Channel secret。将来 strict signature mode に戻すときに使う
- `WEBHOOK_PATH_TOKEN`
  現在の fallback mode で使う secret path token。repo に直書きしない
- `PI_FORWARD_TOKEN`
  Cloudflare Worker から Pi の受信エンドポイントを呼ぶための Bearer token
- `PI_FORWARD_URL`
  Cloudflare から到達できる Raspberry Pi 側の HTTPS endpoint
- `PI_SIGNING_SECRET`
  `x-project-nae-signature` を生成する共有シークレット。Pi 側で検証する
- `IMAGE_UPLOAD_TOKEN`
  Raspberry Pi から `POST /api/image-upload` を呼ぶための Bearer token

## Required vars

Set the public configuration in [wrangler.jsonc](./wrangler.jsonc):

- `PROJECT_NAME`
- `FORWARD_TIMEOUT_MS`
- `IMAGE_PUBLIC_BASE_URL`

`PI_FORWARD_URL` は、Cloudflare から到達できる HTTPS URL にする。
V1では Raspberry Pi のローカルLANアドレスではなく、Cloudflare Tunnel などの公開入口を想定する。
`IMAGE_PUBLIC_BASE_URL` は R2 Public Bucket か custom domain の base URL にする。
未設定、または placeholder のままの場合、Worker はアップロードレスポンスの
`r2Url` として `https://<worker-domain>/media/<r2-key>` を返す。
この場合、R2 Public Bucket を有効化しなくても LINE に渡せる HTTPS 画像URLを作れる。

### Current deploy note

現在の fallback mode では、次の 2 つを揃えてから deploy する。

1. `wrangler secret put WEBHOOK_PATH_TOKEN`
2. LINE Developers Console の Webhook URL を
   `https://<your-worker-domain>/line/webhook/<token>` に設定

## Local dev

```bash
cd cloudflare
npm install
wrangler dev
```

## Deploy

```bash
cd cloudflare
wrangler deploy
```

After deploy, LINE webhook URL is:

```text
https://<your-worker-domain>/line/webhook/<WEBHOOK_PATH_TOKEN>
```

The image upload URL is:

```text
https://<your-worker-domain>/api/image-upload
```

Uploaded images are available through the Worker:

```text
https://<your-worker-domain>/media/images/<plant_id>/<angle>/<timestamp>_resized.jpg
```

## Raspberry Pi side contract

Raspberry Pi 側には LINE webhook 用の受信エンドポイントを用意する。
受信先の例:

- `https://<pi-public-endpoint>/openclaw/line/webhook`
- `https://<pi-public-endpoint>/api/line/webhook`

Cloudflare Worker は次のヘッダーを付けて POST する:

- `authorization: Bearer <PI_FORWARD_TOKEN>`
- `x-line-signature: <LINE original signature>`
- `x-project-nae-source: cloudflare-worker`
- `x-project-nae-delivery-id: <uuid>`
- `x-project-nae-received-at: <iso8601>`
- `x-project-nae-signature: <base64 hmac of "<receivedAt>.<raw-body>">`

Raspberry Pi の画像アップロード時は次のヘッダーで `POST /api/image-upload` を呼ぶ:

- `authorization: Bearer <IMAGE_UPLOAD_TOKEN>`
- `content-type: image/jpeg`
- `x-project-nae-plant-id: <plant_id>`
- `x-project-nae-camera: <pi_cam|atom_cam>`
- `x-project-nae-angle: <top|side>`
- `x-project-nae-captured-at: <iso8601>`
- `x-project-nae-r2-key: images/<plant_id>/<angle>/<timestamp>_resized.jpg`

Pi 側は少なくとも次をやる:

- `authorization` を検証する
- 可能なら `x-project-nae-signature` を検証する
- `webhookEventId` または `x-project-nae-delivery-id` で冪等処理にする
- 本体JSONを OpenClaw / SQLite のローカル処理へ渡す

## Notes

- The LINE channel access token is not required for webhook ingestion itself.
- Keep the Worker public only for the configured webhook path.
- In V1, Cloudflare does not own the high-frequency source of truth. SQLite on Raspberry Pi does.
- If later you need retry queues or cloud buffering, add D1 / Queues as an explicit V2 expansion.
- In fallback mode, path secrecy replaces LINE signature validation at the Cloudflare edge. Treat the path token like a secret and do not expose it from `/health`.
