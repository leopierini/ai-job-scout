import type { JobOut } from "@/api/types"

export type SortKey = "score" | "posted" | "starts"
export type SortDir = "asc" | "desc"

export interface JobFilter {
  /** All words must match across role, company, location or contact, ignoring case and accents. */
  text: string
  /** "all", or a job's source such as "linkedin" or "indeed". */
  source: string
  /** Jobs scoring below this (or unscored) are hidden; null shows every job. */
  minScore: number | null
}

function sortValue(job: JobOut, key: SortKey): number | string | null {
  if (key === "score") return job.score
  const value = key === "posted" ? job.posted : job.start_date
  return value ? value : null
}

/** A sorted copy. Jobs without the value (no score, no date) always come last, in either direction. */
export function sortJobs(jobs: JobOut[], key: SortKey, dir: SortDir): JobOut[] {
  const sign = dir === "asc" ? 1 : -1
  return [...jobs].sort((a, b) => {
    const va = sortValue(a, key)
    const vb = sortValue(b, key)
    if (va === null || vb === null) return va === vb ? 0 : va === null ? 1 : -1
    if (va < vb) return -sign
    if (va > vb) return sign
    return 0
  })
}

function searchText(value: string) {
  return value.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase()
}

export function filterJobs(jobs: JobOut[], { text, source, minScore }: JobFilter): JobOut[] {
  const words = searchText(text).split(/\s+/).filter(Boolean)
  return jobs.filter((j) => {
    if (source !== "all" && j.source !== source) return false
    if (minScore !== null && (j.score === null || j.score < minScore)) return false
    if (!words.length) return true
    const haystack = searchText([j.title, j.company, j.location, j.recruiter].join(" "))
    return words.every((word) => haystack.includes(word))
  })
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

/** "2027-09-01" → "Sep 2027"; "" when there is no date. */
export function monthYear(iso: string): string {
  const match = /^(\d{4})-(\d{2})/.exec(iso)
  const month = match ? MONTHS[Number(match[2]) - 1] : undefined
  return match && month ? `${month} ${match[1]}` : ""
}

/** "2026-11-14" → "14 Nov 2026"; "" when there is no date. */
export function fullDay(iso: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso)
  const month = match ? MONTHS[Number(match[2]) - 1] : undefined
  return match && month ? `${Number(match[3])} ${month} ${match[1]}` : ""
}

/** How each job source is named; the same names as `SOURCE_LABELS` in jobscout/models.py. */
export const SOURCE_LABELS: Record<string, string> = {
  linkedin: "LinkedIn",
  indeed: "Indeed",
  builtineurope: "Built in Europe",
  jobgether: "Jobgether",
  remotive: "Remotive",
  himalayas: "Himalayas",
  remoteok: "Remote OK",
  vcboards: "VC job boards",
  careers: "Career pages",
  wttj: "Welcome to the Jungle",
  wellfound: "Wellfound",
  yc: "Y Combinator",
  atsindex: "Company job boards",
  linkedin_posts: "LinkedIn posts",
  sample: "Sample",
}

/** The source of LinkedIn hiring posts: a row from it is a lead (a person hiring), not a job posting. */
export const POST_SOURCE = "linkedin_posts"

/** True when the row is a LinkedIn hiring post rather than a job posting. */
export function isPost(job: JobOut): boolean {
  return job.source === POST_SOURCE
}

export function sourceLabel(source: string): string {
  return SOURCE_LABELS[source] ?? source
}
