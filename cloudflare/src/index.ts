type RuntimeEnv = Env & {
  PROJECT_NAME: string;
  FORWARD_TIMEOUT_MS?: string;
  LINE_CHANNEL_SECRET?: string;
  WEBHOOK_PATH_TOKEN?: string;
  PI_FORWARD_TOKEN?: string;
  PI_FORWARD_URL?: string;
  PI_SIGNING_SECRET?: string;
  IMAGE_UPLOAD_TOKEN?: string;
  IMAGE_PUBLIC_BASE_URL?: string;
  MEDIA_BUCKET: R2Bucket;
};

const json = (data: unknown, init?: ResponseInit): Response =>
  Response.json(data, {
    headers: {
      "content-type": "application/json; charset=utf-8",
      ...(init?.headers ?? {}),
    },
    status: init?.status,
  });

const text = (body: string, init?: ResponseInit): Response =>
  new Response(body, {
    headers: {
      "content-type": "text/plain; charset=utf-8",
      ...(init?.headers ?? {}),
    },
    status: init?.status,
  });

function unauthorized(message = "unauthorized"): Response {
  return json({ error: message }, { status: 401 });
}

function badRequest(message: string): Response {
  return json({ error: message }, { status: 400 });
}

function serviceUnavailable(message: string): Response {
  return json({ error: message }, { status: 503 });
}

function notFound(): Response {
  return json({ error: "not_found" }, { status: 404 });
}

function parseTimeout(raw: string | undefined): number {
  const parsed = Number(raw ?? "8000");
  if (!Number.isFinite(parsed)) return 8000;
  return Math.min(Math.max(parsed, 1000), 15000);
}

function cleanSecret(value: string | undefined): string {
  return (value ?? "").trim();
}

function cleanHeader(value: string | null): string {
  return (value ?? "").trim();
}

function getWebhookPath(env: RuntimeEnv): string {
  const token = cleanSecret(env.WEBHOOK_PATH_TOKEN);
  if (!token) {
    return "/line/webhook";
  }
  return `/line/webhook/${token}`;
}

function getImageUploadPath(): string {
  return "/api/image-upload";
}

function getPublicMediaBaseUrl(request: Request, env: RuntimeEnv): string {
  const configured = cleanSecret(env.IMAGE_PUBLIC_BASE_URL);
  if (configured && !configured.includes("PLACEHOLDER")) {
    return configured.replace(/\/+$/, "");
  }
  return `${new URL(request.url).origin}/media`;
}

function parseMediaR2Key(pathname: string): string | null {
  if (!pathname.startsWith("/media/")) {
    return null;
  }
  try {
    return pathname
      .slice("/media/".length)
      .split("/")
      .map((segment) => decodeURIComponent(segment))
      .join("/");
  } catch {
    return null;
  }
}

function isLineVerificationRequest(request: Request, bodyText: string): boolean {
  const userAgent = request.headers.get("user-agent") ?? "";
  if (!userAgent.startsWith("LineBotWebhook/")) {
    return false;
  }

  try {
    const payload = JSON.parse(bodyText) as { events?: unknown };
    return Array.isArray(payload.events) && payload.events.length === 0;
  } catch {
    return false;
  }
}

function encodeUtf8(input: string): Uint8Array {
  return new TextEncoder().encode(input);
}

function toArrayBuffer(bytes: Uint8Array): ArrayBuffer {
  return bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer;
}

function toBase64(bytes: ArrayBuffer): string {
  const view = new Uint8Array(bytes);
  let binary = "";
  for (const byte of view) {
    binary += String.fromCharCode(byte);
  }
  return btoa(binary);
}

function timingSafeEqual(a: string, b: string): boolean {
  const left = encodeUtf8(a);
  const right = encodeUtf8(b);
  if (left.length !== right.length) return false;
  let diff = 0;
  for (let index = 0; index < left.length; index += 1) {
    diff |= left[index] ^ right[index];
  }
  return diff === 0;
}

async function createHmac(secret: string, input: Uint8Array): Promise<string> {
  const secretBytes = encodeUtf8(secret);
  const key = await crypto.subtle.importKey(
    "raw",
    toArrayBuffer(secretBytes),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const signature = await crypto.subtle.sign("HMAC", key, toArrayBuffer(input));
  return toBase64(signature);
}

async function verifyLineSignature(request: Request, secret: string, bodyBytes: Uint8Array): Promise<boolean> {
  const signature = request.headers.get("x-line-signature");
  if (!signature) return false;
  const expected = await createHmac(secret, bodyBytes);
  return timingSafeEqual(signature, expected);
}

function hasBearerToken(request: Request, expectedToken: string): boolean {
  const authHeader = cleanHeader(request.headers.get("authorization"));
  if (!authHeader.startsWith("Bearer ")) {
    return false;
  }
  return timingSafeEqual(authHeader.slice("Bearer ".length), expectedToken);
}

function isAllowedPlantId(value: string): boolean {
  return /^[a-zA-Z0-9_-]+$/.test(value);
}

function isAllowedAngle(value: string): value is "top" | "side" {
  return value === "top" || value === "side";
}

function isAllowedCamera(value: string): value is "pi_cam" | "atom_cam" {
  return value === "pi_cam" || value === "atom_cam";
}

function isAllowedR2Key(key: string): boolean {
  return /^[a-zA-Z0-9/_\-.]+$/.test(key) && !key.includes("..");
}

function buildPublicImageUrl(baseUrl: string, r2Key: string): string {
  const trimmedBase = baseUrl.replace(/\/+$/, "");
  const encodedKey = r2Key
    .split("/")
    .map((segment) => encodeURIComponent(segment))
    .join("/");
  return `${trimmedBase}/${encodedKey}`;
}

async function handleMediaGet(request: Request, env: RuntimeEnv, r2Key: string): Promise<Response> {
  if (!r2Key || !isAllowedR2Key(r2Key) || !r2Key.startsWith("images/")) {
    return badRequest("invalid_media_key");
  }

  const object = await env.MEDIA_BUCKET.get(r2Key);
  if (object === null) {
    return notFound();
  }

  const headers = new Headers();
  object.writeHttpMetadata(headers);
  headers.set("etag", object.httpEtag);
  if (!headers.has("cache-control")) {
    headers.set("cache-control", "public, max-age=3600");
  }

  return new Response(object.body, { headers });
}

async function handleImageUpload(request: Request, env: RuntimeEnv): Promise<Response> {
  const uploadToken = cleanSecret(env.IMAGE_UPLOAD_TOKEN);
  if (!uploadToken) {
    return serviceUnavailable("image_upload_token_not_configured");
  }
  if (!hasBearerToken(request, uploadToken)) {
    return unauthorized("invalid_image_upload_token");
  }

  const publicBaseUrl = getPublicMediaBaseUrl(request, env);

  const plantId = cleanHeader(request.headers.get("x-project-nae-plant-id"));
  const angle = cleanHeader(request.headers.get("x-project-nae-angle"));
  const camera = cleanHeader(request.headers.get("x-project-nae-camera"));
  const capturedAt = cleanHeader(request.headers.get("x-project-nae-captured-at"));
  const r2Key = cleanHeader(request.headers.get("x-project-nae-r2-key"));

  if (!isAllowedPlantId(plantId)) {
    return badRequest("invalid_plant_id");
  }
  if (!isAllowedAngle(angle)) {
    return badRequest("invalid_angle");
  }
  if (!isAllowedCamera(camera)) {
    return badRequest("invalid_camera");
  }
  if (!capturedAt || Number.isNaN(Date.parse(capturedAt))) {
    return badRequest("invalid_captured_at");
  }
  if (!r2Key || !isAllowedR2Key(r2Key)) {
    return badRequest("invalid_r2_key");
  }

  const expectedPrefix = `images/${plantId}/${angle}/`;
  if (!r2Key.startsWith(expectedPrefix) || !r2Key.endsWith(".jpg")) {
    return badRequest("r2_key_out_of_scope");
  }

  const contentType = cleanHeader(request.headers.get("content-type")) || "image/jpeg";
  if (!contentType.startsWith("image/")) {
    return badRequest("invalid_content_type");
  }

  const body = await request.arrayBuffer();
  if (body.byteLength === 0) {
    return badRequest("empty_body");
  }

  await env.MEDIA_BUCKET.put(r2Key, body, {
    httpMetadata: {
      contentType,
      cacheControl: "public, max-age=31536000, immutable",
    },
    customMetadata: {
      "plant-id": plantId,
      camera,
      angle,
      "captured-at": capturedAt,
    },
  });

  return json({
    ok: true,
    r2Key,
    r2Url: buildPublicImageUrl(publicBaseUrl, r2Key),
    uploadedAt: new Date().toISOString(),
    sizeBytes: body.byteLength,
  });
}

function buildForwardHeaders(
  request: Request,
  env: RuntimeEnv,
  deliveryId: string,
  receivedAt: string,
  forwardSignature: string | null,
): Headers {
  const headers = new Headers();
  headers.set("content-type", request.headers.get("content-type") ?? "application/json; charset=utf-8");
  headers.set("x-project-nae-source", "cloudflare-worker");
  headers.set("x-project-nae-delivery-id", deliveryId);
  headers.set("x-project-nae-received-at", receivedAt);

  const lineSignature = request.headers.get("x-line-signature");
  if (lineSignature) {
    headers.set("x-line-signature", lineSignature);
  }

  if (env.PI_FORWARD_TOKEN) {
    headers.set("authorization", `Bearer ${env.PI_FORWARD_TOKEN}`);
  }

  if (forwardSignature) {
    headers.set("x-project-nae-signature", forwardSignature);
  }

  return headers;
}

async function forwardWebhookToPi(request: Request, env: RuntimeEnv, bodyText: string): Promise<Response> {
  const forwardUrl = cleanSecret(env.PI_FORWARD_URL);
  const signingSecret = cleanSecret(env.PI_SIGNING_SECRET);
  const forwardToken = cleanSecret(env.PI_FORWARD_TOKEN);

  if (!forwardUrl) {
    return json({ error: "pi_forward_url_not_configured" }, { status: 503 });
  }

  const receivedAt = new Date().toISOString();
  const deliveryId = crypto.randomUUID();
  const signedPayload = encodeUtf8(`${receivedAt}.${bodyText}`);
  const forwardSignature = signingSecret
    ? await createHmac(signingSecret, signedPayload)
    : null;

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort("forward_timeout"), parseTimeout(env.FORWARD_TIMEOUT_MS));

  try {
    const response = await fetch(forwardUrl, {
      method: "POST",
      headers: buildForwardHeaders(
        request,
        {
          ...env,
          PI_FORWARD_TOKEN: forwardToken,
        },
        deliveryId,
        receivedAt,
        forwardSignature,
      ),
      body: bodyText,
      signal: controller.signal,
    });

    if (!response.ok) {
      return json(
        {
          error: "pi_forward_failed",
          deliveryId,
          forwardStatus: response.status,
        },
        { status: 502 },
      );
    }

    return json({
      ok: true,
      forwarded: true,
      deliveryId,
      receivedAt,
    });
  } catch (error) {
    console.error(
      JSON.stringify({
        level: "error",
        message: "pi_forward_exception",
        error: error instanceof Error ? error.message : String(error),
        deliveryId,
      }),
    );

    return json(
      {
        error: "pi_forward_unreachable",
        deliveryId,
      },
      { status: 502 },
    );
  } finally {
    clearTimeout(timeoutId);
  }
}

export default {
  async fetch(request: Request, env: RuntimeEnv): Promise<Response> {
    const url = new URL(request.url);

    try {
      if (request.method === "GET" && url.pathname === "/health") {
        const secretPathMode = Boolean(cleanSecret(env.WEBHOOK_PATH_TOKEN));
        const publicMediaBaseUrl = getPublicMediaBaseUrl(request, env);
        return json({
          ok: true,
          project: env.PROJECT_NAME,
          service: "project-nae-gateway",
          lineConfigured: Boolean(env.LINE_CHANNEL_SECRET),
          piForwardConfigured: Boolean(env.PI_FORWARD_URL),
          imageUploadConfigured: Boolean(env.IMAGE_UPLOAD_TOKEN),
          imagePublicBaseUrlConfigured: Boolean(cleanSecret(env.IMAGE_PUBLIC_BASE_URL)),
          publicMediaBaseUrl,
          lineIngressMode: secretPathMode ? "secret_path" : "signature_verified",
          webhookPathConfigured: secretPathMode,
        });
      }

      const mediaR2Key = parseMediaR2Key(url.pathname);
      if ((request.method === "GET" || request.method === "HEAD") && mediaR2Key !== null) {
        return handleMediaGet(request, env, mediaR2Key);
      }

      if (request.method === "POST" && url.pathname === getImageUploadPath()) {
        return handleImageUpload(request, env);
      }

      if (request.method === "POST" && url.pathname === getWebhookPath(env)) {
        const bodyBuffer = await request.arrayBuffer();
        const bodyBytes = new Uint8Array(bodyBuffer);
        const bodyText = new TextDecoder().decode(bodyBytes);
        const lineSecret = cleanSecret(env.LINE_CHANNEL_SECRET);
        const secretPathMode = Boolean(cleanSecret(env.WEBHOOK_PATH_TOKEN));

        if (!lineSecret && !secretPathMode) {
          return unauthorized("line_channel_secret_not_configured");
        }

        const valid = secretPathMode ? true : await verifyLineSignature(request, lineSecret, bodyBytes);
        if (!valid) {
          if (isLineVerificationRequest(request, bodyText)) {
            console.warn(
              JSON.stringify({
                level: "warn",
                message: "line_verification_bypassed_signature",
                bodyLength: bodyBytes.byteLength,
                userAgent: request.headers.get("user-agent"),
              }),
            );
            return json({ ok: true, verification: true });
          }

          const providedSignature = request.headers.get("x-line-signature") ?? "";
          const expectedSignature = await createHmac(lineSecret, bodyBytes);
          console.warn(
            JSON.stringify({
              level: "warn",
              message: "invalid_line_signature",
              bodyLength: bodyBytes.byteLength,
              providedSignaturePrefix: providedSignature.slice(0, 12),
              expectedSignaturePrefix: expectedSignature.slice(0, 12),
              userAgent: request.headers.get("user-agent"),
            }),
          );
          return unauthorized("invalid_line_signature");
        }

        return forwardWebhookToPi(request, env, bodyText);
      }

      return notFound();
    } catch (error) {
      console.error(
        JSON.stringify({
          level: "error",
          message: "request_failed",
          path: url.pathname,
          error: error instanceof Error ? error.message : String(error),
        }),
      );
      return text("internal_error", { status: 500 });
    }
  },
} satisfies ExportedHandler<RuntimeEnv>;
