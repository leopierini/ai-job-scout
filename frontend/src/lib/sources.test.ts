import { describe, expect, test } from "vitest"

import type { PostingLanguage, Settings } from "@/api/types"
import { OFF_STARTUP_SOURCES } from "@/lib/test-settings"
import { queriesFor, sourcesInUse, sourcesText, usesApify } from "./sources"

function settings(): Settings {
  return {
    linkedin: { enabled: false, actor: "a", keywords: [], regions: [], cap_per_keyword: 25, sort_by: "DD", scrape_company: true, price_per_result: 0.002 },
    indeed: { enabled: false, actor: "b", countries: [], queries: [], job_types: ["internship"], max_rows_per_query: 20, price_per_result: 0.005 },
    ...OFF_STARTUP_SOURCES,
    windows: { default_days: 15, overlap_minutes: 60 },
    filters: { excluded_countries: [], excluded_cities: [], excluded_title_words: [], languages: [] },
    scoring: { provider: "claude_code", model: "sonnet", min_score: 70, send_below_threshold: false, reasoning_language: "English", batch_size: 10, max_jobs_per_run: null, bands: "", dealbreakers: [], extra_instructions: "" },
    cleanup: { enabled: true, deadline_passed: true, start_too_early: true, too_old: true, excluded_place: true, closed: true, earliest_start: null, max_age_days: 60, interested_exempt_from_age: true },
    outputs: { csv: { enabled: false, path: "", auto_export: true }, webhook: { enabled: false, url: "" }, notion: { enabled: false, parent_page_id: "", database_id: "" } },
    ui: { setup_complete: true, headline: "", columns: ["score", "role"], default_sort: "score" },
  }
}

/** LinkedIn hiring posts on or off, with its own searches and the languages kept in Settings, Search. */
function withPosts(
  enabled: boolean,
  { queries = [], shared = [], languages = [] }: { queries?: string[]; shared?: string[]; languages?: PostingLanguage[] } = {},
): Settings {
  const s = settings()
  return {
    ...s,
    startup_queries: shared,
    linkedin_posts: { ...s.linkedin_posts, enabled, queries },
    filters: { ...s.filters, languages },
  }
}

describe("LinkedIn hiring posts", () => {
  test("on with its own searches: in use and needs Apify", () => {
    const s = withPosts(true, { queries: ["founder's associate"] })
    expect(sourcesInUse(s)).toEqual(["linkedin_posts"])
    expect(usesApify(s)).toBe(true)
    expect(sourcesText(s)).toBe("LinkedIn posts")
  })

  test("on with only the shared searches: uses them", () => {
    const s = withPosts(true, { shared: ["product builder"], languages: ["it"] })
    expect(queriesFor(s, "linkedin_posts")).toEqual(["product builder"])
    expect(sourcesInUse(s)).toEqual(["linkedin_posts"])
    expect(usesApify(s)).toBe(true)
  })

  test("off: not in use and no Apify", () => {
    const s = withPosts(false, { queries: ["founder's associate"] })
    expect(sourcesInUse(s)).toEqual([])
    expect(usesApify(s)).toBe(false)
  })

  test("on with nothing to search: not in use", () => {
    const s = withPosts(true)
    expect(sourcesInUse(s)).toEqual([])
    expect(usesApify(s)).toBe(false)
  })

  test("on, but only languages it can't search (German): nothing to search", () => {
    const s = withPosts(true, { queries: ["founder's associate"], languages: ["de"] })
    expect(sourcesInUse(s)).toEqual([])
    expect(usesApify(s)).toBe(false)
  })

  test("comes after the Apify boards", () => {
    const s = withPosts(true, { shared: ["analyst"] })
    const both = { ...s, wttj: { ...s.wttj, enabled: true } }
    expect(sourcesInUse(both)).toEqual(["wttj", "linkedin_posts"])
  })
})
