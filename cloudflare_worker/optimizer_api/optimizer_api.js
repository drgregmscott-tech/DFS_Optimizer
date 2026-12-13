/**
 * optimizer_api.js
 * =================
 *
 * Session 7.2b -- UI-Optimizer Integration (real-solver dispatch path).
 *
 * WHY THIS EXISTS: the frontend (Session 7.1) is a static, client-only page
 * with no server of its own -- it can never hold a GitHub token (a private
 * repo's raw files are not publicly fetchable, and a token embedded in shipped
 * JS would be world-readable). This Worker is the credentialed middle layer: it
 * holds the SAME `GH_DISPATCH_TOKEN` secret Session 5.2's scheduled_refresh.js
 * already uses, and does two things with it that a static page cannot do on
 * its own:
 *
 *   1. DISPATCH -- fire a `repository_dispatch` event (type
 *      `run_optimizer_request`) carrying the UI's current controls
 *      (site/week/exposure/uniqueness/stacking/lock/exclude) as
 *      `client_payload`, which run_optimizer_dispatch.yml picks up and
 *      runs through the real, already-validated `optimizer.py`. Returns a
 *      `request_id` immediately -- this endpoint does NOT wait for the
 *      Action to finish (GitHub Actions cold start + solve is commonly
 *      30-90+ seconds, see this session's architecture discussion).
 *
 *   2. POLL -- given a `request_id`, use the GitHub Contents API
 *      (authenticated, works against a private repo) to check whether
 *      `output/ui_requests/{request_id}.csv` (success) or
 *      `output/ui_requests/{request_id}.error.txt` (optimizer.py raised)
 *      exists yet, and return its content directly -- so the frontend never
 *      needs its own GitHub credentials to read the private repo's result.
 */

const POLL_PENDING_RETRY_HINT_MS = 4000; // suggested to the client, not enforced server-side

function auth(request, env) {
  const url = new URL(request.url);
  const suppliedToken = url.searchParams.get("token");
  return env.WORKER_AUTH_TOKEN && suppliedToken === env.WORKER_AUTH_TOKEN;
}

function corsHeaders() {
  return {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
  };
}

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...corsHeaders() },
  });
}

async function handleDispatch(url, env) {
  const site = url.searchParams.get("site");
  const slateId = url.searchParams.get("slate_id");
  if (!validSite(site) || !validSlateId(slateId)) {
    return json({ error: "site must be dk/fd and slate_id must be 1-64 alphanumeric/hyphen/underscore chars." }, 400);
  }
  const clientIdRaw = url.searchParams.get("client_id");
  const client_id = clientIdRaw && /^[A-Za-z0-9_-]{1,64}$/.test(clientIdRaw) ? clientIdRaw : "shared";
  if (!env.GH_DISPATCH_TOKEN || !env.GITHUB_OWNER || !env.GITHUB_REPO) {
    return json(
      { error: "Worker is missing required secrets/env vars (GH_DISPATCH_TOKEN, GITHUB_OWNER, GITHUB_REPO) -- see this file's setup header." },
      500,
    );
  }

  const request_id = crypto.randomUUID();

  const passthroughKeys = [
    "mode", "n_lineups", "max_exposure", "uniqueness", "randomization_pct",
    "seed", "stack_mode", "stack_size", "stack_positions", "bring_back", "bring_back_top_games",
    "stack_team", "stack_game", "game_stack_min_players", "mini_stack_type",
    "stack_candidate_pool", "stack_diversify",
    "stack_dog_candidates", "dog_stack_size",
    "lock", "exclude",
    "min_salary_pct", "flex_positions",
    "min_projection", "min_total_ownership",
    "participation_floors",
    "max_team_players", "max_game_players",
    "format", "min_team_players",
    "player_exposure", "thumbs_up", "thumbs_down",
    "position_exposure",
    "flex_position_cap",
    "allow_skill_vs_opp_dst",
    "lambda",
    "dart_exposure_cap", "dart_floor_threshold",
    "cheap_filler_exposure_cap", "cheap_filler_salary_max",
    "sd_require_cpt_qb", "sd_cheap_tier_penalty", "sd_cheap_tier_range",
    "sd_stack_cap", "sd_stack_cap_penalty", "sd_qb_partner_bonus",
    "sd_exclude_cpt_positions", "sd_k_cpt_penalty",
    "sd_heavy_side_cpt_penalty",
    "cl_dst_band_bonus", "cl_dst_expensive_penalty",
    "cl_zero_punt_penalty", "cl_three_plus_punt_penalty",
    "cl_same_pos_punt_penalty",
    "cl_flex_rb_bonus", "cl_flex_wr_penalty",
    "cl_flex_wr_highprice_bonus", "cl_flex_wr_midprice_penalty",
    "cl_four_wr_no_stud_penalty",
    "cl_qb_double_stack_bonus", "cl_qb_double_stack_bringback_bonus",
    "cl_qb_mid_fav_penalty", "cl_low_own_count_penalty",
    "cl_very_low_own_penalty", "cl_home_qb_bonus", "cl_home_te_bonus",
    "require_n_from_group",
  ];
  const params = {};
  for (const key of passthroughKeys) {
    const v = url.searchParams.get(key);
    if (v !== null && v !== "") params[key] = v;
  }
  const client_payload = { request_id, site, slate_id: slateId, client_id, params };

  const dispatchUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/dispatches`;
  const ghResponse = await fetch(dispatchUrl, {
    method: "POST",
    headers: {
      "Accept": "application/vnd.github+json",
      "Authorization": `Bearer ${env.GH_DISPATCH_TOKEN}`,
      "User-Agent": "dfs-optimizer-api-worker",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({
      event_type: "run_optimizer_request",
      client_payload,
    }),
  });

  if (ghResponse.status !== 204) {
    const errorBody = await ghResponse.text();
    return json({ error: `GitHub dispatch failed (status ${ghResponse.status}): ${errorBody}` }, 502);
  }

  return json({ request_id, poll_retry_hint_ms: POLL_PENDING_RETRY_HINT_MS });
}

async function fetchRepoFile(env, path) {
  const contentsUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/contents/${path}`;
  const res = await fetch(contentsUrl, {
    headers: {
      "Accept": "application/vnd.github+json",
      "Authorization": `Bearer ${env.GH_DISPATCH_TOKEN}`,
      "User-Agent": "dfs-optimizer-api-worker",
      "X-GitHub-Api-Version": "2022-11-28",
    },
  });
  if (res.status === 404) return null;
  if (!res.ok) {
    throw new Error(`GitHub contents API failed for ${path} (status ${res.status}): ${await res.text()}`);
  }
  const data = await res.json();
  const decoded = decodeURIComponent(escape(atob(data.content.replace(/\s/g, ""))));
  return decoded;
}

async function fetchRepoFileLastCommitDate(env, path) {
  try {
    const apiUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/commits?path=${encodeURIComponent(path)}&per_page=1`;
    const res = await fetch(apiUrl, { headers: ghHeaders(env) });
    if (!res.ok) return null;
    const commits = await res.json();
    if (!Array.isArray(commits) || !commits.length) return null;
    return commits[0].commit && commits[0].commit.committer && commits[0].commit.committer.date || null;
  } catch (e) {
    return null;
  }
}

function ghHeaders(env) {
  return {
    "Accept": "application/vnd.github+json",
    "Authorization": `Bearer ${env.GH_DISPATCH_TOKEN}`,
    "User-Agent": "dfs-optimizer-api-worker",
    "X-GitHub-Api-Version": "2022-11-28",
  };
}

const GITHUB_WRITE_RETRY_ATTEMPTS = 3;

async function withFreshSha(env, apiUrl, attemptFn) {
  let lastErr;
  for (let attempt = 1; attempt <= GITHUB_WRITE_RETRY_ATTEMPTS; attempt++) {
    const getRes = await fetch(apiUrl, { headers: ghHeaders(env) });
    let sha, exists;
    if (getRes.status === 200) {
      sha = (await getRes.json()).sha;
      exists = true;
    } else if (getRes.status === 404) {
      sha = undefined;
      exists = false;
    } else {
      throw new Error(`GitHub contents API GET failed for ${apiUrl} (status ${getRes.status}): ${await getRes.text()}`);
    }
    const res = await attemptFn(sha, exists);
    if (res.ok) return res;
    if (res.status === 409 && attempt < GITHUB_WRITE_RETRY_ATTEMPTS) {
      lastErr = `409 on attempt ${attempt}, retrying with a fresh sha`;
      continue;
    }
    throw new Error(`GitHub contents API write failed for ${apiUrl} (status ${res.status}): ${await res.text()}`);
  }
  throw new Error(`GitHub contents API write failed for ${apiUrl} after ${GITHUB_WRITE_RETRY_ATTEMPTS} attempts (${lastErr})`);
}

async function putRepoFile(env, path, contentText, message) {
  const apiUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/contents/${path}`;
  const b64 = btoa(unescape(encodeURIComponent(contentText)));
  await withFreshSha(env, apiUrl, function (sha) {
    const body = { message, content: b64, branch: "main" };
    if (sha) body.sha = sha;
    return fetch(apiUrl, {
      method: "PUT",
      headers: { ...ghHeaders(env), "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  });
}

async function listRepoDir(env, dirPath) {
  const apiUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/contents/${dirPath}`;
  const res = await fetch(apiUrl, { headers: ghHeaders(env) });
  if (res.status === 404) return [];
  if (!res.ok) {
    throw new Error(`GitHub contents API list failed for ${dirPath} (status ${res.status}): ${await res.text()}`);
  }
  const data = await res.json();
  return Array.isArray(data) ? data : [];
}

function validSite(site) {
  return site === "dk" || site === "fd";
}
function validSlateId(slateId) {
  return typeof slateId === "string" && /^[a-zA-Z0-9_-]{1,64}$/.test(slateId);
}

async function handleSaveSlate(request, url, env) {
  const site = url.searchParams.get("site");
  const slateId = url.searchParams.get("slate_id");
  if (!validSite(site) || !validSlateId(slateId)) {
    return json({ error: "site must be dk/fd and slate_id must be 1-64 alphanumeric/hyphen/underscore chars." }, 400);
  }
  if (!env.GH_DISPATCH_TOKEN || !env.GITHUB_OWNER || !env.GITHUB_REPO) {
    return json({ error: "Worker is missing required secrets/env vars -- see this file's setup header." }, 500);
  }
  let body;
  try {
    body = await request.json();
  } catch (e) {
    return json({ error: "Request body must be JSON." }, 400);
  }
  if (!body || (body.kind !== "pool" && body.kind !== "lineup") || body.payload === undefined) {
    return json({ error: "Body must include kind ('pool' or 'lineup') and payload." }, 400);
  }
  const record = {
    kind: body.kind,
    filename: body.filename || "",
    label: body.label || slateId,
    week: body.week || "1",
    payload: body.payload,
    savedAt: new Date().toISOString(),
  };
  try {
    await putRepoFile(
      env, `data/ui_slates/${site}_${slateId}.json`, JSON.stringify(record),
      `UI slate save: ${site} ${slateId} [skip ci]`,
    );
  } catch (err) {
    return json({ error: `Save failed: ${err.message}` }, 502);
  }
  return json({ ok: true });
}

async function handleLoadSlate(url, env) {
  const site = url.searchParams.get("site");
  const slateId = url.searchParams.get("slate_id");
  if (!validSite(site) || !validSlateId(slateId)) {
    return json({ error: "site must be dk/fd and slate_id must be 1-64 alphanumeric/hyphen/underscore chars." }, 400);
  }
  try {
    const text = await fetchRepoFile(env, `data/ui_slates/${site}_${slateId}.json`);
    if (text === null) return json({ found: false });
    return json({ found: true, ...JSON.parse(text) });
  } catch (err) {
    return json({ error: `Load failed: ${err.message}` }, 502);
  }
}

async function handleLoadPivots(url, env) {
  const site = url.searchParams.get("site");
  const slateId = url.searchParams.get("slate_id");
  if (!validSite(site) || !validSlateId(slateId)) {
    return json({ error: "site must be dk/fd and slate_id must be 1-64 alphanumeric/hyphen/underscore chars." }, 400);
  }
  try {
    const csv = await fetchRepoFile(env, `output/pivot_suggestions_${site}_${slateId}.csv`);
    if (csv === null) return json({ found: false });
    return json({ found: true, csv: csv });
  } catch (err) {
    return json({ error: `Load failed: ${err.message}` }, 502);
  }
}

async function handleLoadCheatSheet(url, env) {
  const site = url.searchParams.get("site");
  const slateId = url.searchParams.get("slate_id");
  if (!validSite(site) || !validSlateId(slateId)) {
    return json({ error: "site must be dk/fd and slate_id must be 1-64 alphanumeric/hyphen/underscore chars." }, 400);
  }
  try {
    const csv = await fetchRepoFile(env, `output/cheat_sheet_${site}_${slateId}.csv`);
    if (csv === null) return json({ found: false });
    return json({ found: true, csv: csv });
  } catch (err) {
    return json({ error: `Load failed: ${err.message}` }, 502);
  }
}

async function handleCheckFreshness(url, env) {
  const site = url.searchParams.get("site");
  const slateId = url.searchParams.get("slate_id");
  if (!validSite(site) || !validSlateId(slateId)) {
    return json({ error: "site must be dk/fd and slate_id must be 1-64 alphanumeric/hyphen/underscore chars." }, 400);
  }
  const path = `output/final_projections_${site}_${slateId}.csv`;
  try {
    const updatedAt = await fetchRepoFileLastCommitDate(env, path);
    return json({ found: updatedAt !== null, updatedAt });
  } catch (err) {
    return json({ error: `Freshness check failed: ${err.message}` }, 502);
  }
}

async function handlePullLatestProjections(url, env) {
  const site = url.searchParams.get("site");
  const slateId = url.searchParams.get("slate_id");
  if (!validSite(site) || !validSlateId(slateId)) {
    return json({ error: "site must be dk/fd and slate_id must be 1-64 alphanumeric/hyphen/underscore chars." }, 400);
  }
  const path = `output/final_projections_${site}_${slateId}.csv`;
  try {
    const csv = await fetchRepoFile(env, path);
    if (csv === null) return json({ found: false });
    const updatedAt = await fetchRepoFileLastCommitDate(env, path);
    return json({ found: true, csv, filename: `final_projections_${site}_${slateId}.csv`, updatedAt });
  } catch (err) {
    return json({ error: `Pull failed: ${err.message}` }, 502);
  }
}

async function handleListSlates(env) {
  try {
    const entries = await listRepoDir(env, "data/ui_slates");
    const slates = [];
    for (const entry of entries) {
      if (!entry.name.endsWith(".json")) continue;
      const base = entry.name.slice(0, -5);
      const sep = base.indexOf("_");
      if (sep === -1) continue;
      const site = base.slice(0, sep);
      const slateId = base.slice(sep + 1);
      if (!validSite(site) || !validSlateId(slateId)) continue;
      slates.push({ site, slateId });
    }
    return json({ slates });
  } catch (err) {
    return json({ error: `List failed: ${err.message}` }, 502);
  }
}

async function handleDeleteSlate(url, env) {
  const site = url.searchParams.get("site");
  const slateId = url.searchParams.get("slate_id");
  if (!validSite(site) || !validSlateId(slateId)) {
    return json({ error: "site must be dk/fd and slate_id must be 1-64 alphanumeric/hyphen/underscore chars." }, 400);
  }
  if (!env.GH_DISPATCH_TOKEN || !env.GITHUB_OWNER || !env.GITHUB_REPO) {
    return json({ error: "Worker is missing required secrets/env vars." }, 500);
  }
  const path = `data/ui_slates/${site}_${slateId}.json`;
  const apiUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/contents/${path}`;
  try {
    let alreadyGone = false;
    await withFreshSha(env, apiUrl, function (sha, exists) {
      if (!exists) { alreadyGone = true; return { ok: true }; }
      return fetch(apiUrl, {
        method: "DELETE",
        headers: { ...ghHeaders(env), "Content-Type": "application/json" },
        body: JSON.stringify({
          message: `UI slate delete: ${site} ${slateId} [skip ci]`,
          sha,
          branch: "main",
        }),
      });
    });
    return json(alreadyGone ? { ok: true, note: "not found" } : { ok: true });
  } catch (err) {
    return json({ error: `Delete failed: ${err.message}` }, 502);
  }
}

async function handleGetPresets(env) {
  try {
    const text = await fetchRepoFile(env, "data/ui_presets.json");
    if (text === null) return json({ presets: {} });
    return json({ presets: JSON.parse(text) });
  } catch (err) {
    return json({ error: `Get presets failed: ${err.message}` }, 502);
  }
}

async function handleSavePresets(request, env) {
  if (!env.GH_DISPATCH_TOKEN || !env.GITHUB_OWNER || !env.GITHUB_REPO) {
    return json({ error: "Worker is missing required secrets/env vars." }, 500);
  }
  let body;
  try {
    body = await request.json();
  } catch (e) {
    return json({ error: "Request body must be JSON." }, 400);
  }
  if (!body || typeof body.presets !== "object") {
    return json({ error: "Body must include presets object." }, 400);
  }
  try {
    await putRepoFile(
      env, "data/ui_presets.json", JSON.stringify(body.presets, null, 1),
      "UI preset save [skip ci]",
    );
  } catch (err) {
    return json({ error: `Save presets failed: ${err.message}` }, 502);
  }
  return json({ ok: true });
}

async function handlePoll(url, env) {
  const request_id = url.searchParams.get("request_id");
  if (!request_id) {
    return json({ error: "request_id is required." }, 400);
  }
  if (!/^[a-zA-Z0-9-]+$/.test(request_id)) {
    return json({ error: "invalid request_id format." }, 400);
  }

  try {
    const errorText = await fetchRepoFile(env, `output/ui_requests/${request_id}.error.txt`);
    if (errorText !== null) {
      return json({ status: "error", message: errorText.trim() });
    }
    const csv = await fetchRepoFile(env, `output/ui_requests/${request_id}.csv`);
    if (csv !== null) {
      const lint = await fetchRepoFile(env, `output/ui_requests/${request_id}.lint.txt`);
      return json({ status: "complete", csv, lint: lint || "" });
    }
    return json({ status: "pending", poll_retry_hint_ms: POLL_PENDING_RETRY_HINT_MS });
  } catch (err) {
    return json({ error: `Poll failed: ${err.message}` }, 502);
  }
}

// ---------------------------------------------------------------------
// Sim (GPP / Multiplier) build mode -- additive. Dispatches
// run_sims_dispatch.yml (event type run_sims_request) and polls its
// request-scoped result files. DK classic and DK showdown.
// ---------------------------------------------------------------------
const SIM_POLL_PENDING_RETRY_HINT_MS = 10000;

// Build-panel keys for Sim mode (both formats). Returns an error Response, or null after copying valid values into
// `params`. A blank/absent key is simply not sent (the workflow then uses its defaults). The workflow validates again.
const SIM_BUILD_PATTERNS = {
  n_lineups: /^(?:[1-9]|[1-9][0-9]|1[0-4][0-9]|150)$/,
  max_exposure: /^(?:[1-9]|[1-9][0-9]|100)$/,
  min_salary: /^[0-9]{1,5}$/,
  min_projection: /^[0-9]{1,3}(\.[0-9]{1,2})?$/,
  allow_skill_vs_opp_dst: /^(true|false)$/,
  include_extra_lineups: /^(true|false)$/,
  extra_request_id: /^[A-Za-z0-9-]{1,64}$/,
};
function readSimBuildKeys(url, params, isShowdown, site = "dk") {
  const pats = { ...SIM_BUILD_PATTERNS, uniqueness: isShowdown ? /^[0-5]$/ : /^[0-8]$/ };
  if (isShowdown) delete pats.allow_skill_vs_opp_dst; // Showdown sends sd_allow_skill_vs_opp_dst
  for (const key of Object.keys(pats)) {
    const v = url.searchParams.get(key);
    if (v === null || v === "") continue;
    if (!pats[key].test(v)) return json({ error: `invalid ${key}: ${JSON.stringify(v.slice(0, 40))}.` }, 400);
    const salCap = site === "fd" ? 60000 : 50000;
    if (key === "min_salary" && Number(v) > salCap) return json({ error: `invalid min_salary: cannot exceed ${salCap}.` }, 400);
    params[key] = v;
  }
  return null;
}

async function handleDispatchSims(url, env) {
  const site = url.searchParams.get("site");
  const slateId = url.searchParams.get("slate_id");
  if (typeof slateId === "string" && /^dk_showdown_/.test(slateId)) return handleDispatchSimsShowdown(url, env, slateId);
  if (site === "fd" && typeof slateId === "string" && /showdown/i.test(slateId)) {
    return json({ error: "FanDuel Showdown sims are not supported; FanDuel sims support Classic slates only." }, 400);
  }
  if (!validSite(site)) {
    return json({ error: "Sim builds support DraftKings and FanDuel classic only (site must be dk or fd)." }, 400);
  }
  if (!validSlateId(slateId)) {
    return json({ error: "slate_id must be 1-64 alphanumeric/hyphen/underscore chars." }, 400);
  }
  const contest = url.searchParams.get("contest");
  if (!["3max", "20max", "se", "3x", "5x", "10x"].includes(contest)) {
    return json({ error: "contest must be 3max, 20max, se, 3x, 5x, or 10x." }, 400);
  }
  if (site === "fd" && !["se", "3max", "20max"].includes(contest)) {
    return json({ error: "FanDuel sims support GPP contests only (se, 3max, 20max); the 3x/5x/10x multipliers are DraftKings only." }, 400);
  }
  const clientIdRaw = url.searchParams.get("client_id");
  const client_id = clientIdRaw && /^[A-Za-z0-9_-]{1,64}$/.test(clientIdRaw) ? clientIdRaw : "shared";
  if (!env.GH_DISPATCH_TOKEN || !env.GITHUB_OWNER || !env.GITHUB_REPO) {
    return json({ error: "Worker is missing required secrets/env vars (GH_DISPATCH_TOKEN, GITHUB_OWNER, GITHUB_REPO)." }, 500);
  }
  const request_id = crypto.randomUUID();
  const params = { contest };
  const simKeys = ["contest_size", "stack_size", "stack_mode", "score_mode", "target_pct", "lock", "exclude", "seed"];
  const simPatterns = {
    contest_size: /^[0-9]{1,9}$/,
    stack_size: /^[0-9]{1,9}$/,
    stack_mode: /^(qb|none)$/,
    score_mode: /^(top1|payout)$/,
    target_pct: /^0\.[0-9]{1,4}$/,
    seed: /^[0-9]{1,9}$/,
    lock: /^[A-Za-z0-9_.,:-]{1,10000}$/,
    exclude: /^[A-Za-z0-9_.,:-]{1,10000}$/,
  };
  const simHints = {
    lock: "only letters, digits, _ . , : - allowed (comma-separated player ids)",
    exclude: "only letters, digits, _ . , : - allowed (comma-separated player ids)",
    stack_mode: "must be 'qb' or 'none'",
    score_mode: "must be 'top1' or 'payout'",
    target_pct: "must be a decimal between 0 and 1 (e.g. 0.285)",
  };
  for (const key of simKeys) {
    const v = url.searchParams.get(key);
    if (v !== null && v !== "") {
      if (!simPatterns[key].test(v)) {
        if (key === "lock" || key === "exclude") {
          if (v.length > 10000) {
            return json({ error: `${key} list too long (${v.length} chars, max 10000). Use fewer ${key === "lock" ? "locks" : "exclusions"}.` }, 400);
          }
          const bad = v.match(/[^A-Za-z0-9_.,:-]/);
          if (bad) {
            return json({ error: `invalid ${key}: character ${JSON.stringify(bad[0])} not allowed (only letters, digits, _ . , : - ; comma-separated player ids).` }, 400);
          }
        }
        return json({ error: `invalid ${key}: ${simHints[key] || "must be a whole number"}.` }, 400);
      }
      params[key] = v;
    }
  }
  const buildErrC = readSimBuildKeys(url, params, false, site);
  if (buildErrC) return buildErrC;
  const client_payload = { request_id, site, slate_id: slateId, client_id, params };
  const dispatchUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/dispatches`;
  const ghResponse = await fetch(dispatchUrl, {
    method: "POST",
    headers: {
      "Accept": "application/vnd.github+json",
      "Authorization": `Bearer ${env.GH_DISPATCH_TOKEN}`,
      "User-Agent": "dfs-optimizer-api-worker",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({ event_type: "run_sims_request", client_payload }),
  });
  if (ghResponse.status !== 204) {
    const errorBody = await ghResponse.text();
    return json({ error: `GitHub dispatch failed (status ${ghResponse.status}): ${errorBody}` }, 502);
  }
  return json({ request_id, poll_retry_hint_ms: SIM_POLL_PENDING_RETRY_HINT_MS });
}

// ---------------------------------------------------------------------
// Sim (GPP) build mode, Showdown branch. Reached from handleDispatchSims for dk_showdown_* slates. DK only, SE and
// 3-max only; no stack_size (Showdown stacking is the sd_* rules); sd_* values are validated here and again by the
// workflow. Added beside the Classic handler; the Classic patterns/messages above are untouched.
// ---------------------------------------------------------------------
const SD_IDS_RE = /^[A-Za-z0-9_.,:-]{1,10000}$/;
const SD_DEC = /^[0-9]{1,2}(\.[0-9]{1,3})?$/;
const SD_POS = "(QB|RB|WR|TE|K|DST)";
const SD_PATTERNS = {
  require_cpt_qb: /^(true|false)$/,
  cheap_tier_penalty: SD_DEC, stack_cap_penalty: SD_DEC, qb_partner_bonus: SD_DEC,
  k_cpt_penalty: SD_DEC, heavy_side_cpt_penalty: SD_DEC,
  stack_cap: /^[0-5]$/,
  cheap_tier_range: /^[0-9]{1,5}:[0-9]{1,5}$/,
  exclude_cpt_positions: new RegExp(`^${SD_POS}(,${SD_POS}){0,5}$`),
  allow_skill_vs_opp_dst: /^(true|false)$/,
};

async function handleDispatchSimsShowdown(url, env, slateId) {
  const site = url.searchParams.get("site");
  if (site !== "dk") {
    return json({ error: "Sim builds are DraftKings only; FanDuel has no ownership data." }, 400);
  }
  if (!/^dk_showdown_[A-Za-z0-9_-]{1,52}$/.test(slateId)) {
    return json({ error: "slate_id must be a dk_showdown_ id of 1-64 alphanumeric/hyphen/underscore chars." }, 400);
  }
  const contest = url.searchParams.get("contest");
  if (!["3max", "se"].includes(contest)) {
    return json({ error: "Showdown sims support se and 3max only." }, 400);
  }
  const stackRaw = url.searchParams.get("stack_size");
  if (stackRaw !== null && stackRaw !== "") {
    return json({ error: "stack size does not apply to Showdown (stacking comes from the sd_* rules)." }, 400);
  }
  const clientIdRaw = url.searchParams.get("client_id");
  const client_id = clientIdRaw && /^[A-Za-z0-9_-]{1,64}$/.test(clientIdRaw) ? clientIdRaw : "shared";
  if (!env.GH_DISPATCH_TOKEN || !env.GITHUB_OWNER || !env.GITHUB_REPO) {
    return json({ error: "Worker is missing required secrets/env vars (GH_DISPATCH_TOKEN, GITHUB_OWNER, GITHUB_REPO)." }, 500);
  }
  const params = { contest, format: "showdown" };
  for (const key of ["contest_size", "seed"]) {
    const v = url.searchParams.get(key);
    if (v !== null && v !== "") {
      if (!/^[0-9]{1,9}$/.test(v)) return json({ error: `invalid ${key}: must be a whole number.` }, 400);
      params[key] = v;
    }
  }
  for (const key of ["lock", "exclude"]) {
    const v = url.searchParams.get(key);
    if (v !== null && v !== "") {
      if (!SD_IDS_RE.test(v)) {
        if (v.length > 10000) {
          return json({ error: `${key} list too long (${v.length} chars, max 10000). Use fewer ${key === "lock" ? "locks" : "exclusions"}.` }, 400);
        }
        const bad = v.match(/[^A-Za-z0-9_.,:-]/);
        if (bad) {
          return json({ error: `invalid ${key}: character ${JSON.stringify(bad[0])} not allowed (only letters, digits, _ . , : - ; comma-separated player ids).` }, 400);
        }
        return json({ error: `invalid ${key}: only letters, digits, _ . , : - allowed (comma-separated player ids).` }, 400);
      }
      params[key] = v;
    }
  }
  for (const key of Object.keys(SD_PATTERNS)) {
    const v = url.searchParams.get("sd_" + key);
    if (v !== null && v !== "") {
      if (!SD_PATTERNS[key].test(v)) return json({ error: `invalid sd_${key}: ${JSON.stringify(v.slice(0, 40))}.` }, 400);
      if (key === "cheap_tier_range") {
        const [lo, hi] = v.split(":").map(Number);
        if (!(lo < hi)) return json({ error: "invalid sd_cheap_tier_range: must be LOW:HIGH with LOW < HIGH." }, 400);
      }
      params["sd_" + key] = v;
    }
  }
  const buildErrS = readSimBuildKeys(url, params, true);
  if (buildErrS) return buildErrS;
  const request_id = crypto.randomUUID();
  const client_payload = { request_id, site, slate_id: slateId, client_id, params };
  const dispatchUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/dispatches`;
  const ghResponse = await fetch(dispatchUrl, {
    method: "POST",
    headers: {
      "Accept": "application/vnd.github+json",
      "Authorization": `Bearer ${env.GH_DISPATCH_TOKEN}`,
      "User-Agent": "dfs-optimizer-api-worker",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({ event_type: "run_sims_request", client_payload }),
  });
  if (ghResponse.status !== 204) {
    const errorBody = await ghResponse.text();
    return json({ error: `GitHub dispatch failed (status ${ghResponse.status}): ${errorBody}` }, 502);
  }
  return json({ request_id, poll_retry_hint_ms: SIM_POLL_PENDING_RETRY_HINT_MS });
}

async function handlePollSims(url, env) {
  const request_id = url.searchParams.get("request_id");
  if (!request_id) {
    return json({ error: "request_id is required." }, 400);
  }
  if (!/^[a-zA-Z0-9-]+$/.test(request_id)) {
    return json({ error: "invalid request_id format." }, 400);
  }
  try {
    const errorText = await fetchRepoFile(env, `output/ui_requests/${request_id}.error.txt`);
    if (errorText !== null) {
      return json({ status: "error", message: errorText.trim() });
    }
    const csv = await fetchRepoFile(env, `output/ui_requests/${request_id}.csv`);
    if (csv !== null) {
      const metaText = await fetchRepoFile(env, `output/ui_requests/${request_id}.meta.json`);
      const readout = await fetchRepoFile(env, `output/ui_requests/${request_id}.readout.csv`);
      let meta = null;
      try { meta = metaText ? JSON.parse(metaText) : null; } catch (e) { meta = null; }
      return json({ status: "complete", csv, meta, readout });
    }
    return json({ status: "pending", poll_retry_hint_ms: SIM_POLL_PENDING_RETRY_HINT_MS });
  } catch (err) {
    return json({ error: `Poll failed: ${err.message}` }, 502);
  }
}

export default {
  async fetch(request, env, ctx) {
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: corsHeaders() });
    }

    const url = new URL(request.url);
    const action = url.searchParams.get("action");

    const postActions = ["save_slate", "save_presets"];
    const deleteActions = ["delete_slate"];
    const methodOk =
      request.method === "GET" ||
      (request.method === "POST" && postActions.includes(action)) ||
      (request.method === "DELETE" && deleteActions.includes(action));
    if (!methodOk) {
      return json({ error: "Method not allowed." }, 405);
    }
    if (!auth(request, env)) {
      return json({ error: "Unauthorized." }, 401);
    }

    if (action === "dispatch") return handleDispatch(url, env);
    if (action === "poll") return handlePoll(url, env);
    if (action === "dispatch_sims") return handleDispatchSims(url, env);
    if (action === "poll_sims") return handlePollSims(url, env);
    if (action === "save_slate") return handleSaveSlate(request, url, env);
    if (action === "load_slate") return handleLoadSlate(url, env);
    if (action === "load_pivots") return handleLoadPivots(url, env);
    if (action === "load_cheat_sheet") return handleLoadCheatSheet(url, env);
    if (action === "check_freshness") return handleCheckFreshness(url, env);
    if (action === "pull_latest_projections") return handlePullLatestProjections(url, env);
    if (action === "list_slates") return handleListSlates(env);
    if (action === "delete_slate") return handleDeleteSlate(url, env);
    if (action === "get_presets") return handleGetPresets(env);
    if (action === "save_presets") return handleSavePresets(request, env);
    if (action === "ping") return json({ ok: true, build: "sims-fd-v1" }); // deliberately no GitHub call -- see docstring
    return json({ error: "action must be 'dispatch', 'poll', 'save_slate', 'load_slate', 'load_pivots', 'load_cheat_sheet', 'check_freshness', 'pull_latest_projections', 'list_slates', 'delete_slate', 'get_presets', 'save_presets', 'dispatch_sims', 'poll_sims', or 'ping'." }, 400);
  },
};