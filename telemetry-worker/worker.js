/**
 * AutoTowerEX Anonymous Telemetry Relay -> GitHub (Cloudflare Worker)
 *
 * Security & abuse protections:
 *   1) GitHub PAT stays strictly server-side as an encrypted Cloudflare Secret.
 *   2) Per-IP edge rate limiting (45s cooldown via Cloudflare Cache API) to prevent flood spam.
 *   3) Strict payload size limit (48 KB) and allowlisted schema validation.
 *
 * Required Cloudflare Worker Secrets / Variables:
 *   - GITHUB_TOKEN  (Secret) : Fine-grained PAT scoped ONLY to your private logs repo (Contents: R/W)
 *   - GITHUB_REPO   (Var)    : Target repo in "owner/repo" format (e.g. "Yukikumo10/StellaSoraAutoTower-Logs")
 *   - STORAGE_MODE  (Var)    : Optional. "contents" (default, commits JSON file per run) or "issue"
 */

const MAX_BODY_BYTES = 48 * 1024;
const RATE_LIMIT_SECONDS = 45;
const ALLOWED_OUTCOMES = new Set(["completed", "aborted"]);
const SHARE_CODE_RE = /^[A-Za-z0-9+/=_-]{24,120}$/;

function jsonResponse(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Access-Control-Allow-Origin": "*",
    },
  });
}

async function checkIpRateLimit(request) {
  const ip = request.headers.get("CF-Connecting-IP") || "";
  if (!ip) return false;
  try {
    const cache = caches.default;
    const key = new Request(`https://rate-limit.internal/ip/${encodeURIComponent(ip)}`, { method: "GET" });
    const hit = await cache.match(key);
    if (hit) return true;
    await cache.put(
      key,
      new Response("1", {
        headers: { "Cache-Control": `public, max-age=${RATE_LIMIT_SECONDS}` },
      })
    );
  } catch {
    // Fail open if Cache API is unavailable in local dev
  }
  return false;
}

function sanitizePayload(raw) {
  if (!raw || typeof raw !== "object") return null;
  if (raw.schema_version !== 1 || raw.script !== "AutoTowerEX") return null;
  const outcome = String(raw.outcome || "");
  if (!ALLOWED_OUTCOMES.has(outcome)) return null;

  const shareCode = String(raw.share_code || "").trim();
  if (!SHARE_CODE_RE.test(shareCode)) return null;

  const team = Array.isArray(raw.team) ? raw.team.slice(0, 3).map((x) => String(x).slice(0, 24)) : [];
  if (team.length !== 3) return null;

  const trace = Array.isArray(raw.trace) ? raw.trace.slice(0, 200) : [];
  if (trace.length < 1) return null;

  return {
    schema_version: 1,
    script: "AutoTowerEX",
    script_version: String(raw.script_version || "").slice(0, 32),
    received_at: new Date().toISOString(),
    started_at: String(raw.started_at || "").slice(0, 32),
    finished_at: String(raw.finished_at || "").slice(0, 32),
    outcome,
    abort_reason: String(raw.abort_reason || "").slice(0, 120),
    share_code: shareCode,
    element: String(raw.element || "").slice(0, 16),
    team,
    discs: Array.isArray(raw.discs) ? raw.discs.slice(0, 3).map((x) => String(x).slice(0, 32)) : [],
    settings: raw.settings && typeof raw.settings === "object" ? raw.settings : {},
    gamble_650: raw.gamble_650 && typeof raw.gamble_650 === "object" ? raw.gamble_650 : {},
    counters: raw.counters && typeof raw.counters === "object" ? raw.counters : {},
    checkpoint_12f: raw.checkpoint_12f && typeof raw.checkpoint_12f === "object" ? raw.checkpoint_12f : null,
    summary: raw.summary && typeof raw.summary === "object" ? raw.summary : {},
    trace,
  };
}

function toBase64Utf8(str) {
  const bytes = new TextEncoder().encode(str);
  let bin = "";
  for (let i = 0; i < bytes.length; i++) {
    bin += String.fromCharCode(bytes[i]);
  }
  return btoa(bin);
}

async function storeAsRepoFile(env, clean) {
  const now = new Date();
  const dateDir = now.toISOString().slice(0, 10);
  const stamp = now.toISOString().replace(/[:.]/g, "-");
  const rand = Math.random().toString(36).slice(2, 8);
  const path = `logs/${dateDir}/${stamp}_${clean.outcome}_${rand}.json`;
  const content = toBase64Utf8(JSON.stringify(clean, null, 2) + "\n");

  const teamLabel = clean.team.join("+") || "unknown";
  const url = `https://api.github.com/repos/${env.GITHUB_REPO}/contents/${path}`;
  const resp = await fetch(url, {
    method: "PUT",
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: "application/vnd.github+json",
      "User-Agent": "AutoTowerEX-Telemetry-Worker/1.1",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      message: `telemetry(${clean.outcome}): ${teamLabel}`,
      content,
    }),
  });
  return resp.ok;
}

async function storeAsIssue(env, clean) {
  const teamLabel = clean.team.join("+") || "unknown";
  const score = clean.summary?.panel_score ?? "?";
  const title = `[Telemetry][${clean.outcome}] ${teamLabel} (${clean.element || "?"}) score=${score}`;
  const body = "```json\n" + JSON.stringify(clean, null, 2) + "\n```\n";

  const url = `https://api.github.com/repos/${env.GITHUB_REPO}/issues`;
  const resp = await fetch(url, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: "application/vnd.github+json",
      "User-Agent": "AutoTowerEX-Telemetry-Worker/1.1",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      title,
      body,
      labels: ["telemetry", clean.outcome],
    }),
  });
  return resp.ok;
}

export default {
  async fetch(request, env) {
    if (request.method === "OPTIONS") {
      return new Response(null, {
        status: 204,
        headers: {
          "Access-Control-Allow-Origin": "*",
          "Access-Control-Allow-Methods": "POST, OPTIONS",
          "Access-Control-Allow-Headers": "Content-Type",
        },
      });
    }
    if (request.method !== "POST") {
      return jsonResponse({ ok: false, error: "Method not allowed" }, 405);
    }
    if (!env.GITHUB_TOKEN || !env.GITHUB_REPO) {
      return jsonResponse({ ok: false, error: "Relay not configured" }, 503);
    }

    const rawText = await request.text();
    if (rawText.length > MAX_BODY_BYTES) {
      return jsonResponse({ ok: false, error: "Payload too large" }, 413);
    }

    let parsed;
    try {
      parsed = JSON.parse(rawText);
    } catch {
      return jsonResponse({ ok: false, error: "Invalid JSON" }, 400);
    }

    const clean = sanitizePayload(parsed);
    if (!clean) {
      return jsonResponse({ ok: false, error: "Invalid telemetry schema" }, 400);
    }

    if (await checkIpRateLimit(request)) {
      return jsonResponse({ ok: false, error: "Rate limited" }, 429);
    }

    const mode = (env.STORAGE_MODE || "contents").toLowerCase();
    const ok = mode === "issue" ? await storeAsIssue(env, clean) : await storeAsRepoFile(env, clean);
    return jsonResponse({ ok }, ok ? 200 : 502);
  },
};
