# LinkedIn Hiring Posts Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A new, off-by-default source that finds LinkedIn posts where someone hires for their own team, lists each
as a lead in the jobs list (marked "Post", the author as the person to contact), and looks up a work email for leads
at or above the minimum score.

**Architecture:** A new Apify source (`sources/linkedin_posts.py`) runs one first-person query per role phrase and
language, drops posts on strong free signals, and stores the rest as `Job` rows with source `linkedin_posts`. The
Score step splits waiting rows by source: posts go to a new post prompt and parser that return who is hiring plus
the fields; only `own_team` becomes a lead. The Save step looks up work emails (`emails.py`) before any output is
sent. Pipeline helpers for the posts' run-log lines live in `_posts.py`.

**Tech Stack:** Python 3.13, FastAPI, SQLite, httpx, pydantic, pytest + respx; React + TypeScript + shadcn,
Vitest, Playwright screenshots.

**Spec:** `docs/superpowers/specs/2026-12-09-linkedin-hiring-posts-design.md` (read it first: every "why" is there).

## Global Constraints

- AGENTS.md applies: no personal data anywhere in code, tests, fixtures, sample data or docs (fictional people
  and companies only, links under `example.com`, emails under `.example`); tests never touch the network
  (respx / fakes); every changed request keeps `X-Requested-By: ai-job-scout`; no new frontend dependency.
- CLI and tests: `uv run pytest -q`, `PYTHONPATH=src uv run python -m jobscout.cli …` (never `uv run jobscout`).
- Source key `linkedin_posts`, label "LinkedIn posts". Actor `cornersight~linkedin-post-search`.
- Queries (spec, Search): English `("I'm hiring" OR "my team" OR "join my team") AND "<phrase>"`; Italian
  `("stiamo assumendo" OR "nel mio team" OR "cerchiamo") AND "<phrase>"`; the phrase has its double quotes removed.
- Actor input per search: `{"keywords": [query], "datePosted": period, "sort": "RELEVANCE", "maxPosts": n}`.
- Period: window ≤ 30 hours → `PAST_24_HOURS`; otherwise `PAST_WEEK`. `PAST_MONTH` is never sent.
- Settings defaults: `enabled=False`, `queries=[]`, `max_posts_per_search=25` (1–100), `price_per_result=0.0007`,
  `max_email_lookups_per_run=10` (0–50, 0 = off).
- Post text sent to the AI: first 3,000 characters; description stored: first 6,000.
- Title from roles: joined with ", ", at most three then "and N more"; no roles → "Role not named".
- Email actor `harvestapi~linkedin-profile-scraper`, `profileScraperMode: "Profile details + email search ($10 per
  1k)"`, input `urls`, $0.01 per profile. Work emails only (free-mail domains discarded).
- Output names keep "Recruiter …": CSV column "Recruiter email", webhook key `recruiter_email`, Notion property
  "Recruiter Email" (email type).
- Commit messages follow the repo's style (a plain sentence, no prefix) and carry no AI attribution lines.
- UI: read DESIGN.md first; only `components/ui` parts and DESIGN.md tokens; after UI changes run the screenshot
  loop at both sizes; `npm run build` into `src/jobscout/server/static` and commit the build with the change.

## Review Focus

1. **A role phrase with quotes or boolean words** (`AI "builder" OR x`): the query still holds exactly one quoted
   phrase and the template's operators only. Test in Task 2.
2. **An actor item with a missing `authorType` but a `/in/` profile link, or `authorHeadline: null`**: treated as a
   person with an empty headline, never dropped as a company page and never a crash. Test in Task 2.
3. **The AI answers `roles` as a string, `score` as "72", or `hirer` in other casing** ("Own_Team"): read
   tolerantly; an unknown hirer is no result. Test in Task 3.
4. **The same post returned by the English and the Italian search in one run**: stored once, counted in both
   searches' yield, billed twice. Test in Task 5.
5. **A lead with no profile link, or marked Not interested between scoring and Save**: never sent to the email
   actor. Test in Task 6.

---

### Task 1: Settings, data model and database columns

**Files:**
- Modify: `src/jobscout/settings.py`, `src/jobscout/startup_places.py`, `src/jobscout/models.py`, `src/jobscout/db.py`
- Test: `tests/test_settings.py`, `tests/test_startup_places.py`, `tests/test_db.py`

**Interfaces:**
- Produces: `LinkedInPostsSettings` (fields above); `Settings.linkedin_posts`; `models.POST_SOURCE = "linkedin_posts"`;
  `SOURCE_LABELS["linkedin_posts"] = "LinkedIn posts"`; `Job.recruiter_email: str = ""` (after `salary`, in
  `_JOB_COLUMNS`); DB columns `recruiter_email TEXT NOT NULL DEFAULT ''`, `email_checked INTEGER NOT NULL DEFAULT 0`;
  `SCHEMA_VERSION = 4`; `JobRow.email_checked: bool = False`.

- [ ] **Step 1: Write the failing tests**
  - `test_linkedin_posts_defaults`: `Settings().linkedin_posts` has `enabled is False`, `actor ==
    "cornersight~linkedin-post-search"`, `max_posts_per_search == 25`, `price_per_result == 0.0007`,
    `max_email_lookups_per_run == 10`; `max_posts_per_search=101` and `max_email_lookups_per_run=51` raise
    `ValidationError`; `max_email_lookups_per_run=0` is valid.
  - `test_apply_shared_gives_posts_the_shared_searches_not_places`: with `startup_queries=["product builder"]`,
    `startup_places=["it"]`, `apply_shared(s).linkedin_posts.queries == ["product builder"]`; own queries are kept.
  - `test_version_3_database_gains_email_columns`: create a DB file with the version-3 `jobs` table (no
    `recruiter_email` / `email_checked`), open `Database`, assert both columns exist and `PRAGMA user_version` is 4.
  - `test_recruiter_email_round_trips`: insert `make_job(recruiter_email="mara@kestrel.example")`, `db.get(pk)`
    returns it and `email_checked is False`.
- [ ] **Step 2: Run** `uv run pytest -q tests/test_settings.py tests/test_startup_places.py tests/test_db.py` — the new
  tests fail.
- [ ] **Step 3: Implement.** `LinkedInPostsSettings(_Model)` with a docstring giving the price check date
  (2026-12-09); add `linkedin_posts` to `_SEARCH_ONLY`; the model, label and DB changes above (`_ADDED_COLUMNS["jobs"]`
  gains both columns; `_job_row` reads `email_checked`).
- [ ] **Step 4: Run** the same command and the whole suite `uv run pytest -q` — all pass.
- [ ] **Step 5: Commit** "Add the settings and columns for LinkedIn hiring posts".

### Task 2: The source: queries, period, parsing and free filters

**Files:**
- Create: `src/jobscout/sources/linkedin_posts.py`, `tests/test_linkedin_posts.py`,
  `tests/fixtures/linkedin_posts_items.json` (fictional, in the actor's item shape, see spec "Round 4" fields:
  `postUrl`, `postUrn`, `text`, `postedAt`, `authorName`, `authorHeadline`, `authorLinkedinUrl`,
  `authorLinkedinUrn`, `authorType`, `reactionCount`, `commentCount`, `repostCount`, `keyword`)
- Modify: `src/jobscout/sources/__init__.py`

**Interfaces:**
- Produces in `sources/__init__.py`:
  ```python
  @dataclass
  class SearchYield:
      phrase: str          # the role phrase as the user wrote it
      language: str        # "en" | "it"
      found: int           # items the actor returned (all billed)
      passed: list[str]    # pks of the posts that passed the free filters
  # AreaResult gains: set_aside: dict[str, int] = field(default_factory=dict)
  #                   searches: list[SearchYield] = field(default_factory=list)
  ```
- Produces in `sources/linkedin_posts.py`:
  - `LANGUAGES: dict[str, tuple[str, str]]` — `{"en": ("English", <template>), "it": ("Italian", <template>)}`
  - `query(phrase: str, language: str) -> str`
  - `languages_for(kept: list[str]) -> list[str]` — `[]` → `["en"]`; otherwise `["en", "it"]` filtered to those kept
  - `period(window_seconds: int) -> str` — `"PAST_24_HOURS"` or `"PAST_WEEK"`
  - `set_aside_reason(item: dict) -> str | None` — `"company pages" | "recruiters" | "not about hiring" | "job lists"`
  - `parse_item(item: dict, phrase: str, language: str) -> Job | None`
  - `class LinkedInPostsSource(settings: LinkedInPostsSettings, languages: list[str], apify: ApifyClient,
    cancel: threading.Event)`, `name = "linkedin_posts"`, `areas()`, `search_area(area, window_seconds, progress)`;
    area key `f"linkedin_posts:{lang}"`, label `f"LinkedIn posts, {English|Italian}"`, `params={"language": lang}`,
    `searches=len(settings.queries)`.

- [ ] **Step 1: Write the failing tests** (respx-free: a fake `ApifyClient` whose `run_actor(actor, payload)` records
  payloads and returns fixture items)
  - `test_query_per_language`: `query("founder's associate", "en") == '("I\'m hiring" OR "my team" OR "join my team")
    AND "founder\'s associate"'`; same for `"it"` with the Italian template.
  - `test_query_strips_quotes_and_keeps_one_phrase` (Review Focus 1): `query('AI "builder" OR x', "en")` ends with
    `AND "AI builder OR x"` and contains exactly 4 double-quote pairs in total (3 template phrases + 1).
  - `test_languages_for`: `[]→["en"]`, `["en"]→["en"]`, `["it"]→["it"]`, `["it","en"]→["en","it"]`, `["de"]→[]`.
  - `test_period`: 3,600 s, 25 h, 30 h → `PAST_24_HOURS`; 30 h + 1 s, 7 d, 15 d, 30 d → `PAST_WEEK`.
  - `test_parse_item_fields`: `job_id` is the 19 digits of `postUrn`; falls back to the digits in `postUrl`; neither →
    `None`; `url=postUrl`, `description=text[:6000]`, `posted="2026-12-07"` from `postedAt`, `keyword=phrase`,
    `area="English"`, `recruiter/recruiter_title/recruiter_url` from the author fields, `title/company/location == ""`.
  - `test_free_filters_drop_strong_signals`: `authorType: "company"` → "company pages"; headlines "Senior Talent
    Acquisition Partner", "Executive Search | Tech", "Head of People & Culture", "Selezione del personale" →
    "recruiters"; text under 40 characters, "My role at Example Corp ended last week", "open to work" → "not about
    hiring"; 4 `lnkd.in` links → "job lists".
  - `test_free_filters_keep_known_false_drops`: headline "CPO | AI-first HR software" kept; texts with "our client
    base", "a client's problem", "Apply here: https://example.com/jobs/1" kept; an agency post ("hiring for our
    client") kept (the AI's call) → `set_aside_reason(...) is None`.
  - `test_missing_author_type_with_profile_link_is_a_person` (Review Focus 2): `authorType` absent,
    `authorLinkedinUrl="https://www.linkedin.com/in/mara-lindqvist"`, `authorHeadline=None` → not set aside;
    `parse_item(...).recruiter_title == ""`.
  - `test_search_area_runs_one_actor_run_per_phrase`: two phrases → two payloads equal to
    `{"keywords": [query], "datePosted": "PAST_WEEK", "sort": "RELEVANCE", "maxPosts": 25}`; `billed` counts every
    item including set-aside ones; `set_aside` holds the counts by reason; `searches` has one `SearchYield` per phrase
    with `found` and `passed` (pks); one malformed item (e.g. `text: 5`, `postUrn: {}`) costs only itself.
  - `test_apify_error_stops_the_area`: `run_actor` raising `ApifyError(kind="limit")` → `complete is False`, the
    error carried, items from earlier phrases kept.
- [ ] **Step 2: Run** `uv run pytest -q tests/test_linkedin_posts.py` — fails (module missing).
- [ ] **Step 3: Implement** the module following `_apify_board.ApifyBoardSource.search_area`'s loop (cancel check,
  `run_actor`, `billed += len(items)`, per-item try/except, `progress(done+1, total, len(jobs))`). Headline rule:
  a case-insensitive regex over `recruit|talent acquisition|headhunt|staffing|sourcer|hotlist|job alert|career coach|
  executive search|people (&|and) culture|human resources|selezione del personale` — never a bare `HR`, never
  `client`, never `apply here`. A post is a person unless `authorType` is present and not `"person"`, or it is
  absent and the profile link is not `/in/`.
- [ ] **Step 4: Run** the test file, then `uv run pytest -q` — all pass.
- [ ] **Step 5: Commit** "Search LinkedIn hiring posts and drop company pages, recruiters and job lists for free".

### Task 3: The post prompt, parser and batch reader

**Files:**
- Modify: `src/jobscout/models.py`, `src/jobscout/scoring/prompt.py`, `src/jobscout/scoring/parse.py`,
  `src/jobscout/scoring/scorer.py`
- Test: `tests/test_prompt_parse.py`, `tests/test_providers_scorer.py`

**Interfaces:**
- Produces in `models.py`:
  ```python
  HIRERS = ("own_team", "in_house", "agency", "aggregator", "not_hiring")
  @dataclass
  class PostReading:
      pk: str; hirer: str; roles: list[str]; company: str; location: str; seniority: str
      score: int; reason: str; flags: list[str]; start_date: str; deadline: str
  ```
- `prompt.build_post_prompt(profile_md: str, cfg: ScoringSettings, posts: list[Job], today: date) -> str` — same
  profile / dealbreakers / bands / extra-instructions sections as `build_prompt`, then the post contract (spec, "The
  AI's reading of a post"; wording from the spike's `ai_test.py` plus flags, start_date, deadline as in
  `_output_contract`), then `<posts>\n<json>\n</posts>` with each post as `id` (pk), `author_name`,
  `author_headline`, `posted`, `text` (first 3,000 characters) and the untrusted-data line.
- `parse.parse_post_readings(text: str, expected: set[str]) -> tuple[list[PostReading], set[str]]`
- `parse.post_title(roles: list[str]) -> str`
- `scorer.read_posts(posts: list[Job], provider, profile_md, cfg, today, on_progress, cancel,
  on_results: Callable[[list[PostReading]], None] = ...) -> PostOutcome` with `PostOutcome(results:
  list[PostReading], failed: list[str], errors: list[str])` — same batching and single retry as `score_jobs`; share
  the batch loop privately rather than duplicating it.

- [ ] **Step 1: Write the failing tests**
  - `test_post_prompt_has_profile_rules_and_posts_not_jobs`: contains the profile, a dealbreaker line, the bands,
    `<posts>` with the post's `author_headline`; contains no `<jobs>`; a 5,000-character text is cut to 3,000.
  - `test_job_prompt_unchanged`: the existing `build_prompt` tests pass untouched (run them).
  - `test_parse_post_readings_tolerant` (Review Focus 3): `roles: "Associate Product Manager"` → one-item list;
    `score: "72"` → 72; `hirer: "Own_Team"` → `own_team`; `hirer: "maybe"` → no result (pk in missing); a missing
    `score` with `hirer: "agency"` → score 0.
  - `test_post_title`: `[]` → "Role not named"; two roles → "A, B"; five → "A, B, C and 2 more".
  - `test_read_posts_retries_skipped_once`: a `FakeProvider`-like stub answering 1 of 2 posts, then the other on
    retry → both results, no errors.
- [ ] **Step 2: Run** `uv run pytest -q tests/test_prompt_parse.py tests/test_providers_scorer.py` — new tests fail.
- [ ] **Step 3: Implement** the functions above; `parse_post_readings` reuses `_find_items`, `_score`, `_flags`,
  `_iso_date` from `parse.py`; seniority normalised to one of `intern|junior|mid|senior|lead|unknown`.
- [ ] **Step 4: Run** the same tests and `uv run pytest -q` — all pass.
- [ ] **Step 5: Commit** "Read hiring posts with their own prompt: who is hiring, the roles and the fit".

### Task 4: Database methods for posts

**Files:**
- Modify: `src/jobscout/db.py`
- Test: `tests/test_db.py`

**Interfaces:**
- `Database.save_post_reading(r: PostReading, title: str, min_score: int, dedup_key: str) -> None` — writes title,
  company, location, `employment_type` (seniority capitalised, "" for unknown), score, reason, flags, dates,
  dedup_key, and state KEPT / BELOW_THRESHOLD by `min_score`.
- `Database.set_aside(pk: str, reason: str) -> None` — state EXCLUDED, `reason` set.
- `Database.email_candidates(limit: int) -> list[JobRow]` — source `linkedin_posts`, state KEPT, not archived, status
  not in {NOT_INTERESTED, REJECTED}, `recruiter_url != ''`, `recruiter_email = ''`, `email_checked = 0`, ordered by
  score desc then `first_seen_at`, at most `limit`.
- `Database.set_email_checked(pk: str, email: str) -> None` — `email_checked = 1`, `recruiter_email = email`.

- [ ] **Step 1: Write the failing tests**: each method's effect; `email_candidates` skips a below-threshold lead, an
  archived one, a Not interested one, one with no profile link (Review Focus 5), one already checked; order and limit.
- [ ] **Step 2: Run** `uv run pytest -q tests/test_db.py` — fails.
- [ ] **Step 3: Implement** with `_update_job` and `_query`, as the existing methods do.
- [ ] **Step 4: Run** `uv run pytest -q` — all pass.
- [ ] **Step 5: Commit** "Store a post's reading and pick the leads that need an email".

### Task 5: Pipeline: search, score, re-score and the run log

**Files:**
- Create: `src/jobscout/_posts.py` (pipeline helpers, private to the pipeline and CLI)
- Modify: `src/jobscout/pipeline.py`, `src/jobscout/costs.py` (only `PAID_SOURCES`)
- Test: `tests/test_pipeline.py`, new `tests/test_posts_log.py`

**Interfaces:**
- Consumes: Tasks 1–4.
- `_posts.post_dedup_key(author_url: str, title: str) -> str` — `post|<profile slug lower-cased>|<title folded as
  normalize.dedup_key folds a title>`.
- `_posts.search_yield(db: Database, searches: list[SearchYield], min_score: int) -> list[dict]` — one dict per
  search: `{"phrase", "language", "found", "passed", "from_team", "at_or_above", "waiting"}` computed from each
  passed pk's current row (`from_team`: KEPT or BELOW_THRESHOLD; `at_or_above`: KEPT; `waiting`: SCRAPED).
- `_posts.funnel_line(data: dict) -> str` — "LinkedIn posts: 25 found, 6 company pages, 8 recruiters, 7 not from the
  hiring team, 4 scored", zero parts left out, "N seen before" added when > 0.
- `_posts.yield_line(entry: dict) -> str` — "founder's associate, English: 12 found, 9 after free filters, 5 from the
  hiring team, 1 at or above 70" (+ ", N waiting" when > 0).
- `COUNT_KEYS` gains `billed_linkedin_posts`, `posts_set_aside`, `posts_not_own_team`, `emails_looked_up`,
  `emails_found`. `PAID_SOURCES` gains `"linkedin_posts"`.
- Score step `data["posts"]`: `{"found", "set_aside": {reason: n}, "seen_before", "not_own_team": {hirer: n},
  "scored", "searches": [<search_yield dicts>]}` — present only when the source ran.

- [ ] **Step 1: Write the failing tests** (`make_pipeline` with a `FakeSource` named `linkedin_posts` returning
  `AreaResult(jobs, billed, complete, set_aside=..., searches=...)`, and a provider stub answering `<posts>` blocks)
  - `test_posts_pass_the_filter_step`: a post with empty title/company/location is not excluded or duplicate; a post
    whose text is clearly German with `filters.languages=["en"]` is excluded.
  - `test_jobs_and_posts_get_their_own_prompts`: one job and one post waiting → the provider sees one prompt with
    `<jobs>` and one with `<posts>`; `scoring.max_jobs_per_run=1` scores only the first waiting row of the two.
  - `test_own_team_post_becomes_a_lead`: fields written, title from roles, kept at 80 with `min_score=70`, below at 40.
  - `test_other_hirers_are_set_aside_and_never_read_again`: `agency` → state EXCLUDED, in no `jobs_view`; a second
    run whose search returns the same post sends no `<posts>` prompt.
  - `test_lead_in_an_excluded_place_is_excluded`: reading `location="Zurich, Switzerland"` with
    `excluded_countries=["Switzerland"]` → EXCLUDED, counted in `excluded`.
  - `test_invalid_hirer_retried_once_then_waits`: still SCRAPED after the run, `failed_scoring == 1`.
  - `test_lead_and_job_with_same_title_both_stay` and `test_two_posts_by_one_author_same_roles_become_one`.
  - `test_limit_error_stops_posts_with_other_apify_sources`: an earlier Apify source fails with `kind="limit"` → the
    posts source is not searched.
  - `test_build_pipeline_wires_posts`: enabled with queries and no token → `ConfigError("Add your Apify token
    first.")`; with token → a `LinkedInPostsSource` with `languages_for(settings.filters.languages)`; enabled with
    `filters.languages=["de"]` → no posts source and no token needed.
  - `test_same_post_from_two_searches` (Review Focus 4): EN and IT areas both return post X → stored once;
    `search_yield` counts it in both; `billed_linkedin_posts == 2`.
  - `test_score_step_data_and_message`: message ends with "· 1 post not from the hiring team"; `data["posts"]` holds
    the funnel and searches; `funnel_line` and `yield_line` give the spec's example strings (in `test_posts_log.py`).
  - `test_rescore_uses_the_post_prompt`: a To-review lead re-scored as `not_hiring` leaves the views; its Notion
    delivery is archived as for a job that dropped below (reuse `mark_rescored`'s path); no email lookup.
- [ ] **Step 2: Run** `uv run pytest -q tests/test_pipeline.py tests/test_posts_log.py` — new tests fail.
- [ ] **Step 3: Implement.** In `_search`, accumulate `set_aside`, `searches`, found and `seen_before` (`passed`
  minus inserted) for the posts source. In `_score` and `_rescore`, split rows by `row.source == POST_SOURCE` after
  the cap; read posts with `read_posts`; for each reading: `own_team` → excluded-place check with the run's
  `PlaceMatcher` on the reading's location (`set_aside(pk, "Excluded place")`, `excluded` count) else
  `save_post_reading(...)`; other hirers → `set_aside(pk, reason)` and `posts_not_own_team`. Build `data["posts"]`
  at the end of Score. Wire the source in `build_pipeline` after the Apify boards (`use_posts = not for_rescore and
  enabled and queries and languages_for(...)`), counting towards `uses_apify`.
- [ ] **Step 4: Run** `uv run pytest -q` — all pass.
- [ ] **Step 5: Commit** "Score hiring posts in a run and show what each search found".

### Task 6: Email lookup

**Files:**
- Create: `src/jobscout/emails.py`, `tests/test_emails.py`, `tests/fixtures/email_items.json` (fictional, in the
  real shape learned in Step 1)
- Modify: `src/jobscout/pipeline.py` (Save), `src/jobscout/_output_sync.py`
- Test: `tests/test_pipeline.py`

**Interfaces:**
- `emails.EMAIL_ACTOR`, `emails.EMAIL_MODE`, `emails.EMAIL_PRICE_USD = 0.01`
- `emails.profile_slug(url: str) -> str` — `/in/<slug>` lower-cased, query string and trailing slash dropped; "" if none
- `emails.is_free_mail(address: str) -> bool` — the spec's list (exact domains and `hotmail.*`, `live.*`, `yahoo.*`,
  `gmx.*`, `yandex.*`)
- `emails.work_email(item: dict) -> str` — first work address under any key containing "email" (string, list of
  strings, list of objects with an address field); prefers an entry typed work or with higher confidence when given;
  "" when only personal addresses
- `emails.look_up(rows: list[JobRow], apify: ApifyClient) -> dict[str, str]` — one actor run with `urls`; returns
  `{pk: email or ""}` for **every row sent**; raises `ApifyError` (nothing marked)
- `_output_sync.requeue(db: Database, pk: str) -> None` — sets existing webhook/Notion deliveries to pending (the body
  of `mark_rescored`'s requeue loop, which then calls it)

- [ ] **Step 1: Paid check with the owner (decision 23).** Ask the owner for their own LinkedIn profile link (and to
  update the Apify token in Keys if it is still rejected). Run the actor once from a throwaway script outside the
  repo with `{"profileScraperMode": EMAIL_MODE, "urls": [link]}`; record the item's email field names, how several
  addresses are given, and the billed amount. Nothing from the output enters the repo. Write
  `tests/fixtures/email_items.json` in that shape with fictional people (`mara-lindqvist`, `kestrel.example`).
- [ ] **Step 2: Write the failing tests**
  - `test_work_email_shapes`: a string, a list of strings, a list of objects, nested under different "email" keys;
    `mara@gmail.com` alone → ""; `["mara@gmail.com", "mara@kestrel.example"]` → the work one; result lower-cased.
  - `test_is_free_mail`: gmail.com, hotmail.it, yahoo.co.uk, gmx.de, libero.it → True; kestrel.example → False.
  - `test_look_up_marks_every_row_sent`: two rows, the fixture answers only one → `{pk1: "mara@kestrel.example",
    pk2: ""}`; payload is `{"profileScraperMode": EMAIL_MODE, "urls": [...]}`.
  - Pipeline: `test_emails_only_for_kept_leads_best_first_capped` (cap 1 of 2); `test_cap_zero_makes_no_call`;
    `test_email_lookup_error_fails_nothing` (Save message "· email lookup: <reason>", `email_checked` stays 0);
    `test_email_before_first_webhook_send` (the webhook payload carries `recruiter_email`);
    `test_late_email_requeues_outputs`; `test_status_changed_before_save_is_skipped` (Review Focus 5: marked Not
    interested after scoring → not sent); `test_email_cost_in_run_cost` (`cost_usd` includes 0.01 per row sent);
    `test_sample_and_rescore_never_look_up`.
- [ ] **Step 3: Run** `uv run pytest -q tests/test_emails.py tests/test_pipeline.py` — fails.
- [ ] **Step 4: Implement** `emails.py`, `requeue`, and in `_save` after the closed-jobs check: candidates =
  `db.email_candidates(cap)`; skip when cap is 0, no Apify client, or a sample run; on `ApifyError` add the note to
  the message; else `set_email_checked` for each, `requeue` the ones with an email, counts `emails_looked_up` /
  `emails_found`, cost `len(sent) * EMAIL_PRICE_USD` added like `_closed_cost`. Save message gains "· N emails found".
- [ ] **Step 5: Run** `uv run pytest -q` — all pass.
- [ ] **Step 6: Commit** "Look up a work email for the best hiring-post leads before anything is sent".

### Task 7: Cost estimate and the closed-jobs check

**Files:**
- Modify: `src/jobscout/costs.py`
- Test: `tests/test_windows_costs.py`, `tests/test_closed.py`

**Interfaces:**
- `estimate()` adds, when the source is on with queries and languages: searches = `len(queries) ×
  len(languages_for(filters.languages))`, results = searches × `max_posts_per_search`, dollars = results ×
  `price_per_result` + `max_email_lookups_per_run × EMAIL_PRICE_USD`; searches and results join
  `board_searches` / `board_max_results`. `CostEstimate`'s shape does not change.

- [ ] **Step 1: Write the failing tests**: off → unchanged; on with 5 phrases, English only → 5 searches, 125
  results, $0.0875 + $0.10; with Italian → 10 searches; cap 0 → no email part; shared searches used when the
  section's own are empty; `billed_cost({"linkedin_posts": 100}, s) == 0.07`; a kept lead is never sent to the
  closed-jobs actor nor counted by `kept_linkedin`.
- [ ] **Step 2: Run** `uv run pytest -q tests/test_windows_costs.py tests/test_closed.py` — fails.
- [ ] **Step 3: Implement** in `estimate()` after the Apify boards (through `apply_shared`).
- [ ] **Step 4: Run** `uv run pytest -q` — all pass.
- [ ] **Step 5: Commit** "Include LinkedIn hiring posts and their emails in the cost estimate".

### Task 8: Outputs: CSV, webhook and Notion

**Files:**
- Modify: `src/jobscout/outputs/csv_out.py`, `src/jobscout/outputs/webhook.py`, `src/jobscout/outputs/notion.py`,
  `src/jobscout/pipeline.py` (Save: ensure the Notion property once)
- Test: `tests/test_outputs.py`, `tests/test_notion.py`

**Interfaces:**
- CSV: "Recruiter email" after "Recruiter contact", through `_safe`. Webhook: `"recruiter_email"` after
  `"recruiter_url"`.
- Notion: `PROPERTIES["Recruiter Email"] = {"email": {}}`; `_page_properties` adds `{"email": row.recruiter_email}`
  when set and `self.include_email`; `NotionClient.include_email: bool = True`;
  `NotionClient.ensure_email_property(database_id: str) -> None` (PATCH `/databases/{id}` with that property; raises
  `NotionError`); `update_page` also sends Title, Company, Location and, when set, Recruiter Email.
- Save: once per run, only when a Notion row to send has an email, call `ensure_email_property`; on `NotionError`
  set `include_email = False` and add "· emails left out of Notion this run" to the message.

- [ ] **Step 1: Write the failing tests**: CSV header and a formula-like email guarded; webhook key; Notion create
  with and without email; `update_page` body has Title/Company/Location/Recruiter Email; ensure call made once per
  run and only when needed (respx); its failure leaves emails out and fails no delivery.
- [ ] **Step 2: Run** `uv run pytest -q tests/test_outputs.py tests/test_notion.py` — fails.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q` — all pass.
- [ ] **Step 5: Commit** "Send the lead's email to CSV, the webhook and Notion".

### Task 9: Sample mode and the command line

**Files:**
- Create: `src/jobscout/data/sample_posts.json`
- Modify: `src/jobscout/sources/sample.py`, `src/jobscout/scoring/providers.py` (`FakeProvider`),
  `src/jobscout/pipeline.py` (sample wiring), `src/jobscout/cli.py` (`_Printer`)
- Test: `tests/test_pipeline.py`, `tests/test_cli.py`, `tests/test_public_tree.py` (must still pass)

**Interfaces:**
- `sample_posts.json`: three fictional posts in the actor's item shape plus their answers (`hirer`, `roles`,
  `company`, `location`, `seniority`, `score`, `reason`) and, for the lead above the minimum, `recruiter_email`
  under `.example`; profile links under `https://example.com/in/…`; one lead above, one below, one `in_house`.
- `sample.SamplePostsSource(cancel, *, today=None, pace=0.0)`, `name = "linkedin_posts"`, one area "LinkedIn posts,
  English"; `sample.sample_post_answers() -> dict[str, dict]` keyed by pk.
- `FakeProvider(answers=...)` also answers a `<posts>` block from the same `answers` dict (default: `own_team`,
  score from `_title_score` of the text).
- CLI `_Printer`: after the Score step's final line, prints `funnel_line` and each `yield_line` from
  `ev.data["posts"]`, indented.

- [ ] **Step 1: Write the failing tests**: a sample run ends with one kept lead carrying its email, one below, one
  set aside; `SAMPLE_NEW` and the other sample counts updated; no Apify call; the CLI prints the funnel line for a
  run whose Score event has `data["posts"]`.
- [ ] **Step 2: Run** `uv run pytest -q tests/test_pipeline.py tests/test_cli.py tests/test_public_tree.py` — fails.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q` — all pass.
- [ ] **Step 5: Commit** "Show hiring posts in the sample run and in the command line's run log".

### Task 10: Frontend

**Files:**
- Create: `frontend/src/screens/settings/LinkedInPostsSection.tsx`, `frontend/src/lib/posts.ts`,
  `frontend/src/lib/posts.test.ts`
- Modify: `frontend/src/api/types.ts`, `frontend/src/lib/jobs.ts`, `frontend/src/lib/sources.ts`,
  `frontend/src/lib/sources.test.ts` (create if absent), `frontend/src/screens/settings/StartupsTab.tsx`,
  `frontend/src/screens/main/ResultsTable.tsx`, `frontend/src/screens/main/JobRowDetails.tsx`,
  `frontend/src/components/StepDetails.tsx`, `src/jobscout/server/static/**` (rebuilt)

**Interfaces:**
- `types.ts`: `LinkedInPostsSettings`, `Settings.linkedin_posts`, `JobOut.recruiter_email: string`, the five new
  `CountKey`s.
- `jobs.ts`: `SOURCE_LABELS.linkedin_posts = "LinkedIn posts"`; `isPost(job: JobOut): boolean`.
- `posts.ts`: `postLanguages(kept: string[]): ("en" | "it")[]` (mirror of `languages_for`);
  `funnelText(data: unknown): string | null` and `yieldLines(data: unknown): string[]` (mirrors of the Python lines,
  tolerant of missing fields).
- `sources.ts`: `sourcesInUse` and `usesApify` include `linkedin_posts` when enabled, with searches (own or shared)
  and `postLanguages(s.filters.languages).length > 0`.

- [ ] **Step 1: Write the failing Vitest tests**: `postLanguages` cases as Task 2; `funnelText` / `yieldLines` give
  the spec's example strings and `null` / `[]` for missing data; `sourcesInUse` / `usesApify` with the source on,
  off, and on with `languages=["de"]`.
- [ ] **Step 2: Run** `cd frontend && npm test` — fails.
- [ ] **Step 3: Implement** the libs, then the UI per the spec's "UI" section (copy is fixed there): the "Post" mark
  (`Badge`, neutral-soft, muted text, 12px semibold, 4px radius, never accent or warn); the meta line
  `[recruiter, company, place]` for posts; "Posted by" and the `mailto:` "Email" line in details; the "LinkedIn hiring
  posts" section after the Apify boards (switch, searches chips, languages line with the warning when none, posts per
  search, emails per run, price, folded actor field); the Score step details showing `funnelText` and `yieldLines`;
  `STARTUP_PATHS` gains `"linkedin_posts"`. Read DESIGN.md before starting.
- [ ] **Step 4: Run** `npm test` and `npm run build` — pass, static rebuilt.
- [ ] **Step 5: Visual check loop.** `JOBSCOUT_HOME=$(mktemp -d) PYTHONPATH=src uv run python -m jobscout.cli start
  --sample --no-browser --port 8799`, then `npm run shoot -- http://127.0.0.1:8799 ../.artifacts/screens
  --start-sample-run` and the settings route; critique the PNGs at both sizes against DESIGN.md, fix the top 3, at
  most 3 rounds, console clean. Rebuild after fixes.
- [ ] **Step 6: Run** `uv run pytest -q` (the static test) — pass.
- [ ] **Step 7: Commit** "Show hiring-post leads, their settings and their run log in the app" (with the rebuilt
  static files).

### Task 11: Prompt check with the owner and final verification

- [ ] **Step 1:** With the owner's provider (AI tokens only, no Apify), run the new `build_post_prompt` on the
  spike's stored posts from outside the repo (the spike folder named in the spec's evidence) and compare the hirer
  calls and scores with the spike's `ai_test.py` results; report differences to the owner before merging.
- [ ] **Step 2:** `uv run pytest -q` and `cd frontend && npm test` — all pass; `git status` shows no stray files.
- [ ] **Step 3:** Hand back to the owner for the first real run (token in Keys, source on, a few role phrases).
