import { describe, expect, test } from "vitest"

import { funnelText, postLanguages, yieldLines } from "./posts"

describe("postLanguages", () => {
  test("English alone when no language is chosen", () => {
    expect(postLanguages([])).toEqual(["en"])
  })

  test("English, Italian, both or neither, always English first", () => {
    expect(postLanguages(["en"])).toEqual(["en"])
    expect(postLanguages(["it"])).toEqual(["it"])
    expect(postLanguages(["it", "de", "en"])).toEqual(["en", "it"])
    expect(postLanguages(["de"])).toEqual([])
    expect(postLanguages(["de", "fr"])).toEqual([])
  })
})

function posts(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    found: 25,
    set_aside: { recruiters: 8, "company pages": 6 },
    seen_before: 0,
    not_own_team: { in_house: 2, agency: 3, aggregator: 2, not_hiring: 0 },
    scored: 4,
    searches: [],
    ...extra,
  }
}

describe("funnelText", () => {
  test("the spec's example", () => {
    expect(funnelText(posts())).toBe(
      "LinkedIn posts: 25 found, 6 company pages, 8 recruiters, 7 not from the hiring team, 4 scored",
    )
  })

  test("reasons in order, seen before, singulars", () => {
    const data = posts({
      found: 12,
      set_aside: { "job lists": 1, "not about hiring": 2, recruiters: 1, "company pages": 1 },
      seen_before: 5,
      not_own_team: { agency: 1 },
      scored: 0,
    })
    expect(funnelText(data)).toBe(
      "LinkedIn posts: 12 found, 1 company page, 1 recruiter, 2 not about hiring, 1 job list, 5 seen before," +
        " 1 not from the hiring team, 0 scored",
    )
  })

  test("zero parts are left out, but scored is always said", () => {
    const data = posts({ found: 0, set_aside: { recruiters: 0 }, not_own_team: { agency: 0 }, scored: 0 })
    expect(funnelText(data)).toBe("LinkedIn posts: 0 found, 0 scored")
  })

  test("an unknown reason comes after the known ones, as it is", () => {
    expect(funnelText(posts({ set_aside: { "too short": 2, recruiters: 1 }, not_own_team: {} }))).toBe(
      "LinkedIn posts: 25 found, 1 recruiter, 2 too short, 4 scored",
    )
  })

  test("missing fields count as zero; no data gives null", () => {
    expect(funnelText({})).toBe("LinkedIn posts: 0 found, 0 scored")
    expect(funnelText({ found: 3, set_aside: null, not_own_team: "x" })).toBe("LinkedIn posts: 3 found, 0 scored")
    expect(funnelText(undefined)).toBeNull()
    expect(funnelText(null)).toBeNull()
    expect(funnelText([1, 2])).toBeNull()
    expect(funnelText("posts")).toBeNull()
  })
})

function entry(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    phrase: "founder's associate",
    language: "en",
    found: 12,
    passed: 9,
    from_team: 5,
    at_or_above: 1,
    waiting: 0,
    min_score: 70,
    ...extra,
  }
}

describe("yieldLines", () => {
  test("the spec's example", () => {
    expect(yieldLines(posts({ searches: [entry()] }))).toEqual([
      "founder's associate, English: 12 found, 9 after free filters, 5 from the hiring team, 1 at or above 70",
    ])
  })

  test("waiting posts and Italian", () => {
    expect(yieldLines(posts({ searches: [entry({ language: "it", waiting: 2, min_score: 60 })] }))).toEqual([
      "founder's associate, Italian: 12 found, 9 after free filters, 5 from the hiring team, 1 at or above 60," +
        " 2 waiting",
    ])
  })

  test("a search that found nothing says only 0 found", () => {
    const empty = entry({ phrase: "product builder", language: "it", found: 0, passed: 0, from_team: 0, at_or_above: 0 })
    expect(yieldLines(posts({ searches: [entry(), empty] }))).toEqual([
      "founder's associate, English: 12 found, 9 after free filters, 5 from the hiring team, 1 at or above 70",
      "product builder, Italian: 0 found",
    ])
  })

  test("tolerant of missing data", () => {
    expect(yieldLines(undefined)).toEqual([])
    expect(yieldLines(null)).toEqual([])
    expect(yieldLines({})).toEqual([])
    expect(yieldLines({ searches: "x" })).toEqual([])
    expect(yieldLines({ searches: [null, 3, { phrase: "analyst", language: "de" }] })).toEqual(["analyst, de: 0 found"])
  })
})
