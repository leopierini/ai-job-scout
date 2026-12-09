import { TriangleAlertIcon } from "lucide-react"

import type { LinkedInPostsSettings, PostingLanguage } from "@/api/types"
import { ChipsInput } from "@/components/ChipsInput"
import { Section } from "@/components/Section"
import { postLanguages } from "@/lib/posts"
import { ActorField, NumberField, SwitchRow } from "./shared"

const LINK =
  "rounded-sm font-medium text-foreground underline underline-offset-4 outline-none focus-visible:ring-3 focus-visible:ring-ring"

/** "Settings, Search", as a link to that tab (where the posting languages are kept). */
function SearchTabLink() {
  return (
    <a href="#/settings/search" className={LINK}>
      Settings, Search
    </a>
  )
}

/** Which languages the posts are searched in, or, in the warning colour, that there is none to search in. */
function LanguagesLine({ languages }: { languages: PostingLanguage[] }) {
  if (postLanguages(languages).length === 0) {
    return (
      <p className="flex items-start gap-2 text-13 text-warn">
        <TriangleAlertIcon className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
        <span>
          Nothing to search: posts are searched only in English and Italian, and neither is one of the languages you
          keep in <SearchTabLink />.
        </span>
      </p>
    )
  }
  return (
    <p className="text-13 text-muted-foreground">
      Searched in English, and in Italian too when Italian is one of the languages you keep in <SearchTabLink />.
    </p>
  )
}

/** The Startups tab's section for LinkedIn posts by people hiring for their own team. */
export function LinkedInPostsSection({
  value,
  languages,
  onChange,
  err,
}: {
  value: LinkedInPostsSettings
  /** The posting languages kept in Settings, Search: they decide which languages are searched. */
  languages: PostingLanguage[]
  onChange: (field: keyof LinkedInPostsSettings, value: unknown) => void
  err: (field: keyof LinkedInPostsSettings) => string | undefined
}) {
  return (
    <Section
      title="LinkedIn hiring posts"
      intro="Posts where a founder or a manager says they are hiring for their own team, so you see who to write to. Recruiters, agencies and job lists are set aside. Searched through Apify. LinkedIn's terms forbid reading the site automatically: turn it on only if you accept that."
    >
      <SwitchRow
        label="Search LinkedIn hiring posts"
        hint="Apify charges for each post found, even one you already have. Cheapest when you run every day or every week."
        checked={value.enabled}
        onCheckedChange={(on) => onChange("enabled", on)}
      />
      {value.enabled && (
        <>
          <ChipsInput
            label="Searches for this source"
            value={value.queries}
            onChange={(v) => onChange("queries", v)}
            placeholder="e.g. founder's associate"
            hint="Role names as people write them in a post, such as founder's associate or product builder, each different from the others: a post two searches find is paid for twice. Leave it empty to use the searches at the top."
            error={err("queries")}
            optional
          />
          <LanguagesLine languages={languages} />
          <NumberField
            label="Posts per search"
            hint="The most posts taken from each search. Each post found is paid for."
            value={value.max_posts_per_search}
            onChange={(v) => onChange("max_posts_per_search", v)}
            min={1}
            max={100}
            error={err("max_posts_per_search")}
          />
          <NumberField
            label="Emails looked up per run"
            hint="A work email is looked up for each lead at or above your minimum score, best first. Each lookup costs about $0.01. Set 0 to turn it off."
            value={value.max_email_lookups_per_run}
            onChange={(v) => onChange("max_email_lookups_per_run", v)}
            min={0}
            max={50}
            error={err("max_email_lookups_per_run")}
          />
          <NumberField
            label="Price per result (USD)"
            hint="What Apify charges for each post found, in US dollars. Only used to estimate costs."
            value={value.price_per_result}
            onChange={(v) => onChange("price_per_result", v)}
            min={0}
            step={0.0001}
            error={err("price_per_result")}
          />
          <ActorField value={value.actor} onChange={(v) => onChange("actor", v)} error={err("actor")} />
        </>
      )}
    </Section>
  )
}
