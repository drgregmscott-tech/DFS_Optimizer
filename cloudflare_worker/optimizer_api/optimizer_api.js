/**
 * optimizer_api.js
 * =================
 *
 * Session 7.2b -- UI-Optimizer Integration (real-solver dispatch path).
 *
 * WHY THIS EXISTS: the frontend (Session 7.1) is a static, client-only page
 * with no server of its own and no stored credentials -- it can never hold
 * a GitHub token (a private repo's raw files are not publicly fetchable,
 * and a token embedded in shipped JS would be world-readable). This Worker
 * is the credentialed middle layer: it holds the SAME `GH_DISPATCH_TOKEN`
 * secret Session 5.2's scheduled_refresh.js already uses, and does two
 * things with it that a static page cannot do on its own:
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
 *
 * This is a SEPARATE Worker from scheduled_refresh.js on purpose (own
 * subfolder, own wrangler.toml) -- that Worker's own header describes
 * itself as "a thin, fast, reliable relay" that "does NOT run any Python,
 * touch the repo's data, or have a Cron Trigger of its own." This Worker's
 * job (reading private repo contents back out, not just firing a dispatch)
 * is a genuinely different responsibility -- keeping them separate means
 * neither file's scope drifts from what its own header claims.
 *
 * ---------------------------------------------------------------------
 * ONE-TIME SETUP (mirrors scheduled_refresh.js's own setup steps):
 *
 * 1. Deploy this Worker (from this directory, via Wrangler):
 *      npx wrangler deploy optimizer_api.js
 *    Or paste into the Cloudflare dashboard -> Workers & Pages -> Create
 *    -> Worker -> Edit code. Name it, e.g. "dfs-optimizer-api".
 *
 * 2. Reuse the SAME GitHub PAT from Session 5.2's scheduled_refresh.js
 *    setup (it already has "Contents: Read and write" on this repo, which
 *    is everything this Worker needs -- no new PAT/scopes required) as a
 *    secret on THIS Worker too (secrets do not share across Workers, even
 *    same account):
 *      npx wrangler secret put GH_DISPATCH_TOKEN     (same PAT value)
 *      npx wrangler secret put WORKER_AUTH_TOKEN      (can reuse the same
 *                                                       random string as
 *                                                       scheduled_refresh.js
 *                                                       or generate a new
 *                                                       one -- either is
 *                                                       fine, they're
 *                                                       independent Workers)
 *    And two plain (non-secret) environment variables (already set in this
 *    directory's wrangler.toml, no action needed unless the repo moves):
 *      GITHUB_OWNER = drgregmscott-tech
 *      GITHUB_REPO  = DFS_Optimizer
 *
 * 3. Note the deployed URL (e.g. https://dfs-optimizer-api.<subdomain>.
 *    workers.dev) -- Session 7.2c's frontend JS calls this directly.
 *
 * That's the whole setup -- no cron-job.org needed here (unlike
 * scheduled_refresh.js), every call is triggered live by a UI action.
 * ---------------------------------------------------------------------
 *
 * API
 * ---
 * GET /?action=dispatch&token=<WORKER_AUTH_TOKEN>&site=dk&slate_id=classic_wk10
 *     [&mode=single|multi&n_lineups=&max_exposure=&uniqueness=
 *      &randomization_pct=&seed=&stack_mode=&stack_size=&stack_positions=
 *      &bring_back=true&stack_team=&stack_game=&game_stack_min_players=
 *      &mini_stack_type=&stack_candidate_pool=&stack_diversify=
 *      &lock=id1,id2&exclude=id3,id4
 *      &format=showdown&min_team_players=KC:4
 *      &player_exposure=id1:0.5,id2:0.3&thumbs_up=id1,id2&thumbs_down=id3]
 *   (Session 13.5) format mirrors optimizer.py's --format {auto,classic,
 *   showdown} -- the frontend sends "showdown" explicitly when it knows
 *   its loaded pool is one, omitted for classic (auto-detection there is
 *   unchanged). min_team_players is Showdown-only (decision #47's
 *   one-sided-lineup floor, "TEAM:N,TEAM:N" -- same shape as
 *   max_team_players below, just a floor instead of a cap).
 *   (Session 16) player_exposure gives named players their own exposure
 *   cap instead of max_exposure's shared default ("PLAYER_ID:FRACTION",
 *   same 0.0-1.0 convention as max_exposure itself); thumbs_up/thumbs_down
 *   nudge those players' projection up/down for this solve only (plain
 *   comma-separated player_id lists, same shape as lock/exclude).
 *   -> 200 { "request_id": "<uuid>" }
 *   Every param besides token/site/slate_id is OPTIONAL and passed through
 *   unchanged to run_optimizer_dispatch.yml, which itself only sets a CLI
 *   flag when the field is present (decision, see that file) -- this
 *   Worker never invents a default on the UI's behalf.
 *
 * GET /?action=poll&token=<WORKER_AUTH_TOKEN>&request_id=<uuid>
 *   -> 200 { "status": "complete", "csv": "<raw csv text>" }
 *   -> 200 { "status": "error", "message": "<text>" }
 *   -> 200 { "status": "pending" }   (neither file exists yet -- keep polling)
 *
 * Session 7.3 additions -- cross-device slate sync (item #2). The
 * frontend's uploaded slate previously lived only in that browser's
 * localStorage, so a slate uploaded on desktop was invisible on phone.
 * These actions store/retrieve it in the private repo instead
 * (same GitHub Contents API `fetchRepoFile` already uses for polling),
 * so any device pointed at the same Worker sees the same slate.
 *
 * Slate rework (slate-mgmt session): the old site+week integer key is
 * replaced by site+slateId (a user-defined string). This allows multiple
 * slates for the same week (main/early/afternoon), preseason slates,
 * Madden Sim slates, and Thanksgiving slates without any naming collision.
 * SlateId format: alphanumeric, hyphens, underscores only (validated).
 * Files live at data/ui_slates/{site}_{slateId}.json -- same folder,
 * same GitHub Contents API pattern, just a different naming convention.
 *
 * POST /?action=save_slate&token=<WORKER_AUTH_TOKEN>&site=dk&slate_id=classic_wk3
 *   body: { "kind": "pool"|"lineup", "filename": "...", "label": "...", "payload": <parsed rows> }
 *   -> 200 { "ok": true }
 *   Writes data/ui_slates/{site}_{slateId}.json (create or update). POST
 *   because a full player pool as a query string risks URL-length limits.
 *
 * GET /?action=load_slate&token=<WORKER_AUTH_TOKEN>&site=dk&slate_id=classic_wk3
 * GET /?action=load_pivots&token=<WORKER_AUTH_TOKEN>&site=dk&slate_id=classic_wk3
 *   -> 200 { "found": true, "kind": ..., "filename": ..., "label": ..., "payload": ..., "savedAt": ... }
 *   -> 200 { "found": false }   (nothing saved yet for this site/slateId)
 *
 * GET /?action=list_slates&token=<WORKER_AUTH_TOKEN>
 *   -> 200 { "slates": [ { "site": "dk", "slateId": "classic_wk3", "label": "DK Classic Wk 3", "savedAt": "..." }, ... ] }
 *   Lists data/ui_slates/ directly -- returns [] if the folder doesn't
 *   exist yet (first-ever save creates it).
 *
 * DELETE /?action=delete_slate&token=<WORKER_AUTH_TOKEN>&site=dk&slate_id=classic_wk3
 *   -> 200 { "ok": true }
 *   -> 200 { "ok": true, "note": "not found" }   (already gone -- idempotent)
 *   Deletes data/ui_slates/{site}_{slateId}.json from the repo. This is
 *   the missing piece that previously made the X button re-appear after
 *   cloud list_slates re-rendered the chip list.
 *
 * GET /?action=check_freshness&token=<WORKER_AUTH_TOKEN>&site=dk&slate_id=classic_wk3
 *   -> 200 { "found": true, "updatedAt": "<ISO date>" }
 *   -> 200 { "found": false, "updatedAt": null }   (no automated file committed for this slate yet)
 *   Ad Hoc addition -- a cheap metadata-only sibling of pull_latest_projections
 *   below: same commits-API lookup for output/final_projections_{site}_
 *   {slateId}.csv, but never fetches/decodes the CSV body itself. Lets the
 *   frontend definitively answer "is what's on screen the latest data?" by
 *   comparing this against the loaded slate's own savedAt, without paying
 *   for a full pull just to check.
 *
 * GET /?action=pull_latest_projections&token=<WORKER_AUTH_TOKEN>&site=dk&slate_id=classic_wk3
 *   -> 200 { "found": true, "csv": "<raw csv text>", "filename": "...", "updatedAt": "<ISO date or null>" }
 *   -> 200 { "found": false }
 *   Ad Hoc addition -- mirrors handleLoadPivots' "always read the live
 *   file" pattern (see that handler's docstring for why load_slate's
 *   frozen-upload-snapshot approach is wrong for this) but for the main
 *   pool file: reads output/final_projections_{site}_{slateId}.csv fresh
 *   off GitHub every call, the exact file refresh_data.yml's cron
 *   overwrites on every automated run, bypassing data/ui_slates/*.json
 *   entirely. `updatedAt` is that file's latest commit timestamp (via the
 *   commits API, best-effort -- null if that lookup fails) so the UI can
 *   show how old the data actually is, not just when this browser last
 *   fetched it.
 *
 * GET /?action=ping&token=<WORKER_AUTH_TOKEN>
 *   -> 200 { "ok": true }
 *   Session 7.3 addition -- a deliberately trivial action that makes
 *   NO GitHub API call at all, just confirms two things in isolation:
 *   the Worker is actually deployed and reachable at this URL, and the
 *   supplied token matches. Exists so a "Failed to fetch" in the UI can
 *   be narrowed down to "wrong/undeployed URL" vs. "reachable, but a
 *   GitHub-side problem (bad PAT, wrong owner/repo)" without needing a
 *   full dispatch/save round-trip to find out.
 */

const POLL_PENDING_RETRY_HINT_MS = 4000; // suggested to the client, not enforced server-side

function auth(request, env) {
  const url = new URL(request.url);
  const suppliedToken = url.searchParams.get("token");
  return env.WORKER_AUTH_TOKEN && suppliedToken === env.WORKER_AUTH_TOKEN;
}

function corsHeaders() {
  // The frontend is a public static page calling this Worker cross-origin.
  // Auth is the shared-secret token param (same pattern as
  // scheduled_refresh.js), not CORS restriction -- CORS here only affects
  // which *browsers* will let JS read the response, not who can call the
  // endpoint at all (that's true of any public Worker URL regardless of
  // this header).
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
  // WK3 postmortem §1 -- anonymous per-browser identity, folded into the
  // slate-keyed output filename downstream (optimizer.py) so concurrent
  // builds from different browsers don't overwrite each other's
  // lineups_multi_{site}_{slate_id}.csv. Same validation shape as slate_id
  // (this becomes part of a filename, not just a payload field) --
  // clients not sending one (old cached page, curl, etc.) fall back to
  // "shared" so dispatch never fails outright over a missing id.
  const clientIdRaw = url.searchParams.get("client_id");
  const client_id = clientIdRaw && /^[A-Za-z0-9_-]{1,64}$/.test(clientIdRaw) ? clientIdRaw : "shared";
  if (!env.GH_DISPATCH_TOKEN || !env.GITHUB_OWNER || !env.GITHUB_REPO) {
    return json(
      { error: "Worker is missing required secrets/env vars (GH_DISPATCH_TOKEN, GITHUB_OWNER, GITHUB_REPO) -- see this file's setup header." },
      500,
    );
  }

  const request_id = crypto.randomUUID();

  // Pass through every recognized param as-is; omit anything not supplied
  // so run_optimizer_dispatch.yml's own per-field defaulting (mirroring
  // optimizer.py's own CLI defaults) applies unchanged.
  //
  // NESTED under a single `params` key rather than spread as top-level
  // client_payload properties -- GitHub's repository_dispatch endpoint
  // hard-caps client_payload at 10 top-level properties (discovered via
  // real live testing this session: a request combining stacking + lock +
  // exclude hit "422 No more than 10 properties are allowed" with the
  // flat structure). Nesting keeps client_payload at a fixed 4 top-level
  // keys (request_id, site, slate_id, params) regardless of how many optional
  // fields are set -- run_optimizer_dispatch.yml's arg-builder reads from
  // client_payload.params accordingly.
  const passthroughKeys = [
    "mode", "n_lineups", "max_exposure", "uniqueness", "randomization_pct",
    "seed", "stack_mode", "stack_size", "stack_positions", "bring_back", "bring_back_top_games",
    "stack_team", "stack_game", "game_stack_min_players", "mini_stack_type",
    "stack_candidate_pool", "stack_diversify",
    "stack_dog_candidates", "dog_stack_size",
    "lock", "exclude",
    "min_salary_pct", "flex_positions",
    // Session 8 (this session) -- decisions #34/#35.
    "min_projection", "min_total_ownership",
    // Session 15 (Pre-Season Hardening) -- decision #A2. Comma-separated
    // POSITION:FLOOR string (e.g. "QB:0.6,RB:0.4,TE:0.4"), same shape as
    // max_team_players below -- passed through unchanged, optimizer.py's
    // own parse_participation_floors() does the real parsing/validation.
    // Same "omit means optimizer.py's own CLI default applies" convention
    // as every other field here -- and this one's CLI default is ON
    // (DEFAULT_PARTICIPATION_FLOORS), not off, so an omitted field still
    // means the floor runs. The frontend only needs to send this when the
    // user actually changes it from the UI's own default control value.
    "participation_floors",
    // Session 12 -- decisions #36-38.
    "max_team_players", "max_game_players",
    // Session 13.5 -- Showdown/Single-Game wiring. "format" mirrors
    // optimizer.py's --format {auto,classic,showdown} (the frontend sends
    // "showdown" explicitly when its loaded pool's slate_format says so,
    // omitted for classic so auto-detection there is unchanged); "min_team_players"
    // is decision #47's Showdown-only one-sided-lineup floor (the mirror
    // of max_team_players above, which stays classic+Showdown both).
    "format", "min_team_players",
    // Session 16 -- decisions #48-55. "player_exposure" is a comma-
    // separated "PLAYER_ID:FRACTION" string (mirrors max_team_players'
    // "TEAM:N" shape above, but a 0.0-1.0 fraction, matching
    // max_exposure's own convention); "thumbs_up"/"thumbs_down" are plain
    // comma-separated player_id lists (same shape as lock/exclude above).
    // All three passed through unchanged, same convention as every other
    // field here -- optimizer.py's own parsing/validation does the rest.
    "player_exposure", "thumbs_up", "thumbs_down",
    // Wk8 postmortem (2026-10-28) -- "position_exposure" is a comma-
    // separated "POSITION:FRACTION" string (mirrors player_exposure's
    // shape above, but keyed by position, e.g. "TE:0.4"), passed through
    // unchanged -- optimizer.py's own parse_position_exposure_list() does
    // the real parsing/validation. Classic slates only (no effect on
    // Showdown).
    "position_exposure",
    // Wk8 postmortem (2026-10-28), same-day follow-up -- "flex_position_cap"
    // is the same "POSITION:FRACTION" shape as position_exposure above, but
    // caps the AGGREGATE share of the 100-lineup pool that may roster that
    // position in FLEX at all (e.g. "TE:0.35"), not one player's own
    // exposure. Passed through unchanged -- optimizer.py's own
    // parse_position_exposure_list() does the real parsing/validation.
    // Classic slates only (no effect on Showdown).
    "flex_position_cap",
    // Session 17, decision #56 -- skill-vs-opposing-DST exclusion override.
    // "allow_skill_vs_opp_dst" is a boolean flag (present = override is on;
    // absent = optimizer.py's own default, which is the exclusion ON).
    "allow_skill_vs_opp_dst",
    // Ad Hoc Session A3 -- mean-variance objective coefficient (optimizer.py's
    // --lambda, Session 10.5). A plain float string, positive = floor-seeking
    // (cash), negative = upside-seeking (GPP); absent = optimizer.py's own
    // 0.0 (pure-mean) default. Requires a --sigma-recalibration projection
    // build -- optimizer.py fails loud if the pool has no sigma column, same
    // as running it from the CLI directly.
    "lambda",
    // Ad Hoc Session A6 -- Dart Exposure Cap (optimizer.py's
    // --dart-exposure-cap/--dart-floor-threshold). "dart_exposure_cap" is
    // a plain 0.0-1.0 fraction (same convention as max_exposure);
    // "dart_floor_threshold" is a plain float (statline_p10 cutoff,
    // optimizer.py's own default 1.0 applies if omitted). Both absent =
    // unchanged prior behavior (flag off). Classic slates only -- the
    // frontend should not send these on a Showdown-loaded pool the same
    // way it already omits stack_mode/etc. there.
    "dart_exposure_cap", "dart_floor_threshold",
    // Cheap-filler-pattern item (2026-10-30) -- Cheap Filler Exposure Cap
    // (optimizer.py's --cheap-filler-exposure-cap/--cheap-filler-salary-max).
    // Same "0.0-1.0 fraction" / "plain number" shapes and same absent =
    // unchanged-prior-behavior convention as Dart Exposure Cap above.
    // Classic slates only.
    "cheap_filler_exposure_cap", "cheap_filler_salary_max",
    // WK3 postmortem §2 parking-lot #2 (2026-09-29) -- Showdown construction
    // rules (optimizer.py's --sd-* flags). Before this the UI never sent
    // them, so UI Showdown builds ran with zero rules. "sd_require_cpt_qb"
    // is a boolean (present/"true" = on); "sd_cheap_tier_range" is a
    // "LOW:HIGH" FLEX-salary band; "sd_exclude_cpt_positions" is a comma-
    // separated position list (e.g. "DST"); "sd_stack_cap" is an int; the
    // rest are plain float penalties/bonuses. Values come from the
    // showdown_se / showdown_gpp bundles in data/optimizer_presets.json.
    // Showdown only -- the frontend omits all of these on classic pools.
    "sd_require_cpt_qb", "sd_cheap_tier_penalty", "sd_cheap_tier_range",
    "sd_stack_cap", "sd_stack_cap_penalty", "sd_qb_partner_bonus",
    "sd_exclude_cpt_positions", "sd_k_cpt_penalty",
    "sd_heavy_side_cpt_penalty",
    // 2026-09-29 -- classic construction soft terms (optimizer.py --cl-*).
    // Plain float strings; absent = optimizer.py's 0.0 (off) default.
    "cl_dst_band_bonus", "cl_dst_expensive_penalty",
    "cl_zero_punt_penalty", "cl_three_plus_punt_penalty",
    // 2026-10-23 -- Wk6 postmortem A7 follow-up: same-position 2+ punt
    // penalty (e.g. two sub-$4k TEs). Added here from day one, unlike the
    // FLEX-WR pair below -- see that pair's own comment for the bug this
    // repeats if a new --cl-* flag is ever added without updating this list.
    "cl_same_pos_punt_penalty",
    "cl_flex_rb_bonus", "cl_flex_wr_penalty",
    // 2026-10-05 -- the FLEX-WR price-tier pair (added to optimizer.py and
    // the UI 2026-10-02) was never added here, so the worker silently
    // dropped it and every UI classic build ran it at 0.
    "cl_flex_wr_highprice_bonus", "cl_flex_wr_midprice_penalty",
    // 2026-10-06 -- lineup-level 4-WR-without-a-$6.3k+-WR penalty (rule 3).
    "cl_four_wr_no_stud_penalty",
    // 2026-12 DFS Army review (C1/C4/C7/C8/C12) -- classic soft terms.
    "cl_qb_double_stack_bonus", "cl_qb_double_stack_bringback_bonus",
    "cl_qb_mid_fav_penalty", "cl_low_own_count_penalty",
    "cl_very_low_own_penalty", "cl_home_qb_bonus", "cl_home_te_bonus",
    // Require-N-From-Group -- classic-only hard "at least N of this
    // explicit player_id pool" floor (optimizer.py --require-n-from-
    // group). One "ID,ID,ID:N" string, passed through unchanged --
    // optimizer.py's own parse_group_min_spec() does the parsing/
    // validation. The pool is always the user's own manual selection,
    // never auto-populated from this project's ownership model.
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
  // Contents API returns base64 with embedded newlines -- atob() alone
  // chokes on those, so strip whitespace first. Also UTF-8 safe (matches
  // putRepoFile's UTF-8 safe encode below) -- found via testing that a
  // plain atob() mangles any non-ASCII byte (em-dashes, curly quotes,
  // accented names), even though it happened not to matter for this
  // project's existing plain-ASCII CSV/error.txt content.
  const decoded = decodeURIComponent(escape(atob(data.content.replace(/\s/g, ""))));
  return decoded;
}

// Best-effort: the Contents API response used by fetchRepoFile carries no
// commit date, only `sha` -- the commits API is the only way to get when a
// path was last changed. Returns null (never throws) on any failure so a
// GitHub hiccup here degrades to "no timestamp shown" rather than breaking
// the whole pull.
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

// A GitHub Contents API write (PUT or DELETE) requires the file's current
// `sha`, fetched by a GET immediately before it -- but that GET-then-write
// pair isn't atomic. If anything else (the frontend's own save_slate from a
// second tab/device, a concurrent request to the same file) writes to the
// same path in between, the sha this call fetched is already stale and
// GitHub's write rejects it with 409. Found live (2026-10-12): this is the
// root cause of "deleted" UI slates reappearing in the dropdown -- the
// delete's DELETE call 409'd, the Worker returned a 502 the frontend's
// fire-and-forget delete fetch never even checked, so the file was never
// actually removed from data/ui_slates/ and the next page load's
// list_slates merged it right back in. 409 specifically means "your sha is
// stale, not that the operation itself is invalid" -- re-fetching a fresh
// sha and retrying is the correct, safe response (same idempotent-retry
// pattern as this file's existing poll_retry_hint_ms backoff), not
// something to give up on after one attempt.
const GITHUB_WRITE_RETRY_ATTEMPTS = 3;

// attemptFn receives (sha, exists) from each fresh GET: for a PUT
// (create-or-update), exists=false just means "no existing file" -- sha is
// correctly omitted and the write proceeds as a create, a real success
// path, not a reason to stop. For a DELETE, exists=false means the file is
// already gone -- the caller returns its own synthetic ok response instead
// of calling fetch at all; see handleDeleteSlate below.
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

// Session 7.3 -- create-or-update a repo file via the Contents API's
// standard flow: GET first to find the existing sha (required by GitHub
// for an update, omitted entirely for a brand-new file), then PUT. Retries
// on a 409 (stale sha from a concurrent write) -- see withFreshSha above.
async function putRepoFile(env, path, contentText, message) {
  const apiUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/contents/${path}`;
  // UTF-8-safe base64 encode (btoa alone chokes on non-Latin1 chars --
  // player names are ASCII in practice, but this is cheap insurance).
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
  if (res.status === 404) return []; // folder doesn't exist yet -- no slates saved anywhere yet
  if (!res.ok) {
    throw new Error(`GitHub contents API list failed for ${dirPath} (status ${res.status}): ${await res.text()}`);
  }
  const data = await res.json();
  return Array.isArray(data) ? data : [];
}

// site and slateId land directly in a GitHub API path -- validate against
// known-safe shapes rather than trusting query-string input verbatim.
// SlateId: alphanumeric, hyphens, underscores, 1-64 chars.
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

// Session 15 (Pre-Season Hardening), decision #B3. Deliberately NOT built
// on handleSaveSlate/handleLoadSlate's frozen-snapshot pattern above --
// those store whatever payload the browser uploaded AT UPLOAD TIME and
// hand back that exact same frozen copy every time, same as a pool/lineup
// slate (correct for those -- the point of a saved slate is that it's
// YOUR chosen snapshot, not a moving target).
//
// Pivots need the opposite property: refresh_data.yml already regenerates
// output/pivot_suggestions_{site}_{slate_id}.csv automatically all week
// (same cadence as final_projections), completely independent of anything
// the browser has ever uploaded -- so a frozen upload snapshot goes stale
// the moment the very first automated refresh runs after it, with no way
// for the UI to know. This reads that file fresh from GitHub on every
// call instead, mirroring how a "Build Lineups" dispatch already always
// uses whatever's currently committed (see optimizer_api.js's dispatch
// docstring) rather than anything cached in the browser. No separate
// "save" action needed or wanted -- there is nothing for the user to
// upload anymore; the file already exists because pivot_finder.py (run
// manually or by the automated refresh) wrote it.
async function handleLoadPivots(url, env) {
  const site = url.searchParams.get("site");
  const slateId = url.searchParams.get("slate_id");
  if (!validSite(site) || !validSlateId(slateId)) {
    return json({ error: "site must be dk/fd and slate_id must be 1-64 alphanumeric/hyphen/underscore chars." }, 400);
  }
  try {
    // A slate with no pivot_suggestions file yet (never built a lineup
    // for it, or pivot_finder.py hasn't run) is a normal, expected state
    // -- fetchRepoFile() returns null on a 404, not an error, and that
    // maps straight to found:false here, same as handleLoadSlate above.
    const csv = await fetchRepoFile(env, `output/pivot_suggestions_${site}_${slateId}.csv`);
    if (csv === null) return json({ found: false });
    return json({ found: true, csv: csv });
  } catch (err) {
    return json({ error: `Load failed: ${err.message}` }, 502);
  }
}

// Cheat sheet (weekly top-plays list) -- same always-live-read pattern as
// handleLoadPivots() above, for the same reason: cheat_sheet.py is
// regenerated by refresh_data.yml independent of anything the browser has
// uploaded, so there is nothing to upload/save here either -- just a
// fresh read of whatever's currently committed.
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

// Ad Hoc addition -- see this action's docstring above. Metadata-only
// sibling of handlePullLatestProjections below, deliberately never calls
// fetchRepoFile (which downloads + base64-decodes the whole CSV) -- just
// the commits-API timestamp, so the frontend can check freshness on every
// slate load without the cost of a full pull each time.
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

// Ad Hoc addition -- see this action's docstring above for why it exists
// as a separate always-live read rather than a variant of handleLoadSlate.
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
      // Parse "{site}_{slateId}.json" -- site is "dk" or "fd" (no underscore),
      // so the first underscore is always the delimiter.
      const base = entry.name.slice(0, -5);
      const sep = base.indexOf("_");
      if (sep === -1) continue;
      const site = base.slice(0, sep);
      const slateId = base.slice(sep + 1);
      if (!validSite(site) || !validSlateId(slateId)) continue;
      // No per-file fetches -- that's N+1 GitHub API calls and causes
      // timeouts on the free Worker plan. label is stored in the frontend's
      // localStorage index for local slates; for cross-device slates the
      // frontend falls back to slateId as the display label.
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
    // Retries on a 409 (stale sha from a concurrent write -- e.g. this same
    // slate being re-saved by "Pull Latest Projections" on another
    // tab/device right as the delete fires) instead of giving up after one
    // attempt. See withFreshSha's docstring for why this was the real
    // cause of "deleted" slates reappearing in the dropdown.
    let alreadyGone = false;
    await withFreshSha(env, apiUrl, function (sha, exists) {
      if (!exists) { alreadyGone = true; return { ok: true }; } // idempotent -- already gone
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

// Presets are stored as a single JSON object at data/ui_presets.json.
// Shape: { presetName: { ctrlNLineups: "10", ... }, ... }
// Shared across all devices that have the same Worker token.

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
    // request_id always comes from crypto.randomUUID() on our own dispatch
    // path -- reject anything else outright rather than building a GitHub
    // API path out of unvalidated input.
    return json({ error: "invalid request_id format." }, 400);
  }

  try {
    const errorText = await fetchRepoFile(env, `output/ui_requests/${request_id}.error.txt`);
    if (errorText !== null) {
      return json({ status: "error", message: errorText.trim() });
    }
    const csv = await fetchRepoFile(env, `output/ui_requests/${request_id}.csv`);
    if (csv !== null) {
      return json({ status: "complete", csv });
    }
    return json({ status: "pending", poll_retry_hint_ms: POLL_PENDING_RETRY_HINT_MS });
  } catch (err) {
    return json({ error: `Poll failed: ${err.message}` }, 502);
  }
}

// ---------------------------------------------------------------------
// Sim (GPP) build mode -- additive. Dispatches run_sims_dispatch.yml (event
// type run_sims_request) and polls its request-scoped result files. DK
// classic only. Does not touch the standard dispatch/poll handlers above.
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
};
function readSimBuildKeys(url, params, isShowdown) {
  const pats = { ...SIM_BUILD_PATTERNS, uniqueness: isShowdown ? /^[0-5]$/ : /^[0-8]$/ };
  if (isShowdown) delete pats.allow_skill_vs_opp_dst; // Showdown sends sd_allow_skill_vs_opp_dst
  for (const key of Object.keys(pats)) {
    const v = url.searchParams.get(key);
    if (v === null || v === "") continue;
    if (!pats[key].test(v)) return json({ error: `invalid ${key}: ${JSON.stringify(v.slice(0, 40))}.` }, 400);
    if (key === "min_salary" && Number(v) > 50000) return json({ error: "invalid min_salary: cannot exceed 50000." }, 400);
    params[key] = v;
  }
  return null;
}

async function handleDispatchSims(url, env) {
  const site = url.searchParams.get("site");
  const slateId = url.searchParams.get("slate_id");
  if (typeof slateId === "string" && /^dk_showdown_/.test(slateId)) return handleDispatchSimsShowdown(url, env, slateId);
  if (site !== "dk") {
    return json({ error: "Sim builds are DraftKings classic only (site must be dk)." }, 400);
  }
  if (!validSlateId(slateId)) {
    return json({ error: "slate_id must be 1-64 alphanumeric/hyphen/underscore chars." }, 400);
  }
  const contest = url.searchParams.get("contest");
  if (!["3max", "20max", "se"].includes(contest)) {
    return json({ error: "contest must be 3max, 20max or se." }, 400);
  }
  const clientIdRaw = url.searchParams.get("client_id");
  const client_id = clientIdRaw && /^[A-Za-z0-9_-]{1,64}$/.test(clientIdRaw) ? clientIdRaw : "shared";
  if (!env.GH_DISPATCH_TOKEN || !env.GITHUB_OWNER || !env.GITHUB_REPO) {
    return json({ error: "Worker is missing required secrets/env vars (GH_DISPATCH_TOKEN, GITHUB_OWNER, GITHUB_REPO)." }, 500);
  }
  const request_id = crypto.randomUUID();
  const params = { contest };
  const simKeys = ["contest_size", "stack_size", "lock", "exclude", "seed"];
  const simPatterns = {
    contest_size: /^[0-9]{1,9}$/, stack_size: /^[0-9]{1,9}$/, seed: /^[0-9]{1,9}$/,
    lock: /^[A-Za-z0-9_.,:-]{1,10000}$/, exclude: /^[A-Za-z0-9_.,:-]{1,10000}$/,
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
        return json({ error: `invalid ${key}: ${key === "lock" || key === "exclude" ? "only letters, digits, _ . , : - allowed (comma-separated player ids)" : "must be a whole number"}.` }, 400);
      }
      params[key] = v;
    }
  }
  const buildErrC = readSimBuildKeys(url, params, false);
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
      // Preflight for CORS -- browsers send this before DELETE and POST.
      return new Response(null, { status: 204, headers: corsHeaders() });
    }

    const url = new URL(request.url);
    const action = url.searchParams.get("action");

    // POST actions carry large payloads in body; DELETE for slate removal.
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
    // Session 15, decision #B3 -- see handleLoadPivots()'s own docstring
    // for why this is a separate action rather than a special case of
    // load_slate above.
    if (action === "load_pivots") return handleLoadPivots(url, env);
    if (action === "load_cheat_sheet") return handleLoadCheatSheet(url, env);
    if (action === "check_freshness") return handleCheckFreshness(url, env);
    if (action === "pull_latest_projections") return handlePullLatestProjections(url, env);
    if (action === "list_slates") return handleListSlates(env);
    if (action === "delete_slate") return handleDeleteSlate(url, env);
    if (action === "get_presets") return handleGetPresets(env);
    if (action === "save_presets") return handleSavePresets(request, env);
    if (action === "ping") return json({ ok: true, build: "sims-showdown-v1" }); // deliberately no GitHub call -- see docstring
    return json({ error: "action must be 'dispatch', 'poll', 'save_slate', 'load_slate', 'load_pivots', 'load_cheat_sheet', 'check_freshness', 'pull_latest_projections', 'list_slates', 'delete_slate', 'get_presets', 'save_presets', 'dispatch_sims', 'poll_sims', or 'ping'." }, 400);
  },
};
