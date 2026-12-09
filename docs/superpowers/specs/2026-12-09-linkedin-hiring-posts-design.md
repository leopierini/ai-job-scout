# Find the people who are hiring: LinkedIn "I'm hiring" posts

## Why

A founder, head of product or product manager who writes "I'm hiring for my team" on LinkedIn is the person
who decides. The post often comes before the official job posting, or alongside it, and it names someone to
write to. Today the app finds job postings only: it shows the job, rarely the person.

This source finds those posts and lists the **person to contact**, with the role, the fit score and, for the
good ones, a work email. The spike measured it for an early-career profile in Europe (product and
founder's-associate roles, internships). That matters for yield: most hiring
posts are for mid and senior roles, so few leads pass the minimum score, and each one must be cheap.

Words used below: a **post** is one LinkedIn post; a **lead** is a post the AI judged to be written by someone
hiring for their own team; **set aside** means dropped before any list, and counted in the run log.

## Goals

- A run finds hiring posts written by the people who hire, and lists each as a lead with the author's name,
  headline and profile link.
- A lead lives in the same list as jobs, marked "Post": same statuses, fit score, minimum score, cleanup by
  age and outputs.
- Only posts from the hiring team reach a list. Recruiters, agencies, job lists and posts that hire nobody are
  set aside, and the run log says how many each stage dropped, so the filters can be tuned.
- A lead at or above the minimum score gets a work email looked up automatically.
- Cheap: cents per run, no post paid for twice where the actor allows it, the cost shown before the run and
  counted in the run's cost.
- Off by default.

## Non-goals

- No separate "People" list, no new statuses, no outreach: the app does not write or send messages.
- No reading of comments, reactions, company pages' posts or the author's other posts.
- No place filter in the search: LinkedIn's post search has none, and city names as keywords matched event
  posts in the spike. Place is judged by the AI's fit score and the excluded places.
- Only English and Italian searches for now (the only phrase sets tested).
- No email lookup for leads below the minimum score, and none during a re-score.
- The closed-jobs check does not look at posts: a post never closes.

## Anti-goals

- Listing a recruiter, an agency or a job-alert account as a lead. When unsure, the post is set aside.
- Dropping a hiring manager with a free filter on a weak signal. Free filters act only on signals that were
  right every time in the spike; everything else is the AI's call.
- Paying again for the AI to read a post it has already read.
- Changing the prompt or the scores of ordinary jobs.
- Using the user's browser, LinkedIn account or cookies.
- Real people's names, headlines, posts or emails in code, tests, fixtures, sample data or docs.

## Constraints

- **Billing.** Every post the actor returns is billed, also one already stored. A search with no result cost
  nothing on the chosen actor (8 empty searches, $0 each; harvestapi's actor charged $0.001 for one).
- **Period.** The actor searches one of three periods only: the past 24 hours, week or month (the app uses
  the first two).
- **Apify free plan.** At most 100 results per actor run and 5 runs at once.
- **LinkedIn search.** Quoted phrases and AND / OR / NOT work; at most 5 operators per query (as the harvestapi
  docs state it; the chosen actor was not tested above 4).
- **Unknown until read.** A post has no title, company or location. Only the AI's reading gives them.
- **Project rules** (AGENTS.md): tests never touch the network; every example is fictional; the server binds
  127.0.0.1 and never returns a key; UI built only from shadcn parts and DESIGN.md tokens.
- **Personal data.** Authors' names, headlines, profile links and emails are stored only in the local
  database, and go only to the outputs the user turned on. The post text, name and headline are sent to the
  user's AI provider, and the profile link to the email actor.

## What the spike measured (2026-12-09)

About 430 posts, 29 actor runs, $0.96 of Apify. All figures are from `FINDINGS.md` of the spike.

| Question | Result |
|---|---|
| Plain query, "hiring product manager AI" | about 2 of 25 posts from a hiring team |
| First-person query, sorted by relevance | about 23 of 25 |
| Same query sorted by date | about 13 of 25 |
| "we're hiring" (company voice) | about 4 of 25: recruiters and HR |
| Author-title filter (`authorKeywords`) | fewer results, no better precision |
| Adding "AI", "product", "intern", "junior" or cities | about 2 of 25, or event posts |
| Italian phrases | 5 to 6 of 11 to 25; half the results are company pages |
| Early-career role phrases (5 searches, 101 posts) | about 34 from a hiring team; 2 leads at 70 or more, 5 at 55 to 65 |
| "product manager" searches | real hiring managers, mid and senior roles: scores 2 to 40, 1 lead at 70 or more |
| Rank of good leads in a 25-post search | 1, 14 and 25: fewer than 25 loses leads |
| Free filters | right on strong signals; text rules for agencies gave false drops |
| AI "who is hiring" | matched manual reading almost everywhere on 131 posts |
| Cost per good lead (score 70 or more), this profile | about $0.03 to $0.05 of Apify |
| 10 more role phrases × English and Italian (20 searches, same week, chosen actor) | English: 178 posts for $0.13, 89 from a hiring team, but only 2 leads at 70 or more (both already found by earlier searches) and 4 at 55 to 69. Italian with an English role phrase: 0 or 1 post per search |
| Yield by role phrase in that round | "founder's associate" and "product builder" gave the leads; "AI solutions" 2 at 55 to 69; "chief of staff", "product operations", "growth product", "technical product manager" were mostly real hiring managers for senior roles, 0 leads; "associate product manager" and "founding product" found only 5 posts each |

Every precision figure comes from the **past week** period. The 24-hour period was not measured (the month is
never searched, decision 6).
More searches did not mean more leads: for this profile the number of good leads in a week is bounded by how
many early-career hiring posts exist, and a few role phrases find them. The yield of each search must be
visible so weak ones can be removed (decision 21).

## Approaches considered

**Where a lead lives.**
1. *The same jobs list, marked "Post" (chosen by the owner).* One place to review, and statuses, score,
   cleanup and outputs work as they are. Costs: a row whose title is read by the AI, and a few post-only rules.
2. A separate "People" list with its own steps. Rejected by the owner: a second workflow to learn and to build.

**How to get the posts.**
1. *`cornersight~linkedin-post-search` with first-person queries (chosen by the owner).* $0.0007 a post on the
   free plan ($0.00063 Silver, $0.00056 Gold), the full text, the author's type. The same query returned 23 of
   25 identical posts to harvestapi's actor.
2. `harvestapi~linkedin-post-search`: the actor the spike started with. Same results at $0.002 a post, so the
   chosen one is 65% cheaper.
3. `sandhive~linkedin-posts-parser` ($0.0004): an archive with poor coverage; its hiring filter returned
   nothing and one run failed. Rejected.
4. `apt_marble~linkedin-hiring-posts-scraper` ("free"): $0.05 of platform usage for 25 posts, 110-character
   snippets, posts 4 to 5 weeks old with no date filter. Rejected.
5. Reading LinkedIn from the user's machine or account. Never: it risks the user's account and connection.

**How to keep only the hiring team.**
1. *Layers (agreed with the owner): tight queries, free filters on strong signals, the AI's "who is hiring"
   check with the fit score, counts in the run log.* Each layer removes what it can remove for certain, at the
   lowest price.
2. The AI alone. Simplest, but pays tokens for company pages and recruiters that a free check identifies
   with certainty (company pages alone were 8 of 25 in one of the spike's searches).
3. Free filters alone (text rules). Rejected: "client base", "a client's problem", "Apply here:" and "HR"
   inside a chief product officer's headline all caused false drops.
4. Filtering by the author's title in the search. Rejected: tested, it cuts recall and adds no precision.

**Where the lead's fields come from.**
1. *The AI call that scores the post also returns the roles, company, place and level, and the app writes them
   to the row (chosen).* One call, no second prompt.
2. Text rules for role and company. Rejected: posts are free text in two languages.
3. A separate extraction call before scoring. Rejected: twice the AI cost for the same reading.

**Where the work runs in a run.**
1. *Inside the five existing steps (chosen): search in Search, the AI in Score, the email at the start of Save.*
   The closed-jobs check already runs at the start of Save for the same reason: before anything is sent.
2. A sixth step, "Find emails". Rejected: the step list is fixed in the engine, the command line and the UI,
   and most runs would show a step with nothing to do.

**When to look up an email.**
1. *Automatically for leads at or above the minimum score (chosen by the owner).*
2. On a button in the row. Not chosen: the owner wants the email there when reviewing.
3. For every lead. Rejected: $0.01 each for people the owner will never write to.

## Decisions

| # | Decision | Whose |
|---|---|---|
| 1 | Leads live in the jobs list, marked "Post"; same statuses, score, minimum score, cleanup, outputs | Owner |
| 2 | The AI decides who is hiring; only "own team" reaches any list; the rest are set aside and counted | Owner |
| 3 | Work email looked up automatically, only for leads at or above the minimum score setting | Owner |
| 4 | Off by default; a section in the Startups tab; cost shown before a run | Owner |
| 5 | Actor `cornersight~linkedin-post-search` | Owner |
| 6 | The searched period follows the time since the last run (24 hours or week), never further back than a week, first run included | Owner |
| 7 | 25 posts per search | Owner |
| 8 | Layered filtering with per-stage counts in the run log | Owner |
| 9 | One row per post, even with several roles; the title lists the roles | Builder's call |
| 10 | Fields reuse the recruiter columns; the email gets a new field | Builder's call |
| 11 | Posts scored in their own batches with their own prompt; the job prompt is untouched | Builder's call |
| 12 | Free filters run in the source; the posts they drop are not stored | Builder's call |
| 13 | Posts set aside by the AI are stored, so they are never read twice | Builder's call |
| 14 | Period threshold: up to 30 hours searches 24 hours, longer searches the week | Builder's call |
| 22 | Only work emails are kept: addresses at free-mail domains are discarded | Owner |
| 23 | One paid test of the email actor (about $0.01) on the owner's own profile before shipping | Owner |
| 15 | Searches from the shared Startups searches or the section's own; first-person template; by relevance | Builder's call |
| 16 | English when the language filter is empty or keeps it; Italian only when the filter keeps it | Builder's call |
| 17 | Excluded places apply after the AI's reading; excluded title words do not apply to posts | Builder's call |
| 18 | A lead and the official posting of the same job both stay | Builder's call |
| 19 | Email: at most 10 lookups a run (0 turns it off), once per lead, only during a run | Builder's call |
| 20 | The full funnel line lives in the Score step's details | Builder's call |
| 21 | The run log shows the yield of each search (role phrase and language), so weak searches can be removed | Owner |

The builder may refine any builder's call for a stated reason, and should say so in the plan.

## Design

### Data model

- **Source.** A new source key `linkedin_posts`, labelled "LinkedIn posts" in `SOURCE_LABELS` (Python and
  `frontend/src/lib/jobs.ts`). A row is a post when its source is `linkedin_posts`: no new "kind" column.
- **Row.** `job_id` is the activity id, the digits of `postUrn` (`urn:li:activity:<19 digits>`), or the same
  digits from `postUrl` when the URN is missing. An item with neither is skipped.

  | Job field | At search time | After the AI's reading |
  |---|---|---|
  | `title` | empty | the roles, e.g. "Associate Product Manager, Founder's Associate" |
  | `company` | empty | from the post or the author's headline; may stay empty |
  | `location` | empty | as the post states it; "Remote" when remote; may stay empty |
  | `url` | `postUrl` | |
  | `description` | `text`, cut at 6,000 characters | |
  | `posted` | the date of `postedAt` | |
  | `keyword` | the role phrase searched (not the whole query) | |
  | `area` | "English" or "Italian" | |
  | `recruiter`, `recruiter_title`, `recruiter_url` | `authorName`, `authorHeadline`, `authorLinkedinUrl` | |
  | `employment_type` | empty | the level: "Intern", "Junior", "Mid", "Senior", "Lead", or empty |
  | `recruiter_email` (new) | empty | filled by the email lookup |

  The recruiter fields already reach the row details, the CSV, Notion and the webhook. The level goes in
  `employment_type` because the details already show it as "Type"; the builder may drop it instead.
- **New on `Job`:** `recruiter_email: str = ""`, a column like the others (`_JOB_COLUMNS`), so any source could
  fill it later and `JobOut` carries it with no route change.
- **New in the database:** `jobs.recruiter_email TEXT NOT NULL DEFAULT ''` and `jobs.email_checked INTEGER NOT
  NULL DEFAULT 0` (1 once a lookup answered for this row, with or without an email). Both go in the table
  definition and in `_ADDED_COLUMNS`, so an older database gains them on open; `SCHEMA_VERSION` becomes 4.
- **Empty title.** The table allows an empty string. A lead whose post names no role gets the title "Role not
  named", so no list or output shows a blank.
- **Duplicates.** At search time the dedup key is `||`, which the filter step already treats as "nothing to
  compare". The primary key stops the same post from being stored twice. When the score is saved, the row gets
  a post-only key, `post|<author's profile slug>|<folded title>`: the Save step's existing safety net then
  keeps one of two posts by the same author for the same roles. The key can never equal a job's key, so a lead
  and the official posting both stay: one names the person, the other has the apply link.

### Settings

`Settings.linkedin_posts: LinkedInPostsSettings` (the attribute is named after the source, as `billed_cost`
expects):

| Field | Default | Meaning |
|---|---|---|
| `enabled` | `False` | |
| `actor` | `cornersight~linkedin-post-search` | |
| `queries` | `[]` | role phrases; empty uses the shared Startups searches |
| `max_posts_per_search` | 25, from 1 to 100 | 100 is the free plan's cap for one run |
| `price_per_result` | 0.0007 | the free plan's price, the highest: the estimate stays an upper bound |
| `max_email_lookups_per_run` | 10, from 0 to 50 | 0 turns the email lookup off |

`apply_shared` gives the section the shared searches when its own are empty: add `linkedin_posts` to the
sources that take searches but no places (`_SEARCH_ONLY`). The shared places are not used.

### Search

- **Query.** One query per role phrase and language, sorted by relevance:
  - English: `("I'm hiring" OR "my team" OR "join my team") AND "<role phrase>"`
  - Italian: `("stiamo assumendo" OR "nel mio team" OR "cerchiamo") AND "<role phrase>"`

  The phrase is the user's search with its double quotes removed. Each template uses 3 of the 5 operators
  LinkedIn allows.
- **Languages.** They follow `Settings.filters.languages`: English runs when the list is empty or has "en";
  Italian runs when it has "it". An empty list means English only, because each language doubles the cost and
  Italian yields less. A list with neither language leaves the source with nothing to search: it is skipped,
  like any enabled source with no searches.
- **Areas.** One search area per language in use (`linkedin_posts:en`, `linkedin_posts:it`, labelled "LinkedIn
  posts, English" and "LinkedIn posts, Italian"), each with one search per role phrase. Each area keeps its own
  window, as every area does, so adding Italian later starts it with a first-run window of its own.
- **Actor input.** One actor run per search: `{"keywords": [query], "datePosted": <period>, "sort":
  "RELEVANCE", "maxPosts": max_posts_per_search}`. One search per run keeps every run under the free plan's
  100 results and reuses `ApifyClient.run_actor` as the other Apify sources do. A 25-post search took 7 to 11
  seconds in the spike, far inside the 300-second wait.
- **Period.** A pure function of the window the pipeline already gives each area (time since the area's last
  complete search plus the overlap, the default window on a first run, or the window picked in the top bar):

  | Window | `datePosted` | Typical case |
  |---|---|---|
  | up to 30 hours | `PAST_24_HOURS` | a daily run (24 hours plus the 60-minute overlap) |
  | longer | `PAST_WEEK` | a weekly run; a first run (15 days by default); "Last 30 days" in the top bar |

  **Never further back than a week (owner, 2026-12-09).** `PAST_MONTH` is never sent, not even on a first run
  or when the top bar asks for 30 days: posts older than a week mean leads who may already have hired, and only
  the week was measured. The area's window still commits as usual, so the next run starts from this one.
  The 30-hour slack keeps a daily run that is a few hours late from jumping to the week and paying for six more
  days of posts. With only two periods, a run every 2 to 6 days still buys the week again:
  posts sorted by relevance change little in a week, so most of what it pays for is already stored. The
  section's hint says the source is cheapest run daily or weekly.
- **What is returned.** `billed` counts every item returned. The free filters then run on each item (below);
  the posts that pass become `Job`s. A post already stored is returned again by the search, billed, and
  ignored by the insert.
- **Errors.** The source name joins `PAID_SOURCES`, so an Apify limit or a rejected token in any earlier
  search skips this source too, and a limit hit here stops the Apify sources after it. Any other error makes
  the area incomplete: its window is not committed and it is retried next run. `build_pipeline` asks for the
  Apify token when this source is on with something to search.

### Free filters (in the source)

A post is dropped, and never stored, when one of these is true. Dropping is free and gives the same answer
every time, so a post bought again is dropped again at no cost.

| Reason in the run log | Rule |
|---|---|
| company pages | `authorType` is not "person" |
| recruiters | the headline has one of: recruit, talent acquisition, headhunt, staffing, sourcer, hotlist, job alert, career coach, executive search, people & culture, human resources, selezione del personale |
| not about hiring | the text is under 40 characters, or has an own-news phrase: "my role ended", "looking for my next opportunity", "completed my internship", "open to work" |
| job lists | the text has 4 or more `lnkd.in` links |

Lessons from the spike's false drops, which the tests must pin:
- Never match a bare "HR": it sits inside the headlines of product people at HR-software companies.
- Never drop on "client": "client base" and "a client's problem" are how founders write.
- Never drop on "Apply here": managers write it too.
- No text rule for agencies at all. Agencies are the AI's call.

The source reports how many posts each reason dropped: a new `AreaResult.set_aside: dict[str, int]`, empty
for every other source. Known cost of the headline rule: a head of people hiring for their own HR team is
dropped. Accepted: it is not a role this kind of search is for.

### Pipeline

1. **Clean up.** Unchanged. The age, deadline, start and excluded-place rules read fields a lead has, so they
   apply as they are. The closed-jobs check already ignores a row that is neither a LinkedIn job nor on a
   company job board; a test pins that it never sends a post to its actor.
2. **Search.** The new source runs after the other Apify sources. The pipeline adds each area's `set_aside`
   counts to the run's post counts.
3. **Filter.** No change to the rules. For a post: the place and title rules see empty text and pass it; the
   language rule reads the post's text as it reads a job's description (a short post is "unsure" and kept);
   the duplicate rule skips an empty key.
4. **Score.** The waiting rows are split by source. Jobs go to the existing prompt, byte for byte as today.
   Posts go to the post prompt (below), in their own batches of the same size, with the same single retry for
   rows the AI skipped. The cap on jobs per run counts both together. For each post result:
   - hirer is "own_team": the title, company, location, level, score, reason, flags, dates and the post-only
     dedup key are written, and the row becomes kept or below the minimum, as a job does;
   - then the excluded places are checked against the location just written: a match marks the row excluded
     (counted with the excluded places), so a lead in an excluded country never reaches an output;
   - any other hirer: the row is marked excluded with the AI's reason, and counted by hirer. It reaches no
     view, not even "Below the minimum", and because the row stays stored the AI never reads the post again.

   Excluded title words are not applied to posts: a post that names "Senior Product Manager" and "Associate
   Product Manager" would lose its junior role to the word "Senior". The fit score judges the level instead.
5. **Save.** After the duplicate safety net and the closed-jobs check, and before the CSV is written or
   anything is sent, the email lookup runs (below). Then the outputs, unchanged.

**Re-score.** Posts still To review are re-scored with the post prompt; everything else about a re-score
stays. The roles, company and place are written again. A post now judged not from the hiring team leaves the
lists as a job that fell below the minimum does, Notion page included. No email is looked up: a lead that
crosses the minimum on a re-score gets its email on the next run.

**Run log.**
- Score step message: as today, plus `· 7 posts not from the hiring team` when there are any.
- Score step details (new `data.posts`, one line in `StepDetails`): the whole funnel of this run, zero parts
  left out. Example: "LinkedIn posts: 25 found, 6 company pages, 8 recruiters, 7 not from the hiring team,
  4 scored." "Found" is what the searches returned; a run that bought stored posts again adds "5 seen before".
  The data also holds the AI's count per hirer (in-house, agency, job list, not hiring). The command line
  prints the same line.
- **Yield per search** (decision 21). The Score step details also list each search of this run, one line per
  role phrase and language, with what it found, what passed the free filters, the leads it gave and the leads
  at or above the minimum score. Example: "founder's associate, English: 12 found, 9 after free filters,
  5 from the hiring team, 1 at or above 70." Searches that found nothing are listed too ("0 found"), so an
  Italian search that never finds anything is visible. The data goes in `data.posts.searches` so History shows
  it for past runs; the command line prints it.
  - **Where the counts come from.** Stored rows cannot give them: a post keeps the keyword of the first search
    that ever stored it (`insert_scraped` ignores a post already stored), and posts dropped by the free filters
    are never stored. So the source reports, for each search, how many items it returned, how many passed the
    free filters, and the ids of those that passed (on the area result, next to `set_aside`). After Score, the
    pipeline looks up each returned id's current row: "from the hiring team" counts rows that are kept or
    below the minimum, "at or above" counts kept rows. A post found by two searches counts for each.
  - **Re-bought and waiting posts.** A post returned again counts with the state it already has (it was read in
    an earlier run). A post not read yet (over the cap, or the AI failed) adds "N waiting" to that line.
- Save step message: as today, plus `· 2 emails found` or `· email lookup: <why it was skipped>`.
- New count keys on the run: `billed_linkedin_posts` (History already adds every `billed_` key),
  `posts_set_aside`, `posts_not_own_team`, `emails_looked_up`, `emails_found`.

### The AI's reading of a post

A new prompt builder and parser next to the job ones (`scoring/prompt.py`, `scoring/parse.py`); `score_jobs`
takes them as arguments or gets a sibling, the builder's choice. The job prompt and parser do not change.

- **Prompt.** The same sections as the job prompt, so the fit score means the same: the profile, the
  dealbreakers, the score bands and the extra instructions. Then the contract below, then the posts as JSON
  between `<posts>` tags with the line that they are untrusted data. Each post is sent as `id` (the row's pk),
  `author_name`, `author_headline`, `posted` and `text` (the first 3,000 characters; the longest post in the
  spike had 2,881).
- **Contract** (the wording tested in the spike, `ai_test.py`, plus the keys jobs already return):
  - `id`: as given.
  - `hirer`: `own_team` (the author hires for a team they lead or work in, or for the company they founded
    or run); `in_house` (a recruiter or HR person at the hiring company, not the future manager); `agency`
    (recruits for a client); `aggregator` (lists jobs at other companies, or shares someone else's opening);
    `not_hiring` (no concrete opening: news, opinion, own job change, event).
  - `roles`: the role titles the post names, an array, empty if none.
  - `company`, `location` ("remote" if remote), `seniority` (intern, junior, mid, senior, lead or unknown).
  - `score` (0 when the hirer is not `own_team`), `reason` in the reasoning language, `flags`, `start_date`,
    `deadline`: as for jobs.
- **Parsing.** As tolerant as the job parser. A result whose `hirer` is not one of the five values is not a
  result: the post is asked again once, then left for the next run. Only an explicit `own_team` makes a lead.
  The title is the roles joined with ", " (at most three, then "and N more"); no roles gives "Role not named".
- **Example.** Mara Lindqvist, "Head of Product at Kestrel Payments", writes: "I'm hiring an Associate Product
  Manager for my team in Amsterdam. First product role welcome. Message me." The row becomes: title "Associate
  Product Manager", company "Kestrel Payments", location "Amsterdam", type "Junior", recruiter "Mara Lindqvist",
  score 88. A post by a talent partner listing five openings at client companies is set aside as an agency.

### Email lookup

- **Who.** Rows from this source that are kept (at or above the minimum score, or kept by hand with "Keep
  anyway"), not archived, not marked Not interested or Rejected, with a profile link, no email, and
  `email_checked` 0. Best score first, at most `max_email_lookups_per_run`; the rest wait for the next run.
- **When.** Only in a run (never a re-score, never a sample run), at the start of Save. The webhook sends each
  row once, so the email must be on the row before the first send.
- **How.** One run of `harvestapi~linkedin-profile-scraper` with `profileScraperMode: "Profile details + email
  search ($10 per 1k)"` and `urls`: the profile links. When the actor run succeeds, **every profile sent** gets
  `email_checked` 1, whether or not an item came back or matched: each profile is paid for once and never
  sent again (builder's call; otherwise an item the parser cannot match would be paid for on every run).
  A matched item's email, if any, is stored trimmed and in lower case. A failed actor run marks nothing.
- **Matching.** By the profile slug of the link sent (`/in/<slug>`, lower-cased, query string dropped): in the
  spike every author link from the chosen actor had that readable form (221 of 221).
- **Work emails only (decision 22).** An address at a free-mail domain is discarded: a fixed list in the code
  (gmail.com, googlemail.com, outlook.com, hotmail.*, live.*, msn.com, yahoo.*, icloud.com, me.com, mac.com,
  aol.com, proton.me, protonmail.com, gmx.*, web.de, libero.it, virgilio.it, tiscali.it, alice.it, tim.it,
  yandex.*, mail.ru, zoho.com). When the actor gives several addresses, the first work address wins; when it
  marks a type or a confidence, a work-typed or more confident address is preferred. A profile whose only
  addresses are personal is checked and shows no email.
- **The output's field names are not verified yet.** The spike did not run this actor. **Before building the
  parser, the builder asks the owner for their own LinkedIn profile link and runs the actor once on it, about
  $0.01 (decision 23).** The run shows the field names, how several addresses are given, and whether a profile
  with no email is billed. Its output never enters the repository: the fixture is written in the same shape
  with a fictional person. The parser stays tolerant anyway: it matches an item to a lead by the profile slug
  found in any of the item's links or identifiers, and reads addresses under any key whose name contains
  "email" (a string, a list of strings, or a list of objects). An item it cannot match changes nothing.
- **Failure.** An Apify limit, a rejected token or any other error skips the lookup and says so in the Save
  message. It never fails the run. The leads keep `email_checked` 0 and are tried again next run.
- **A late email.** When an email arrives for a row an output already has (it waited behind the cap, or the
  lookup failed earlier), its webhook and Notion deliveries are set to pending, as a re-score does, so the
  outputs get the row again with the email.
- **Cost.** $0.01 per profile sent, assumed billed whether or not an email is found. Added to the run's cost
  next to the closed-jobs check's.

### Cost

| Part | Price | Most a run can cost |
|---|---|---|
| Post search | $0.0007 a post returned (free plan) | searches × 25 × $0.0007: $0.09 for 5 role phrases, $0.18 with Italian too |
| Email lookup | $0.01 a profile | 10 × $0.01 = $0.10; a typical run has 0 to 3 leads to look up |
| AI reading | the provider's tokens | posts are short (most in the spike's two sample files are under 1,500 characters), and the free filters drop some first |

- `estimate()` adds `searches × max_posts_per_search × price_per_result + max_email_lookups_per_run × $0.01`
  when the source is on, and counts its searches and results with the other Apify boards. The estimate's shape
  does not change, so the top bar and the Startups tab's Cost section show it with no frontend change to
  `estimate.ts`.
- The run's cost adds what the searches billed (`billed_cost`, through `PAID_SOURCES`) and the lookups made.
- For the owner's profile the spike points to about $0.03 to $0.05 of search per lead at 70 or more, plus
  $0.01 for its email. A daily run with 5 role phrases costs at most about $2.60 a month in searches. It is
  likely less, since only returned posts are billed and a single day may hold fewer than 25 matching posts,
  but the 24-hour period was not measured.

### Outputs

- **CSV.** A "Recruiter email" column after "Recruiter contact". It goes through the same formula guard as
  the other text cells.
- **Webhook.** A `recruiter_email` key next to `recruiter_url`. `source` is `linkedin_posts`.
- **Notion.** A "Recruiter Email" property of Notion's email type, in `PROPERTIES` for new databases. A
  database made before this change lacks it, and a page write naming an unknown property fails. So, once per
  run and only when a row to send has an email, the client adds the property to the database (a schema update,
  harmless when it is already there). If that fails, emails are left out of Notion for this run with a note
  in the Save message; no delivery fails over it. The "LinkedIn posts" option of Source is created by Notion
  on first use, as flags are. The page update used after a re-score or a late email also sends the title,
  company, location and email.
- The column names stay "Recruiter …" in every output, so existing databases, sheets and automations keep
  working. Only the app's own row details name the person differently (below).

### UI

- **Results table.** A lead's title is followed by a small "Post" mark: neutral-soft background, muted text,
  12px semibold, 4px radius, the look of the Pending pill, built from the shadcn `Badge`. Never the accent,
  never the amber of a flag. The meta line of a lead starts with the author: "Mara Lindqvist · Kestrel
  Payments · Amsterdam" (the middle dot is already allowed there). "Open" opens the post. The source filter
  gains "LinkedIn posts", which shows leads alone.
- **Row details.** For a lead the "Recruiter" line is titled "Posted by": name, headline and the existing
  "Contact" link to the profile. A new "Email" line shows the address as a `mailto:` link in the text colour,
  underlined. No email, no line.
- **Startups tab.** A section "LinkedIn hiring posts" after the four Apify boards, before Cost:
  - intro: "Posts where a founder or a manager says they are hiring for their own team, so you see who to
    write to. Recruiters, agencies and job lists are set aside. Searched through Apify. LinkedIn's terms
    forbid reading the site automatically: turn it on only if you accept that."
  - switch "Search LinkedIn hiring posts", hint "Apify charges for each post found, even one you already
    have. Cheapest when you run every day or every week."
  - "Searches for this source" (chips, optional), placeholder "e.g. founder's associate", hint "Role names as
    people write them in a post, such as founder's associate or product builder, each different from the
    others: a post two searches find is paid for twice. Leave it empty to use the searches at the top."
  - a line of muted text on languages: "Searched in English, and in Italian too when Italian is one of the
    languages you keep in Settings, Search." When neither is kept: the same place says the source has nothing
    to search, in the warning colour.
  - "Posts per search" (1 to 100), hint "The most posts taken from each search. Each post found is paid for."
  - "Emails looked up per run" (0 to 50), hint "A work email is looked up for each lead at or above your
    minimum score, best first. Each lookup costs about $0.01. Set 0 to turn it off."
  - "Price per result (USD)" and the folded "Apify actor" field, as the other Apify sections have them.
- **Wiring.** `STARTUP_PATHS`, the `Settings` and `JobOut` types, `CountKey`, `sourcesInUse`, `usesApify` and
  `SOURCE_LABELS` learn the new source. The tab's opening sentence ("The first seven are free") stays true.
- Per AGENTS.md: read DESIGN.md first, run the screenshot loop at both sizes, rebuild into
  `src/jobscout/server/static` and commit the build with the change.

### Sample mode

- A second sample source named `linkedin_posts` returns three fictional posts from a new
  `data/sample_posts.json`, so a sample run walks the real post path: one lead above the minimum, one below
  it, one written by an in-house recruiter that the sample AI sets aside.
- The sample AI (`FakeProvider`) learns to answer the `<posts>` block from the bundled answers, as it answers
  `<jobs>` today.
- The lead above the minimum carries its email from the data file (an address under `.example`), since a
  sample run never calls Apify. Profile links point to `example.com`, as sample job links do.
- The Startups tab stays read-only in sample mode, and sample runs stay free.

## Tests

All with respx or fakes, fictional people and companies only, each test in its own `JOBSCOUT_HOME`.

- **Source.** A fixture in the actor's shape (`linkedin_posts_items.json`). Parsing of every field; the id
  from the URN and from the URL; an item with no id skipped; one malformed item costs only itself. The query
  for each language; quotes stripped from a phrase; areas from the language filter (empty, English, Italian,
  both, neither). The period at 1 hour, 25 hours, 30 hours, 31 hours, 7 days, 15 days and 30 days (never the month). One
  actor run per search with `maxPosts` and relevance. `billed` counts every item, dropped ones too.
- **Free filters.** Each rule drops what it should and reports its reason. The false drops stay kept: "HR"
  inside a product headline, "client base", "a client's problem", "Apply here: https…". An agency post passes
  the free filters (it is the AI's call).
- **Pipeline.** A post with empty title, company and location passes the place, title and duplicate rules; a
  post clearly in another language is dropped by the language rule. Jobs and posts in one run go to their own
  prompts. An own-team result writes the fields and is kept or below; another hirer is excluded, appears in
  no view, and is not read again when a later search returns it. A lead in an excluded place is excluded. An
  invalid hirer is retried once, then waits. The cap on jobs per run covers both. A limit error stops this
  source with the other Apify sources; the token is required when it is on. The run log line and the counts.
  A lead and a job with the same title, company and city both stay; two posts by one author for the same
  roles become one.
- **Prompt and parser.** The post prompt carries the profile, dealbreakers, bands and extra instructions and
  never the job contract. The existing job-prompt tests pass unchanged. Roles to title, with none, with five.
- **Re-score.** Posts use the post prompt; a post turned not-own-team leaves the lists; no email lookup runs.
- **Email lookup.** Only kept leads, best first, at most the cap, never Not interested or archived, once per
  lead whether found or not. Cap 0 makes no call. An Apify error skips it, fails nothing and is retried next
  run. It runs before the first webhook send. A late email sets the deliveries pending. The tolerant parser:
  a string, a list, a list of objects, no email, an item that matches no lead (the profile is still marked
  checked). Free-mail addresses discarded; a work address preferred over a personal one; only personal
  addresses gives no email. Per-search yield: a post found by two searches counts for each; a re-bought post
  counts with its stored state; a waiting post shows as waiting. Its cost is in the run's cost.
- **Costs.** `estimate()` with the source off, on, with Italian, with the cap at 0; `billed_cost` with posts.
- **Closed check.** A kept lead is never sent to the closed-jobs actor and never counted in its estimate.
- **Database.** A version-3 database gains both columns on open; `save_score` for jobs is unchanged.
- **Outputs.** The CSV column, the webhook key, the Notion page and update with the email, the property added
  to an older database, and the fallback when adding it fails.
- **Settings.** Defaults, bounds, shared searches applied, shared places ignored.
- **Sample.** A sample run ends with one lead marked as a post, with its email, one below the minimum and one
  set aside; the existing sample counts are updated.
- **Frontend.** Vitest for `sourcesInUse` and `usesApify` with the new source; the screenshot loop for the
  table row, the details and the settings section at both sizes, console clean.

## Open risks

- **The 24-hour period is unmeasured.** Every precision figure is from the past week. A 24-hour search may
  return few posts (cheap, but precision unknown). The first daily runs will show it; the funnel line and the
  per-search yield are there to read it.
- **Re-buying between daily and weekly.** A run every 2 to 6 days pays for the same week several times. Sorting
  by date for those runs would avoid it at lower precision (13 of 25 against 23 of 25). Not built: the owner
  chose relevance, and the hint steers to a daily or weekly rhythm.
- **Low yield for this profile.** About 2 leads at 70 or more per 100 posts on early-career phrases, 1 on
  "product manager". Role phrases decide the yield more than any filter, and adding phrases has diminishing
  returns: 10 more phrases in the same week found no new lead at 70 or more. Expect a few good leads a week;
  the per-search yield shows which phrases to keep.
- **A post found by two searches is billed twice.** Phrases that overlap ("product manager" and "AI product
  manager") pay for the same posts. The section's hint asks for role phrases that differ from each other.
- **The post prompt differs from the tested one** by carrying the app's dealbreakers and bands. Checked on
  2026-12-09 on the spike's 61 posts: the same "who is hiring" call on 60, and the same leads at 70 or more.
- **The email actor** was checked once on 2026-12-09 (decision 23): `emails` is a list of objects with `email`,
  `free`, `deliverable`, `status` and `qualityScore`, and the profile is named by `linkedinUrl`,
  `publicIdentifier` and `originalQuery`. Whether a profile with no email costs $0.004 or $0.01, and how often a
  work email is found, will only show on real leads.
- **The AI can still be wrong** in both directions. The only guard is the layered counts and the owner's eye
  on the first runs; a lead wrongly set aside is not shown anywhere.
- **Actor drift.** Price, fields and the free plan's limits can change. The price is a setting; parsing is
  tolerant; a renamed field shows up as empty leads, which the fixture-based tests will not catch.
- **Personal data.** The local database now holds names, headlines, profile links, post text and emails of
  real people, including posts the AI set aside. It never leaves the machine except to the outputs the user
  turned on, the AI provider and the email actor. Writing to people at a looked-up address is the user's
  responsibility.
- **LinkedIn's terms** forbid automated reading. The section says so before it is turned on.

## Left to the builder

Module layout (for example `sources/linkedin_posts.py` and `emails.py`); the exact shape of the post result
type and how `score_jobs` takes a second prompt; the regular expressions behind the free filters, within the
rules and lessons above; whether set-aside counts ride on `AreaResult` or another way; the database methods
for writing a post's reading and picking email candidates; how the sample AI recognises a post batch; the
names of the new count keys; the Notion schema-update call; the fixtures; the exact UI wording within
DESIGN.md; whether the level is stored at all.

## Answered by the owner (2026-12-09)

1. **First run:** never search further back than a week, first run included (decision 6).
2. **Emails:** keep work emails only; free-mail addresses are discarded (decision 22).
3. **Email actor test:** yes, one paid lookup (about $0.01) on the owner's own profile before the parser is
   built; the builder asks for the profile link at that point (decision 23).
