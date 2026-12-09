// LinkedIn hiring posts: the languages searched, and the Score step's run log lines. These mirror
// `languages_for` in jobscout/sources/linkedin_posts.py and `funnel_line` / `yield_line` in jobscout/_posts.py.

export type PostLanguage = "en" | "it"

/** Each language the source can search, in the order searched, with its name. */
const LANGUAGE_NAMES: Record<PostLanguage, string> = { en: "English", it: "Italian" }

/** The languages to search for the posting languages kept in Settings, Search: English alone when none are kept. */
export function postLanguages(kept: readonly string[]): PostLanguage[] {
  if (kept.length === 0) return ["en"]
  return (Object.keys(LANGUAGE_NAMES) as PostLanguage[]).filter((code) => kept.includes(code))
}

/** Free-filter reasons in the order the funnel names them, each as [one, many]. */
const SET_ASIDE_WORDS: Record<string, [string, string]> = {
  "company pages": ["company page", "company pages"],
  recruiters: ["recruiter", "recruiters"],
  "not about hiring": ["not about hiring", "not about hiring"],
  "job lists": ["job list", "job lists"],
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null
}

function count(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0
}

function text(value: unknown): string {
  return typeof value === "string" ? value : ""
}

/**
 * "LinkedIn posts: 25 found, 6 company pages, 8 recruiters, 7 not from the hiring team, 4 scored": what the run's
 * searches found and where it went, zero parts left out (but "scored" always said). Null when there is no data.
 */
export function funnelText(data: unknown): string | null {
  const posts = asRecord(data)
  if (!posts) return null
  const parts = [`${count(posts.found)} found`]
  const setAside = asRecord(posts.set_aside) ?? {}
  const reasons = [...Object.keys(SET_ASIDE_WORDS), ...Object.keys(setAside).filter((r) => !Object.hasOwn(SET_ASIDE_WORDS, r))]
  for (const reason of reasons) {
    const n = count(setAside[reason])
    if (!n) continue
    const [one, many] = Object.hasOwn(SET_ASIDE_WORDS, reason) ? SET_ASIDE_WORDS[reason] : [reason, reason]
    parts.push(`${n} ${n === 1 ? one : many}`)
  }
  const seen = count(posts.seen_before)
  if (seen) parts.push(`${seen} seen before`)
  const notOwn = Object.values(asRecord(posts.not_own_team) ?? {}).reduce<number>((sum, n) => sum + count(n), 0)
  if (notOwn) parts.push(`${notOwn} not from the hiring team`)
  parts.push(`${count(posts.scored)} scored`)
  return `LinkedIn posts: ${parts.join(", ")}`
}

/**
 * "founder's associate, English: 12 found, 9 after free filters, 5 from the hiring team, 1 at or above 70" for each
 * search, plus ", N waiting" for posts not read yet; a search that found nothing says only "0 found".
 */
export function yieldLines(data: unknown): string[] {
  const searches = asRecord(data)?.searches
  if (!Array.isArray(searches)) return []
  return searches.flatMap((item) => {
    const entry = asRecord(item)
    if (!entry) return []
    const code = text(entry.language)
    const language = Object.hasOwn(LANGUAGE_NAMES, code) ? LANGUAGE_NAMES[code as PostLanguage] : code
    const found = count(entry.found)
    const head = `${text(entry.phrase)}, ${language}: ${found} found`
    if (!found) return [head]
    let line =
      `${head}, ${count(entry.passed)} after free filters, ${count(entry.from_team)} from the hiring team,` +
      ` ${count(entry.at_or_above)} at or above ${count(entry.min_score)}`
    const waiting = count(entry.waiting)
    if (waiting) line += `, ${waiting} waiting`
    return [line]
  })
}
