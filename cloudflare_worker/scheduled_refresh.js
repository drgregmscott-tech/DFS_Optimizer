/**
 * scheduled_refresh.js
 * =====================
 *
 * Session 5.2 -- Scheduling Infrastructure.
 * Phase 1 Audit Fix (2026-12-21): Gates `kind=espn_diff` directly inside this
 * Worker by checking `data/current_slate.json` via the GitHub Contents API
 * (using the existing GH_DISPATCH_TOKEN) before firing `repository_dispatch`.
 * Outside an active pre-lock window (110 min before any future lock through
 * lock), returns HTTP 200 ("skipped") without spinning up a GitHub Actions
 * runner -- eliminating ~95%+ of monthly espn_diff_probe Actions minutes while
 * keeping cron-job.org happy (200 OK). Fails OPEN (dispatches anyway) if the
 * GitHub read fails, and supports `&force=1` for manual testing.
 */

const ESPN_DIFF_LEAD_MINUTES = 110; // 5-min safety margin over Python's 105m window

async function dispatchGithubEvent(env, event_type) {
  const dispatchUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/dispatches`;
  return fetch(dispatchUrl, {
    method: "POST",
    headers: {
      "Accept": "application/vnd.github+json",
      "Authorization": `Bearer ${env.GH_DISPATCH_TOKEN}`,
      "User-Agent": "dfs-optimizer-scheduled-refresh-worker",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({
      event_type,
      client_payload: {
        fired_at_utc: new Date().toISOString(),
        source: "cloudflare_worker/scheduled_refresh.js",
      },
    }),
  });
}

async function checkEspnDiffWindow(env) {
  const url = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/contents/data/current_slate.json`;
  try {
    const resp = await fetch(url, {
      headers: {
        "Accept": "application/vnd.github.raw+json",
        "Authorization": `Bearer ${env.GH_DISPATCH_TOKEN}`,
        "User-Agent": "dfs-optimizer-scheduled-refresh-worker",
        "X-GitHub-Api-Version": "2022-11-28",
      },
    });
    if (!resp.ok) {
      return { shouldDispatch: true, note: `fail-open: GitHub contents HTTP ${resp.status}` };
    }

    let cfg = JSON.parse(await resp.text());
    if (cfg && typeof cfg.content === "string" && cfg.encoding === "base64") {
      cfg = JSON.parse(atob(cfg.content.replace(/\s+/g, "")));
    }

    const slates = Array.isArray(cfg?.slates) ? cfg.slates : [];
    const nowMs = Date.now();
    const leadMs = ESPN_DIFF_LEAD_MINUTES * 60 * 1000;

    let activeCount = 0;
    let earliestFutureStartMs = null;

    for (const s of slates) {
      const lockMs = Date.parse(s?.lock_time_utc || "");
      if (!Number.isFinite(lockMs) || lockMs <= nowMs) {
        continue;
      }
      const windowStartMs = lockMs - leadMs;
      if (nowMs >= windowStartMs) {
        activeCount += 1;
      } else if (earliestFutureStartMs === null || windowStartMs < earliestFutureStartMs) {
        earliestFutureStartMs = windowStartMs;
      }
    }

    if (activeCount > 0) {
      return { shouldDispatch: true, note: `in_window (${activeCount} active slate(s))` };
    }
    if (earliestFutureStartMs !== null) {
      const minsUntil = Math.round((earliestFutureStartMs - nowMs) / 60000);
      return {
        shouldDispatch: false,
        note: `outside ${ESPN_DIFF_LEAD_MINUTES}m window; next window opens in ${minsUntil}m`,
      };
    }
    return { shouldDispatch: false, note: "no future unlocked slates in current_slate.json" };
  } catch (err) {
    return { shouldDispatch: true, note: `fail-open: ${err?.message || String(err)}` };
  }
}

// Keep in sync with refresh_data.yml and espn_diff_probe.yml event types.
const KIND_TO_EVENT_TYPE = {
  vegas: "scheduled_vegas_refresh",
  full: "scheduled_full_refresh",
  injury: "scheduled_injury_refresh",
  espn_diff: "scheduled_espn_diff_probe",
};
const DEFAULT_EVENT_TYPE = "near_lock_refresh";

export default {
  async fetch(request, env, ctx) {
    if (request.method !== "GET") {
      return new Response("Method not allowed -- use GET.", { status: 405 });
    }

    const url = new URL(request.url);
    const suppliedToken = url.searchParams.get("token");
    if (!env.WORKER_AUTH_TOKEN || suppliedToken !== env.WORKER_AUTH_TOKEN) {
      return new Response("Unauthorized.", { status: 401 });
    }

    if (!env.GH_DISPATCH_TOKEN || !env.GITHUB_OWNER || !env.GITHUB_REPO) {
      return new Response(
        "Worker is missing required secrets/env vars (GH_DISPATCH_TOKEN, GITHUB_OWNER, GITHUB_REPO) -- see this file's setup header.",
        { status: 500 }
      );
    }

    const kindParam = url.searchParams.get("kind");
    if (kindParam && !(kindParam in KIND_TO_EVENT_TYPE)) {
      return new Response(
        `Unrecognized kind "${kindParam}" -- expected "vegas", "full", "injury", "espn_diff", or omit for near-lock.`,
        { status: 400 }
      );
    }
    const event_type = kindParam ? KIND_TO_EVENT_TYPE[kindParam] : DEFAULT_EVENT_TYPE;
    const force = url.searchParams.get("force") === "1";

    let gateNote = "";
    if (kindParam === "espn_diff" && !force) {
      const gate = await checkEspnDiffWindow(env);
      gateNote = ` (${gate.note})`;
      if (!gate.shouldDispatch) {
        return new Response(
          `OK -- skipped ${event_type} at ${new Date().toISOString()}${gateNote}`,
          { status: 200 }
        );
      }
    }

    const ghResponse = await dispatchGithubEvent(env, event_type);

    if (ghResponse.status === 204) {
      return new Response(
        `OK -- dispatched ${event_type} at ${new Date().toISOString()}${gateNote}`,
        { status: 200 }
      );
    }

    const errorBody = await ghResponse.text();
    return new Response(
      `GitHub dispatch failed (status ${ghResponse.status}): ${errorBody}`,
      { status: 502 }
    );
  },
};