// 腾讯云 EdgeOne Makers 边缘函数：/api/cos-sts
// 验证团队上传口令后，向腾讯云 STS 申请 15 分钟有效、仅允许写入指定前缀的临时凭证
// 零第三方依赖，纯 Web Crypto API (TC3-HMAC-SHA256)

const DEFAULT_BUCKET = "live-review-videos-1504034332";
const DEFAULT_REGION = "ap-guangzhou";
const ALLOWED_PREFIXES = ["raw_uploads/", "videos/"];

function jsonResp(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

async function sha256Hex(str) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(str));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function hmacSha256(keyBytes, msg) {
  const cryptoKey = await crypto.subtle.importKey(
    "raw",
    keyBytes,
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sig = await crypto.subtle.sign("HMAC", cryptoKey, new TextEncoder().encode(msg));
  return new Uint8Array(sig);
}

function toHex(bytes) {
  return [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function requestTencentSTS({ secretId, secretKey, bucket, region, prefix, durationSeconds = 900 }) {
  const appId = bucket.split("-").pop();
  const policy = {
    version: "2.0",
    statement: [
      {
        action: [
          "name/cos:PutObject",
          "name/cos:PostObject",
          "name/cos:InitiateMultipartUpload",
          "name/cos:ListMultipartUploads",
          "name/cos:ListParts",
          "name/cos:UploadPart",
          "name/cos:CompleteMultipartUpload",
          "name/cos:AbortMultipartUpload",
        ],
        effect: "allow",
        resource: [
          `qcs::cos:${region}:uid/${appId}:${bucket}/${prefix}*`,
        ],
      },
    ],
  };

  const payload = JSON.stringify({
    Name: "live-review-uploader",
    Policy: encodeURIComponent(JSON.stringify(policy)),
    DurationSeconds: durationSeconds,
  });

  const host = "sts.tencentcloudapi.com";
  const service = "sts";
  const timestamp = Math.floor(Date.now() / 1000);
  const dateStr = new Date(timestamp * 1000).toISOString().slice(0, 10);

  const hashedPayload = await sha256Hex(payload);
  const canonicalHeaders = `content-type:application/json; charset=utf-8\nhost:${host}\n`;
  const signedHeaders = "content-type;host";
  const canonicalRequest = [
    "POST",
    "/",
    "",
    canonicalHeaders,
    signedHeaders,
    hashedPayload,
  ].join("\n");

  const credentialScope = `${dateStr}/${service}/tc3_request`;
  const hashedCanonicalRequest = await sha256Hex(canonicalRequest);
  const stringToSign = [
    "TC3-HMAC-SHA256",
    String(timestamp),
    credentialScope,
    hashedCanonicalRequest,
  ].join("\n");

  const kDate = await hmacSha256(new TextEncoder().encode("TC3" + secretKey), dateStr);
  const kService = await hmacSha256(kDate, service);
  const kSigning = await hmacSha256(kService, "tc3_request");
  const signature = toHex(await hmacSha256(kSigning, stringToSign));

  const authorization =
    `TC3-HMAC-SHA256 Credential=${secretId}/${credentialScope}, SignedHeaders=${signedHeaders}, Signature=${signature}`;

  const res = await fetch(`https://${host}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Host": host,
      "X-TC-Action": "GetFederationToken",
      "X-TC-Version": "2018-08-13",
      "X-TC-Region": region,
      "X-TC-Timestamp": String(timestamp),
      "Authorization": authorization,
    },
    body: payload,
  });

  const data = await res.json();
  if (!res.ok || data?.Response?.Error) {
    const errMsg = data?.Response?.Error?.Message || `STS 请求失败 (${res.status})`;
    throw new Error(errMsg);
  }
  return data.Response;
}

export async function onRequestPost(context) {
  try {
    const pEnv = (typeof process !== "undefined" && process && process.env) ? process.env : {};
    const cEnv = (context && context.env) ? context.env : {};
    const getEnv = (k) => String(cEnv[k] ?? pEnv[k] ?? "").trim();

    const secretId = getEnv("COS_SECRET_ID");
    const secretKey = getEnv("COS_SECRET_KEY");
    const uploadPassword = getEnv("UPLOAD_PASSWORD");
    const bucket = getEnv("COS_BUCKET") || DEFAULT_BUCKET;
    const region = getEnv("COS_REGION") || DEFAULT_REGION;

    if (!secretId || !secretKey || !uploadPassword) {
      const diag = [
        `COS_SECRET_ID:${secretId ? "已读取" : "缺失"}`,
        `COS_SECRET_KEY:${secretKey ? "已读取" : "缺失"}`,
        `UPLOAD_PASSWORD:${uploadPassword ? "已读取" : "缺失"}`,
      ].join(" / ");
      return jsonResp(
        {
          ok: false,
          error: `服务端尚未读取到完整环境变量（${diag}）。请确认在 EdgeOne 项目设置→环境变量中勾选了「生产环境」，保存后重新部署。`,
        },
        500
      );
    }

    let body = {};
    try {
      body = await context.request.json();
    } catch (_) {
      return jsonResp({ ok: false, error: "请求格式错误" }, 400);
    }

    const pwd = String(body.password || "").trim();
    if (!pwd || pwd !== uploadPassword) {
      return jsonResp({ ok: false, error: "团队上传口令不正确，请核对后重试" }, 403);
    }

    const prefix = ALLOWED_PREFIXES.includes(body.prefix) ? body.prefix : "raw_uploads/";
    const sts = await requestTencentSTS({
      secretId,
      secretKey,
      bucket,
      region,
      prefix,
      durationSeconds: 900, // 15 分钟有效
    });

    return jsonResp({
      ok: true,
      bucket,
      region,
      prefix,
      credentials: sts.Credentials,
      startTime: Math.floor(Date.now() / 1000),
      expiredTime: sts.ExpiredTime,
    });
  } catch (err) {
    return jsonResp({ ok: false, error: err?.message || "签发临时凭证失败" }, 500);
  }
}

export async function onRequestGet() {
  return jsonResp({ ok: true, service: "cos-sts", method: "POST required" });
}
