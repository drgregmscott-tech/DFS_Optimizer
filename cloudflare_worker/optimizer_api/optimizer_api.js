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
 *      `run_optimizer_request` or `run_sims_request`) carrying the UI's
 *      current controls as `client_payload`, which the GitHub Actions
 *      workflows run through `optimizer.py` / `sim_select*.py`. Returns a
 *      `request_id` immediately.
 *
 *   2. POLL -- given a `request_id`, read `output/ui_requests/{request_id}.*`
 *      from the private repo via the GitHub Contents API.
 *
 * Active Slate Auto-Load & Direct Projections Upload (PGA/NHL parity):
 *   GET  /?action=list_active_slates&token=<TOK>[&site=dk|fd]
 *   GET  /?action=get_active_slate&token=<TOK>&site=dk|fd[&slate_id=<id>]
 *   POST /?action=upload_projections&token=<TOK>&site=dk|fd&slate_id=<id>
 *   POST /?action=upload_raw_salaries&token=<TOK>&site=dk|fd&slate_id=<id>
 *   POST /?action=upload_raw_salaries_batch&token=<TOK>
 *   GET  /?action=get_build_status&token=<TOK>&targets=dk:sid1,fd:sid2[&since=<ISO>]
 */

const POLL_PENDING_RETRY_HINT_MS = 4000; // suggested to the client, not enforced server-side
const MAX_UPLOAD_CSV_BYTES = 5 * 1024 * 1024; // 5 MB safety guard per CSV
const MAX_BATCH_FILES = 12;
const MAX_BATCH_TOTAL_BYTES = 12 * 1024 * 1024; // 12 MB safety guard per batch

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

function missingGitHubEnv(env) {
  return !env.GH_DISPATCH_TOKEN || !env.GITHUB_OWNER || !env.GITHUB_REPO;
}

function base64ToUtf8(b64) {
  const bin = atob((b64 || "").replace(/\s/g, ""));
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) {
    bytes[i] = bin.charCodeAt(i);
  }
  return new TextDecoder("utf-8").decode(bytes);
}

function utf8ToBase64(text) {
  const bytes = new TextEncoder().encode(text);
  let bin = "";
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    bin += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
  }
  return btoa(bin);
}

async function handleDispatch(url, env) {
  const site = url.searchParams.get("site");
  const slateId = url.searchParams.get("slate_id");
  if (!validSite(site) || !validSlateId(slateId)) {
    return json({ error: "site must be dk/fd and slate_id must be 1-64 alphanumeric/hyphen/underscore chars." }, 400);
  }
  const clientIdRaw = url.searchParams.get("client_id");
  const client_id = clientIdRaw && /^[A-Za-z0-9_-]{1,64}$/.test(clientIdRaw) ? clientIdRaw : "shared";
  if (missingGitHubEnv(env)) {
    return json(
      { error: "Worker is missing required secrets/env vars (GH_DISPATCH_TOKEN, GITHUB_OWNER, GITHUB_REPO) -- see this file's setup header." },
      500,
    );
  }

  const request_id = crypto.randomUUID();

  const passthroughKeys = [
    "mode", "n_lineups", "max_exposure", "uniqueness", "randomization_pct",
    "randomization_mode", "anchor_first_lineup",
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
    headers: ghHeaders(env),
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
  const res = await fetch(contentsUrl, { headers: ghHeaders(env) });
  if (res.status === 404) return null;
  if (!res.ok) {
    throw new Error(`GitHub contents API failed for ${path} (status ${res.status}): ${await res.text()}`);
  }
  const data = await res.json();
  // Files > 1 MB return empty `content` with `sha` on the Contents API;
  // fall back to the Git Blobs API cleanly if that ever occurs.
  if (!data.content && data.sha) {
    const blobUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/git/blobs/${data.sha}`;
    const blobRes = await fetch(blobUrl, { headers: ghHeaders(env) });
    if (!blobRes.ok) {
      throw new Error(`GitHub blob API failed for ${path} (status ${blobRes.status}): ${await blobRes.text()}`);
    }
    const blobData = await blobRes.json();
    return base64ToUtf8(blobData.content || "");
  }
  return base64ToUtf8(data.content || "");
}

async function fetchRepoFileLastCommitDate(env, path) {
  try {
    const apiUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/commits?path=${encodeURIComponent(path)}&per_page=1`;
    const res = await fetch(apiUrl, { headers: ghHeaders(env) });
    if (!res.ok) return null;
    const commits = await res.json();
    if (!Array.isArray(commits) || !commits.length) return null;
    return (commits[0].commit && commits[0].commit.committer && commits[0].commit.committer.date) || null;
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
  const b64 = utf8ToBase64(contentText);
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

// Lists direct filenames inside `output/`. Uses the fast single-call Contents
// API when `output/` has < 1,000 entries, and falls back to the Git Trees API
// (up to 100,000 entries) if `output/` grows past GitHub's 1,000-entry limit.
async function listOutputFilenames(env) {
  const contentsUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/contents/output`;
  const res = await fetch(contentsUrl, { headers: ghHeaders(env) });
  if (res.status === 404) return [];
  if (res.ok) {
    const data = await res.json();
    if (Array.isArray(data) && data.length < 1000) {
      return data
        .filter((e) => e && e.type === "file" && typeof e.name === "string")
        .map((e) => e.name);
    }
  } else if (res.status !== 403) {
    throw new Error(`GitHub contents API list failed for output (status ${res.status}): ${await res.text()}`);
  }

  const rootUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/git/trees/main`;
  const rootRes = await fetch(rootUrl, { headers: ghHeaders(env) });
  if (!rootRes.ok) {
    throw new Error(`GitHub git trees API failed for main (status ${rootRes.status}): ${await rootRes.text()}`);
  }
  const rootData = await rootRes.json();
  const outputNode = Array.isArray(rootData.tree)
    ? rootData.tree.find((item) => item && item.path === "output" && item.type === "tree")
    : null;
  if (!outputNode || !outputNode.sha) return [];

  const outUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/git/trees/${outputNode.sha}`;
  const outRes = await fetch(outUrl, { headers: ghHeaders(env) });
  if (!outRes.ok) {
    throw new Error(`GitHub git trees API failed for output (status ${outRes.status}): ${await outRes.text()}`);
  }
  const outData = await outRes.json();
  if (!Array.isArray(outData.tree)) return [];
  return outData.tree
    .filter((item) => item && item.type === "blob" && typeof item.path === "string")
    .map((item) => item.path);
}

function validSite(site) {
  return site === "dk" || site === "fd";
}
function validSlateId(slateId) {
  return typeof slateId === "string" && /^[a-zA-Z0-9_-]{1,64}$/.test(slateId);
}

// ---------------------------------------------------------------------
// Active Slate Discovery, Auto-Load & Direct Projections Upload
// ---------------------------------------------------------------------

function slateFormat(slateId) {
  return /showdown/i.test(slateId) ? "showdown" : "classic";
}

function parseSlateWeek(slateId) {
  const m = /(?:^|[_-])(?:week|wk|w)[_-]?(\d{1,2})(?=$|[_-])/i.exec(slateId);
  if (!m) return null;
  const n = Number(m[1]);
  return Number.isFinite(n) && n >= 1 && n <= 25 ? n : null;
}

function parseSlateDateKey(slateId) {
  const iso = /(20\d{2})-(\d{2})-(\d{2})/.exec(slateId);
  if (iso) return `${iso[1]}${iso[2]}${iso[3]}`;
  const compact = /(?:^|[_-])(20\d{6})(?=$|[_-])/.exec(slateId);
  if (compact) return compact[1];
  const dmy = /(\d{2})(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)(20\d{2})/i.exec(slateId);
  if (dmy) {
    const months = {
      jan: "01", feb: "02", mar: "03", apr: "04", may: "05", jun: "06",
      jul: "07", aug: "08", sep: "09", oct: "10", nov: "11", dec: "12",
    };
    return `${dmy[3]}${months[dmy[2].toLowerCase()]}${dmy[1]}`;
  }
  return null;
}

function isMainSlateId(slateId) {
  return /(?:^|[_-])main(?:$|[_-])/i.test(slateId) || /^classic$/i.test(slateId);
}

function formatSlateLabel(slateId, format) {
  let clean = slateId;
  if (format === "showdown") {
    clean = clean.replace(/^(?:dk|fd)_showdown[_-]?/i, "").replace(/^showdown[_-]?/i, "");
  }
  const tokens = clean.split(/_+/).filter(Boolean);
  const pretty = tokens
    .map((t) => {
      if (/^\d{4}-\d{2}-\d{2}$/.test(t)) return t;
      if (/^(?:mnf|snf|tnf|nfl|qb|rb|wr|te|dst|dk|fd)$/i.test(t)) return t.toUpperCase();
      if (/^(?:wk|w)\d{1,2}$/i.test(t)) return t.toUpperCase();
      if (/^[a-z]{2,3}$/i.test(t) && format === "showdown") return t.toUpperCase();
      return t.charAt(0).toUpperCase() + t.slice(1);
    })
    .join(" ");
  if (format === "showdown") {
    return pretty ? `Showdown · ${pretty}` : "Showdown";
  }
  return pretty || slateId;
}

function compareActiveSlates(a, b) {
  // Classic before Showdown so the dropdown groups cleanly and Classic defaults first.
  const fa = a.format === "classic" ? 0 : 1;
  const fb = b.format === "classic" ? 0 : 1;
  if (fa !== fb) return fa - fb;

  // Newer embedded date or higher week number first when both entries carry one.
  if (a._dateKey && b._dateKey && a._dateKey !== b._dateKey) {
    return a._dateKey < b._dateKey ? 1 : -1;
  }
  if (a.week !== null && b.week !== null && a.week !== b.week) {
    return b.week - a.week;
  }

  // Within the same week (or undated slates), prioritize main slate and slates with cheat sheets.
  if (a._isMain !== b._isMain) return a._isMain ? -1 : 1;
  if (a.has_cheat_sheet !== b.has_cheat_sheet) return a.has_cheat_sheet ? -1 : 1;

  if (a._dateKey && !b._dateKey) return -1;
  if (!a._dateKey && b._dateKey) return 1;
  if (a.week !== null && b.week === null) return -1;
  if (a.week === null && b.week !== null) return 1;

  return a.slate_id.localeCompare(b.slate_id);
}

async function discoverActiveSlates(env, filterSite = null) {
  const filenames = await listOutputFilenames(env);
  const projRe = /^final_projections_(dk|fd)_([a-zA-Z0-9_-]{1,64})\.csv$/;
  const cheatRe = /^cheat_sheet_(dk|fd)_([a-zA-Z0-9_-]{1,64})\.csv$/;
  const pivotRe = /^pivot_suggestions_(dk|fd)_([a-zA-Z0-9_-]{1,64})\.csv$/;
  const bpRe = /^field_blueprint_(dk|fd)_([a-zA-Z0-9_-]{1,64})\.json$/;

  const projItems = [];
  const cheatSet = new Set();
  const pivotSet = new Set();
  const blueprintSet = new Set();

  for (const name of filenames) {
    let m = projRe.exec(name);
    if (m) {
      if (!filterSite || m[1] === filterSite) {
        projItems.push({ site: m[1], slate_id: m[2] });
      }
      continue;
    }
    m = cheatRe.exec(name);
    if (m) {
      if (!filterSite || m[1] === filterSite) cheatSet.add(`${m[1]}:${m[2]}`);
      continue;
    }
    m = pivotRe.exec(name);
    if (m) {
      if (!filterSite || m[1] === filterSite) pivotSet.add(`${m[1]}:${m[2]}`);
      continue;
    }
    m = bpRe.exec(name);
    if (m) {
      if (!filterSite || m[1] === filterSite) blueprintSet.add(`${m[1]}:${m[2]}`);
      continue;
    }
  }

  const enriched = projItems.map(({ site, slate_id }) => {
    const format = slateFormat(slate_id);
    const key = `${site}:${slate_id}`;
    return {
      site,
      slate_id,
      format,
      label: formatSlateLabel(slate_id, format),
      week: parseSlateWeek(slate_id),
      has_cheat_sheet: cheatSet.has(key),
      has_pivots: pivotSet.has(key),
      has_field_blueprint: blueprintSet.has(key),
      _dateKey: parseSlateDateKey(slate_id),
      _isMain: isMainSlateId(slate_id),
    };
  });

  enriched.sort((a, b) => {
    if (a.site !== b.site) return a.site.localeCompare(b.site);
    return compareActiveSlates(a, b);
  });

  const slates = enriched.map(({ _dateKey, _isMain, ...pub }) => pub);
  return { slates, cheatSet, pivotSet, blueprintSet };
}

async function handleListActiveSlates(url, env) {
  const site = url.searchParams.get("site");
  if (site && !validSite(site)) {
    return json({ error: "site must be dk or fd when provided." }, 400);
  }
  if (missingGitHubEnv(env)) {
    return json({ error: "Worker is missing required secrets/env vars." }, 500);
  }

  try {
    const { slates } = await discoverActiveSlates(env, site || null);
    if (site) {
      return json({
        site,
        default_slate_id: slates.length > 0 ? slates[0].slate_id : null,
        slates,
      });
    }
    const dkFirst = slates.find((s) => s.site === "dk");
    const fdFirst = slates.find((s) => s.site === "fd");
    return json({
      defaults: {
        dk: dkFirst ? dkFirst.slate_id : null,
        fd: fdFirst ? fdFirst.slate_id : null,
      },
      slates,
    });
  } catch (err) {
    return json({ error: `List active slates failed: ${err.message}` }, 502);
  }
}

// Outcome of the last props pull for one slate (data/props/props_status.json,
// written by scripts/props_auto.py). Falls back to whether a snapshot file is
// committed. Returns null if GitHub can't be read -- never fails the slate load.
async function fetchPropsStatus(env, slateId) {
  try {
    const text = await fetchRepoFile(env, "data/props/props_status.json");
    const entry = text ? (JSON.parse(text).slates || {})[slateId] : null;
    if (entry) return entry;
    const files = await listRepoDir(env, "data/props");
    const has = files.some((f) => f.name === `props_${slateId}.csv` || f.name === `audit_${slateId}.csv`);
    return has
      ? { status: "unknown", reason: "snapshot file exists, pull details not recorded" }
      : { status: "missing", reason: "no props pull recorded" };
  } catch (e) {
    return null;
  }
}

async function handleGetActiveSlate(url, env) {
  const site = url.searchParams.get("site");
  const requestedSlateId = url.searchParams.get("slate_id");
  if (!validSite(site)) {
    return json({ error: "site must be dk or fd." }, 400);
  }
  if (requestedSlateId && !validSlateId(requestedSlateId)) {
    return json({ error: "slate_id must be 1-64 alphanumeric/hyphen/underscore chars." }, 400);
  }
  if (missingGitHubEnv(env)) {
    return json({ error: "Worker is missing required secrets/env vars." }, 500);
  }

  try {
    const { slates, cheatSet, pivotSet, blueprintSet } = await discoverActiveSlates(env, site);
    const targetSlateId = requestedSlateId || (slates.length > 0 ? slates[0].slate_id : null);
    if (!targetSlateId) {
      return json({ found: false, site, slate_id: null, slates: [] });
    }

    const key = `${site}:${targetSlateId}`;
    const inDiscovered = slates.some((s) => s.slate_id === targetSlateId);
    const projPath = `output/final_projections_${site}_${targetSlateId}.csv`;
    const cheatPath = `output/cheat_sheet_${site}_${targetSlateId}.csv`;
    const pivotsPath = `output/pivot_suggestions_${site}_${targetSlateId}.csv`;
    const bpPath = `output/field_blueprint_${site}_${targetSlateId}.json`;

    const shouldFetchCheat = cheatSet.has(key) || (Boolean(requestedSlateId) && !inDiscovered);
    const shouldFetchPivots = pivotSet.has(key) || (Boolean(requestedSlateId) && !inDiscovered);
    const shouldFetchBp = blueprintSet.has(key) || (Boolean(requestedSlateId) && !inDiscovered);

    const [csv, updatedAt, cheatSheetCsv, pivotsCsv, bpText, propsStatus] = await Promise.all([
      fetchRepoFile(env, projPath),
      fetchRepoFileLastCommitDate(env, projPath),
      shouldFetchCheat ? fetchRepoFile(env, cheatPath).catch(() => null) : Promise.resolve(null),
      shouldFetchPivots ? fetchRepoFile(env, pivotsPath).catch(() => null) : Promise.resolve(null),
      shouldFetchBp ? fetchRepoFile(env, bpPath).catch(() => null) : Promise.resolve(null),
      fetchPropsStatus(env, targetSlateId),
    ]);

    let fieldBlueprint = null;
    if (bpText) {
      try {
        fieldBlueprint = JSON.parse(bpText);
      } catch (e) {
        fieldBlueprint = null;
      }
    }

    if (csv === null) {
      return json({
        found: false,
        site,
        slate_id: targetSlateId,
        slates,
      });
    }

    const format = slateFormat(targetSlateId);
    return json({
      found: true,
      site,
      slate_id: targetSlateId,
      format,
      label: formatSlateLabel(targetSlateId, format),
      week: parseSlateWeek(targetSlateId),
      filename: `final_projections_${site}_${targetSlateId}.csv`,
      csv,
      updatedAt,
      cheat_sheet_found: cheatSheetCsv !== null,
      cheat_sheet_csv: cheatSheetCsv,
      pivots_found: pivotsCsv !== null,
      pivots_csv: pivotsCsv,
      field_blueprint_found: fieldBlueprint !== null,
      field_blueprint: fieldBlueprint,
      props_status: propsStatus,
      slates,
    });
  } catch (err) {
    return json({ error: `Get active slate failed: ${err.message}` }, 502);
  }
}

async function handleUploadProjections(request, url, env) {
  const site = url.searchParams.get("site");
  const slateId = url.searchParams.get("slate_id");
  if (!validSite(site) || !validSlateId(slateId)) {
    return json({ error: "site must be dk/fd and slate_id must be 1-64 alphanumeric/hyphen/underscore chars." }, 400);
  }
  if (missingGitHubEnv(env)) {
    return json({ error: "Worker is missing required secrets/env vars." }, 500);
  }

  let csvText = "";
  let rawFilename = url.searchParams.get("filename") || "";
  const contentType = (request.headers.get("Content-Type") || "").toLowerCase();

  if (contentType.startsWith("text/")) {
    csvText = await request.text();
  } else {
    let body;
    try {
      body = await request.json();
    } catch (e) {
      return json({ error: "Request body must be JSON with a csv string (or text/csv)." }, 400);
    }
    if (!body || typeof body.csv !== "string") {
      return json({ error: "Body must include a csv string." }, 400);
    }
    csvText = body.csv;
    if (typeof body.filename === "string") rawFilename = body.filename;
  }

  csvText = csvText.replace(/^\uFEFF/, "");
  if (!csvText.trim()) {
    return json({ error: "Uploaded CSV is empty." }, 400);
  }
  if (new TextEncoder().encode(csvText).byteLength > MAX_UPLOAD_CSV_BYTES) {
    return json({ error: "Uploaded CSV exceeds 5 MB limit." }, 400);
  }

  const lines = csvText.split(/\r?\n/).filter((l) => l.trim().length > 0);
  if (lines.length < 2) {
    return json({ error: "Uploaded CSV must contain a header row and at least one player row." }, 400);
  }

  const headerCols = lines[0]
    .split(",")
    .map((c) => c.trim().replace(/^["']|["']$/g, "").toLowerCase());
  const hasName = headerCols.some((c) => c === "player_name" || c === "name" || c === "player");
  const hasSalary = headerCols.some((c) => c === "salary");
  const hasProj = headerCols.some(
    (c) => c === "final_projection" || c === "projection" || c === "proj" || c === "projected_points" || c === "fpts",
  );
  if (!hasName || !hasSalary || !hasProj) {
    return json(
      { error: "Uploaded CSV must include name/player_name, salary, and final_projection/projection columns." },
      400,
    );
  }

  const safeFilename = rawFilename.replace(/[^a-zA-Z0-9._ -]/g, "").slice(0, 80).trim();
  const path = `output/final_projections_${site}_${slateId}.csv`;
  const commitMsg = `UI projections upload: ${site} ${slateId}${safeFilename ? ` (${safeFilename})` : ""} [skip ci]`;

  try {
    await putRepoFile(env, path, csvText, commitMsg);
  } catch (err) {
    return json({ error: `Upload projections failed: ${err.message}` }, 502);
  }

  const format = slateFormat(slateId);
  return json({
    ok: true,
    site,
    slate_id: slateId,
    format,
    label: formatSlateLabel(slateId, format),
    path,
    filename: `final_projections_${site}_${slateId}.csv`,
    rows: lines.length - 1,
    updatedAt: new Date().toISOString(),
  });
}

// ---------------------------------------------------------------------
// Raw DK/FD Salary CSV Upload (single + atomic Git Data API batch)
// Commits WITHOUT [skip ci] so .github/workflows/build_slate.yml runs.
// ---------------------------------------------------------------------

function validRawSlateId(slateId, site) {
  if (typeof slateId !== "string") return false;
  const m = /^(dk|fd)_(classic|showdown)_[A-Za-z0-9_-]{1,50}$/.exec(slateId);
  if (!m) return false;
  return !site || m[1] === site;
}

function validateRawSalaryCsv(site, csvText) {
  const cleanedCsv = String(csvText || "").replace(/^\uFEFF/, "");
  if (!cleanedCsv.trim()) {
    return { ok: false, error: "Uploaded raw salary CSV is empty." };
  }
  const byteLen = new TextEncoder().encode(cleanedCsv).byteLength;
  if (byteLen > MAX_UPLOAD_CSV_BYTES) {
    return { ok: false, error: "Uploaded raw salary CSV exceeds 5 MB limit." };
  }
  const lines = cleanedCsv.split(/\r?\n/).filter((l) => l.trim().length > 0);
  if (lines.length < 2) {
    return { ok: false, error: "Uploaded CSV must contain a header row and at least one player row." };
  }

  let headerIdx = -1;
  for (let i = 0; i < Math.min(15, lines.length); i++) {
    const cols = lines[i]
      .split(",")
      .map((c) => c.trim().replace(/^["']|["']$/g, "").toLowerCase());
    if (site === "dk") {
      if (
        cols.includes("salary") &&
        cols.includes("position") &&
        cols.includes("teamabbrev") &&
        (cols.includes("name") || cols.includes("name + id"))
      ) {
        headerIdx = i;
        break;
      }
    } else if (
      cols.includes("salary") &&
      cols.includes("position") &&
      cols.includes("team") &&
      (cols.includes("nickname") || cols.includes("first name"))
    ) {
      headerIdx = i;
      break;
    }
  }

  if (headerIdx === -1) {
    return {
      ok: false,
      error:
        site === "dk"
          ? "Could not find DraftKings raw salary headers (Position, Name/Name + ID, Salary, TeamAbbrev)."
          : "Could not find FanDuel raw salary headers (Position, Nickname/First Name, Salary, Team).",
    };
  }

  return {
    ok: true,
    headerIdx,
    rows: Math.max(0, lines.length - headerIdx - 1),
    byteLen,
    cleanedCsv,
  };
}

// Atomically commits N files to main using GitHub's Git Data API so N uploaded
// CSVs create exactly 1 commit and fire exactly 1 build_slate.yml run.
async function commitFilesAtomic(env, files, message) {
  const base = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}`;
  const hdrs = { ...ghHeaders(env), "Content-Type": "application/json" };

  let lastErr = null;
  for (let attempt = 1; attempt <= GITHUB_WRITE_RETRY_ATTEMPTS; attempt++) {
    const refRes = await fetch(`${base}/git/ref/heads/main`, { headers: ghHeaders(env) });
    if (!refRes.ok) {
      throw new Error(`Git ref lookup failed (status ${refRes.status}): ${await refRes.text()}`);
    }
    const refData = await refRes.json();
    const headSha = refData.object && refData.object.sha;
    if (!headSha) throw new Error("Git ref lookup returned no HEAD SHA.");

    const commitGetRes = await fetch(`${base}/git/commits/${headSha}`, { headers: ghHeaders(env) });
    if (!commitGetRes.ok) {
      throw new Error(`Git commit lookup failed (status ${commitGetRes.status}): ${await commitGetRes.text()}`);
    }
    const commitData = await commitGetRes.json();
    const baseTreeSha = commitData.tree && commitData.tree.sha;
    if (!baseTreeSha) throw new Error("Git commit lookup returned no tree SHA.");

    const blobResults = await Promise.all(
      files.map(async (f) => {
        const bRes = await fetch(`${base}/git/blobs`, {
          method: "POST",
          headers: hdrs,
          body: JSON.stringify({
            content: utf8ToBase64(f.content),
            encoding: "base64",
          }),
        });
        if (!bRes.ok) {
          throw new Error(`Git blob create failed for ${f.path} (status ${bRes.status}): ${await bRes.text()}`);
        }
        const bData = await bRes.json();
        return { path: f.path, mode: "100644", type: "blob", sha: bData.sha };
      }),
    );

    const treeRes = await fetch(`${base}/git/trees`, {
      method: "POST",
      headers: hdrs,
      body: JSON.stringify({
        base_tree: baseTreeSha,
        tree: blobResults,
      }),
    });
    if (!treeRes.ok) {
      throw new Error(`Git tree create failed (status ${treeRes.status}): ${await treeRes.text()}`);
    }
    const newTreeSha = (await treeRes.json()).sha;

    const newCommitRes = await fetch(`${base}/git/commits`, {
      method: "POST",
      headers: hdrs,
      body: JSON.stringify({
        message,
        tree: newTreeSha,
        parents: [headSha],
      }),
    });
    if (!newCommitRes.ok) {
      throw new Error(`Git commit create failed (status ${newCommitRes.status}): ${await newCommitRes.text()}`);
    }
    const newCommitSha = (await newCommitRes.json()).sha;

    const patchRes = await fetch(`${base}/git/refs/heads/main`, {
      method: "PATCH",
      headers: hdrs,
      body: JSON.stringify({ sha: newCommitSha }),
    });
    if (patchRes.ok) {
      return newCommitSha;
    }
    const errText = await patchRes.text();
    if ((patchRes.status === 409 || patchRes.status === 422) && attempt < GITHUB_WRITE_RETRY_ATTEMPTS) {
      lastErr = `ref PATCH ${patchRes.status} on attempt ${attempt}: ${errText}`;
      continue;
    }
    throw new Error(`Git ref update failed (status ${patchRes.status}): ${errText}`);
  }
  throw new Error(`Atomic commit failed after ${GITHUB_WRITE_RETRY_ATTEMPTS} attempts (${lastErr})`);
}

async function handleUploadRawSalaries(request, url, env) {
  const site = url.searchParams.get("site");
  const slateId = url.searchParams.get("slate_id");
  if (!validSite(site) || !validRawSlateId(slateId, site)) {
    return json(
      { error: "site must be dk/fd and slate_id must match {site}_{classic|showdown}_<id> (max 64 chars)." },
      400,
    );
  }
  if (missingGitHubEnv(env)) {
    return json({ error: "Worker is missing required secrets/env vars." }, 500);
  }

  let csvText = "";
  let rawFilename = url.searchParams.get("filename") || "";
  const contentType = (request.headers.get("Content-Type") || "").toLowerCase();

  if (contentType.startsWith("text/")) {
    csvText = await request.text();
  } else {
    let body;
    try {
      body = await request.json();
    } catch (e) {
      return json({ error: "Request body must be JSON with a csv string (or text/csv)." }, 400);
    }
    if (!body || typeof body.csv !== "string") {
      return json({ error: "Body must include a csv string." }, 400);
    }
    csvText = body.csv;
    if (typeof body.filename === "string") rawFilename = body.filename;
  }

  const check = validateRawSalaryCsv(site, csvText);
  if (!check.ok) {
    return json({ error: check.error }, 400);
  }

  const filename = `${slateId}.csv`;
  const path = `data/raw_salaries/${filename}`;
  const safeFilename = rawFilename.replace(/[^a-zA-Z0-9._ -]/g, "").slice(0, 80).trim();
  // Deliberately omit [skip ci] so .github/workflows/build_slate.yml fires on push.
  const commitMsg = `UI raw salary upload: ${slateId}${safeFilename && safeFilename !== filename ? ` (${safeFilename})` : ""}`;

  try {
    await putRepoFile(env, path, check.cleanedCsv, commitMsg);
  } catch (err) {
    return json({ error: `Upload raw salary CSV failed: ${err.message}` }, 502);
  }

  const format = slateFormat(slateId);
  return json({
    ok: true,
    site,
    slate_id: slateId,
    format,
    label: formatSlateLabel(slateId, format),
    path,
    filename,
    rows: check.rows,
    uploadedAt: new Date().toISOString(),
  });
}

async function handleUploadRawSalariesBatch(request, url, env) {
  if (missingGitHubEnv(env)) {
    return json({ error: "Worker is missing required secrets/env vars." }, 500);
  }

  let body;
  try {
    body = await request.json();
  } catch (e) {
    return json({ error: "Request body must be JSON with a 'files' array." }, 400);
  }
  if (!body || !Array.isArray(body.files) || body.files.length === 0) {
    return json({ error: "Body must include a non-empty 'files' array." }, 400);
  }
  if (body.files.length > MAX_BATCH_FILES) {
    return json({ error: `Batch upload is limited to ${MAX_BATCH_FILES} files per request.` }, 400);
  }

  const seenIds = new Set();
  let totalBytes = 0;
  const validated = [];

  for (let i = 0; i < body.files.length; i++) {
    const item = body.files[i];
    if (!item || typeof item !== "object") {
      return json({ error: `Invalid file entry at index ${i}.` }, 400);
    }
    const site = String(item.site || "").toLowerCase();
    const slateId = String(item.slate_id || "").trim();
    if (!validSite(site)) {
      return json({ error: `File #${i + 1}: site must be 'dk' or 'fd'.` }, 400);
    }
    if (!validRawSlateId(slateId, site)) {
      return json(
        { error: `File #${i + 1}: slate_id '${slateId}' must match ${site}_{classic|showdown}_<id> (max 64 chars).` },
        400,
      );
    }
    if (seenIds.has(slateId)) {
      return json({ error: `Duplicate slate_id in batch: '${slateId}'.` }, 400);
    }
    seenIds.add(slateId);

    const check = validateRawSalaryCsv(site, item.csv);
    if (!check.ok) {
      return json({ error: `${slateId}: ${check.error}` }, 400);
    }
    totalBytes += check.byteLen;
    if (totalBytes > MAX_BATCH_TOTAL_BYTES) {
      return json({ error: "Total batch upload size exceeds 12 MB limit." }, 400);
    }

    const format = slateFormat(slateId);
    validated.push({
      site,
      slate_id: slateId,
      format,
      label: formatSlateLabel(slateId, format),
      path: `data/raw_salaries/${slateId}.csv`,
      rows: check.rows,
      content: check.cleanedCsv,
    });
  }

  const idList = validated.map((v) => v.slate_id).join(", ");
  // Deliberately omit [skip ci] so .github/workflows/build_slate.yml fires once for the entire batch.
  const commitMsg = `UI raw salary batch upload (${validated.length}): ${idList}`;

  let commitSha;
  try {
    commitSha = await commitFilesAtomic(
      env,
      validated.map((v) => ({ path: v.path, content: v.content })),
      commitMsg,
    );
  } catch (err) {
    return json({ error: `Batch upload failed: ${err.message}` }, 502);
  }

  return json({
    ok: true,
    commit_sha: commitSha,
    uploadedAt: new Date().toISOString(),
    count: validated.length,
    files: validated.map(({ content, ...meta }) => meta),
  });
}

async function handleGetBuildStatus(url, env) {
  if (missingGitHubEnv(env)) {
    return json({ error: "Worker is missing required secrets/env vars." }, 500);
  }
  const since = url.searchParams.get("since") || "";
  const targetsParam = url.searchParams.get("targets") || "";
  const isSingle = !targetsParam;
  const parsedTargets = [];

  if (targetsParam) {
    const rawItems = targetsParam.split(",").map((s) => s.trim()).filter(Boolean);
    if (rawItems.length === 0 || rawItems.length > MAX_BATCH_FILES) {
      return json({ error: `targets must contain 1-${MAX_BATCH_FILES} 'site:slate_id' entries.` }, 400);
    }
    for (const item of rawItems) {
      const idx = item.indexOf(":");
      if (idx === -1) {
        return json({ error: `Invalid target '${item}' (expected site:slate_id).` }, 400);
      }
      const site = item.slice(0, idx).toLowerCase();
      const slateId = item.slice(idx + 1);
      if (!validSite(site) || !validSlateId(slateId)) {
        return json({ error: `Invalid target '${item}'.` }, 400);
      }
      parsedTargets.push({ site, slate_id: slateId });
    }
  } else {
    const site = url.searchParams.get("site");
    const slateId = url.searchParams.get("slate_id");
    if (!validSite(site) || !validSlateId(slateId)) {
      return json({ error: "Provide either targets=site:slate_id,... or both site and slate_id." }, 400);
    }
    parsedTargets.push({ site, slate_id: slateId });
  }

  const sinceMs = since ? new Date(since).getTime() : NaN;
  const targetResults = await Promise.all(
    parsedTargets.map(async (t) => {
      const path = `output/final_projections_${t.site}_${t.slate_id}.csv`;
      const projectionsUpdatedAt = await fetchRepoFileLastCommitDate(env, path);
      const projMs = projectionsUpdatedAt ? new Date(projectionsUpdatedAt).getTime() : NaN;
      const ready = !isNaN(sinceMs) && !isNaN(projMs) && projMs > sinceMs;
      return {
        site: t.site,
        slate_id: t.slate_id,
        projectionsUpdatedAt,
        ready,
      };
    }),
  );

  // Best-effort lookup of build_slate.yml runs (ignored cleanly if PAT lacks Actions read scope).
  let latestRun = null;
  try {
    const runsUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/actions/workflows/build_slate.yml/runs?per_page=3`;
    const res = await fetch(runsUrl, { headers: ghHeaders(env) });
    if (res.ok) {
      const data = await res.json();
      const runs = Array.isArray(data.workflow_runs) ? data.workflow_runs : [];
      if (runs.length > 0) {
        const r = runs[0];
        latestRun = {
          id: r.id,
          status: r.status,
          conclusion: r.conclusion,
          created_at: r.created_at,
          updated_at: r.updated_at,
          html_url: r.html_url,
        };
      }
    }
  } catch (e) {
    latestRun = null;
  }

  const readyCount = targetResults.filter((r) => r.ready).length;
  const payload = {
    ok: true,
    allReady: targetResults.length > 0 && readyCount === targetResults.length,
    readyCount,
    totalCount: targetResults.length,
    targets: targetResults,
    latestRun,
  };
  if (isSingle && targetResults.length === 1) {
    payload.site = targetResults[0].site;
    payload.slate_id = targetResults[0].slate_id;
    payload.projectionsUpdatedAt = targetResults[0].projectionsUpdatedAt;
    payload.ready = targetResults[0].ready;
  }
  return json(payload);
}

// ---------------------------------------------------------------------
// Legacy Cloud Slates, Helpers & Presets
// ---------------------------------------------------------------------

async function handleSaveSlate(request, url, env) {
  const site = url.searchParams.get("site");
  const slateId = url.searchParams.get("slate_id");
  if (!validSite(site) || !validSlateId(slateId)) {
    return json({ error: "site must be dk/fd and slate_id must be 1-64 alphanumeric/hyphen/underscore chars." }, 400);
  }
  if (missingGitHubEnv(env)) {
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

async function handleLoadFieldBlueprint(url, env) {
  const site = url.searchParams.get("site");
  const slateId = url.searchParams.get("slate_id");
  if (!validSite(site) || !validSlateId(slateId)) {
    return json({ error: "site must be dk/fd and slate_id must be 1-64 alphanumeric/hyphen/underscore chars." }, 400);
  }
  try {
    const text = await fetchRepoFile(env, `output/field_blueprint_${site}_${slateId}.json`);
    if (text === null) return json({ found: false });
    return json({ found: true, blueprint: JSON.parse(text) });
  } catch (err) {
    return json({ error: `Load field blueprint failed: ${err.message}` }, 502);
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
  if (missingGitHubEnv(env)) {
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
  if (missingGitHubEnv(env)) {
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
// request-scoped result files. DK/FD classic and DK showdown.
// ---------------------------------------------------------------------
const SIM_POLL_PENDING_RETRY_HINT_MS = 10000;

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
  if (isShowdown) delete pats.allow_skill_vs_opp_dst;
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
  if (missingGitHubEnv(env)) {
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
    headers: ghHeaders(env),
    body: JSON.stringify({ event_type: "run_sims_request", client_payload }),
  });
  if (ghResponse.status !== 204) {
    const errorBody = await ghResponse.text();
    return json({ error: `GitHub dispatch failed (status ${ghResponse.status}): ${errorBody}` }, 502);
  }
  return json({ request_id, poll_retry_hint_ms: SIM_POLL_PENDING_RETRY_HINT_MS });
}

// ---------------------------------------------------------------------
// Sim (GPP) build mode, Showdown branch.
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
    return json({ error: "Showdown sims are DraftKings only; FanDuel sims support Classic slates only." }, 400);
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
  if (missingGitHubEnv(env)) {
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
    headers: ghHeaders(env),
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

    const postActions = ["save_slate", "save_presets", "upload_projections", "upload_raw_salaries", "upload_raw_salaries_batch"];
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
    if (action === "list_active_slates") return handleListActiveSlates(url, env);
    if (action === "get_active_slate") return handleGetActiveSlate(url, env);
    if (action === "upload_projections") return handleUploadProjections(request, url, env);
    if (action === "upload_raw_salaries") return handleUploadRawSalaries(request, url, env);
    if (action === "upload_raw_salaries_batch") return handleUploadRawSalariesBatch(request, url, env);
    if (action === "get_build_status") return handleGetBuildStatus(url, env);
    if (action === "save_slate") return handleSaveSlate(request, url, env);
    if (action === "load_slate") return handleLoadSlate(url, env);
    if (action === "load_pivots") return handleLoadPivots(url, env);
    if (action === "load_cheat_sheet") return handleLoadCheatSheet(url, env);
    if (action === "load_field_blueprint") return handleLoadFieldBlueprint(url, env);
    if (action === "check_freshness") return handleCheckFreshness(url, env);
    if (action === "pull_latest_projections") return handlePullLatestProjections(url, env);
    if (action === "list_slates") return handleListSlates(env);
    if (action === "delete_slate") return handleDeleteSlate(url, env);
    if (action === "get_presets") return handleGetPresets(env);
    if (action === "save_presets") return handleSavePresets(request, env);
    if (action === "ping") return json({ ok: true, build: "nfl-phase3-v2-batch-raw-upload" });
    return json({
      error: "action must be 'dispatch', 'poll', 'dispatch_sims', 'poll_sims', 'list_active_slates', 'get_active_slate', 'upload_projections', 'upload_raw_salaries', 'upload_raw_salaries_batch', 'get_build_status', 'save_slate', 'load_slate', 'load_pivots', 'load_cheat_sheet', 'load_field_blueprint', 'check_freshness', 'pull_latest_projections', 'list_slates', 'delete_slate', 'get_presets', 'save_presets', or 'ping'.",
    }, 400);
  },
};