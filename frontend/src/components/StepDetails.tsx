import type { ReactNode } from "react"

import type { StepName, StepState } from "@/api/types"
import { funnelText, yieldLines } from "@/lib/posts"

const MAX_REASONS = 10

function capitalise(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1)
}

interface Area {
  label: string
  postings: number
  billed: number
  complete: boolean
  error: string | null
}

function asList<T>(value: unknown): T[] {
  return Array.isArray(value) ? (value as T[]) : []
}

/**
 * "LinkedIn posts: 25 found, …" or "founder's associate, English: 12 found, …": the name, then the counts in the
 * numbers font. The counts hold no ": ", so the last one ends the name (a search's phrase may have its own).
 */
function countsLine(line: string): ReactNode {
  const at = line.lastIndexOf(": ")
  const counts = line.slice(at + 2).split(/(\d+)/)
  return (
    <>
      <span className="font-medium text-foreground">{line.slice(0, at)}</span>:{" "}
      {counts.map((part, i) =>
        i % 2 === 1 ? (
          <span key={i} className="num">
            {part}
          </span>
        ) : (
          part
        ),
      )}
    </>
  )
}

/** The details a step opens to, or null when it has none worth opening. */
export function stepDetails(step: StepName, state: StepState): ReactNode {
  if (step === "search") {
    const areas = asList<Area>(state.data.areas)
    if (!areas.length) return null
    return (
      <ul className="flex flex-col gap-1">
        {areas.map((a) => (
          <li key={a.label} className="break-words">
            <span className="font-medium text-foreground">{a.label}</span>: <span className="num">{a.postings}</span>{" "}
            postings, <span className="num">{a.billed}</span> billed,{" "}
            {a.complete ? "complete" : <span className="text-foreground">{a.error ?? "not complete"}</span>}
          </li>
        ))}
      </ul>
    )
  }
  if (step === "cleanup") {
    const archived = asList<{ reason: string }>(state.data.archived)
    if (!archived.length) return null
    const more = archived.length - MAX_REASONS
    return (
      <>
        <p>
          <span className="num">{archived.length}</span> archived:
        </p>
        <ul className="mt-1 flex list-disc flex-col gap-0.5 pl-4">
          {archived.slice(0, MAX_REASONS).map((a, i) => (
            <li key={i}>{capitalise(a.reason)}</li>
          ))}
        </ul>
        {more > 0 && (
          <p className="mt-1">
            and <span className="num">{more}</span> more
          </p>
        )}
      </>
    )
  }
  if (step === "score") {
    const errors = asList<string>(state.data.errors)
    const funnel = funnelText(state.data.posts)
    const yields = yieldLines(state.data.posts)
    if (!errors.length && !funnel) return null
    return (
      <div className="flex flex-col gap-2">
        {funnel && (
          <div>
            <p className="break-words">
              {countsLine(funnel)}
            </p>
            {yields.length > 0 && (
              <ul className="mt-2 flex flex-col gap-1">
                {yields.map((line, i) => (
                  <li key={i} className="break-words">
                    {countsLine(line)}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
        {errors.length > 0 && (
          <ul className="flex list-disc flex-col gap-0.5 pl-4 text-foreground">
            {errors.map((e, i) => (
              <li key={i} className="break-words">
                {e}
              </li>
            ))}
          </ul>
        )}
      </div>
    )
  }
  return null
}
