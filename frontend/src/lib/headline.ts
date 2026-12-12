import type { Settings } from "@/api/types"
import { queriesFor } from "@/lib/sources"

/** The window select's values: "last" is "since the last run" (window_days null). */
export const WINDOWS = [
  { value: "last", label: "Since last run", days: null },
  { value: "1", label: "Last 24 hours", days: 1 },
  { value: "7", label: "Last 7 days", days: 7 },
  { value: "30", label: "Last 30 days", days: 30 },
] as const
export type WindowValue = (typeof WINDOWS)[number]["value"]

/** The saved headline, or the first two keywords and the places searched. */
export function headlineFor(settings: Settings): string {
  if (settings.ui.headline.trim()) return settings.ui.headline.trim()
  const { linkedin, indeed } = settings
  const others = (
    [
      "builtineurope",
      "jobgether",
      "remotive",
      "himalayas",
      "remoteok",
      "wttj",
      "wellfound",
      "yc",
      "atsindex",
      "linkedin_posts",
    ] as const
  )
    .filter((name) => settings[name].enabled)
    .map((name) => queriesFor(settings, name))
  const keywords = linkedin.enabled
    ? linkedin.keywords
    : indeed.enabled
      ? indeed.queries
      : (others.find((q) => q.length > 0) ?? [])
  const places = [
    ...(linkedin.enabled ? linkedin.regions.map((r) => r.name) : []),
    ...(indeed.enabled ? indeed.countries.map((c) => c.toUpperCase()) : []),
  ]
  return [...keywords.slice(0, 2), ...new Set(places)].join(" · ")
}
