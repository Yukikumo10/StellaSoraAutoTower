/**
 * Read-Only GitHub Releases Proxy Route Snippet for SuperVita (Cloudflare Workers)
 *
 * Purpose:
 *   Accelerates SuperVita delta auto-updates for domestic users via your
 *   existing custom domain (e.g. https://logs.yukikumo.top/releases/latest/download/manifest.json)
 *   without requiring any GitHub token and WITHOUT creating an open proxy.
 *
 * Security Guarantees:
 *   1) Read-only: ONLY accepts GET and HEAD methods.
 *   2) Hardcoded upstream repository: Yukikumo10/StellaSoraAutoTower.
 *   3) Strict filename allowlist: ONLY serves "manifest.json", "SuperVita-*.zip", or legacy "AutoTowerEX-*.zip".
 *   4) Rejects path traversal (".."), encoded slashes, backslashes, and arbitrary GitHub URLs.
 *
 * Integration with telemetry-worker/worker.js:
 *   At the very top of `export default { async fetch(request, env) { ... } }`, add:
 *
 *     const url = new URL(request.url);
 *     if (url.pathname.startsWith("/releases/")) {
 *       return handleReleaseProxy(request);
 *     }
 */

const RELEASE_UPSTREAM_REPO = "Yukikumo10/StellaSoraAutoTower";
const ALLOWED_LATEST_RE =
  /^\/releases\/latest\/download\/(manifest\.json|(?:SuperVita|AutoTowerEX)-[A-Za-z0-9._-]+\.zip)$/;
const ALLOWED_TAGGED_RE =
  /^\/releases\/download\/(v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)\/(manifest\.json|(?:SuperVita|AutoTowerEX)-[A-Za-z0-9._-]+\.zip)$/;

function releaseError(status, message) {
  return new Response(JSON.stringify({ ok: false, error: message }), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Access-Control-Allow-Origin": "*",
      "X-Content-Type-Options": "nosniff",
    },
  });
}

function resolveUpstreamReleaseUrl(pathname) {
  // Reject raw traversal or encoded path separators before regex matching.
  if (
    pathname.includes("..") ||
    pathname.includes("\\") ||
    /%2e|%2f|%5c/i.test(pathname)
  ) {
    return null;
  }

  let match = ALLOWED_LATEST_RE.exec(pathname);
  if (match) {
    const filename = match[1];
    return {
      filename,
      upstreamUrl: `https://github.com/${RELEASE_UPSTREAM_REPO}/releases/latest/download/${filename}`,
      cacheTtl: filename === "manifest.json" ? 120 : 86400,
    };
  }

  match = ALLOWED_TAGGED_RE.exec(pathname);
  if (match) {
    const tag = match[1];
    const filename = match[2];
    return {
      filename,
      upstreamUrl: `https://github.com/${RELEASE_UPSTREAM_REPO}/releases/download/${tag}/${filename}`,
      cacheTtl: filename === "manifest.json" ? 120 : 86400,
    };
  }

  return null;
}

export async function handleReleaseProxy(request) {
  if (request.method === "OPTIONS") {
    return new Response(null, {
      status: 204,
      headers: {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
      },
    });
  }

  if (request.method !== "GET" && request.method !== "HEAD") {
    return releaseError(405, "Method not allowed");
  }

  const url = new URL(request.url);
  const target = resolveUpstreamReleaseUrl(url.pathname);
  if (!target) {
    return releaseError(403, "Release asset path not allowlisted");
  }

  const upstreamResp = await fetch(target.upstreamUrl, {
    method: request.method,
    redirect: "follow",
    headers: {
      "User-Agent": "SuperVita-ReleaseProxy/2.0",
    },
    cf: {
      cacheEverything: true,
      cacheTtl: target.cacheTtl,
    },
  });

  if (!upstreamResp.ok) {
    return releaseError(upstreamResp.status === 404 ? 404 : 502, "Upstream release fetch failed");
  }

  const headers = new Headers();
  const isManifest = target.filename === "manifest.json";
  headers.set(
    "Content-Type",
    isManifest ? "application/json; charset=utf-8" : "application/zip"
  );
  const contentLength = upstreamResp.headers.get("Content-Length");
  if (contentLength) {
    headers.set("Content-Length", contentLength);
  }
  const etag = upstreamResp.headers.get("ETag");
  if (etag) {
    headers.set("ETag", etag);
  }
  headers.set(
    "Cache-Control",
    `public, max-age=${target.cacheTtl}, s-maxage=${target.cacheTtl}`
  );
  headers.set("Access-Control-Allow-Origin", "*");
  headers.set("X-Content-Type-Options", "nosniff");
  headers.set("X-SuperVita-Asset", target.filename);

  return new Response(request.method === "HEAD" ? null : upstreamResp.body, {
    status: 200,
    headers,
  });
}
