import { useCallback, useEffect, useRef, useState } from "react"

import { api, ApiError } from "@/api/client"
import type { Estimate, Settings } from "@/api/types"

const ESTIMATE_DELAY_MS = 400

export type LiveEstimate =
  | { kind: "loading" }
  | { kind: "ready"; estimate: Estimate }
  /** `invalid`: the server refused the values on screen (a 422), so there's nothing to estimate yet. */
  | { kind: "failed"; invalid: boolean }

/** The cost of a run with `settings` (saved or not), worked out again shortly after each change. */
export function useLiveEstimate(settings: Settings): LiveEstimate {
  const [state, setState] = useState<{ body: string; result: LiveEstimate } | null>(null)
  const body = JSON.stringify({ settings })
  useEffect(() => {
    let live = true
    const timer = setTimeout(() => {
      api.send<Estimate>("POST", "/api/estimate", JSON.parse(body)).then(
        (estimate) => live && setState({ body, result: { kind: "ready", estimate } }),
        (err: unknown) => {
          const invalid = err instanceof ApiError && err.status === 422
          if (live) setState({ body, result: { kind: "failed", invalid } })
        },
      )
    }, ESTIMATE_DELAY_MS)
    return () => {
      live = false
      clearTimeout(timer)
    }
  }, [body])
  return state?.body === body ? state.result : { kind: "loading" }
}

/** The cost of the next run with the saved settings. */
export type EstimateLoad = { kind: "loading" } | { kind: "ready"; estimate: Estimate } | { kind: "failed" }

/** Find jobs needs the cost on screen first with real data (it can spend money); sample data costs nothing. */
export function canFindJobs(sample: boolean, load: EstimateLoad, busy: boolean): boolean {
  return !busy && (sample || load.kind === "ready")
}

/** Refresh after a run. Keep Find jobs disabled until the new cost has arrived. */
export function useSavedEstimate() {
  const [load, setLoad] = useState<EstimateLoad>({ kind: "loading" })
  const request = useRef(0)
  const fetchEstimate = useCallback(async () => {
    const id = ++request.current
    try {
      const estimate = await api.send<Estimate>("POST", "/api/estimate", { settings: null })
      if (id === request.current) setLoad({ kind: "ready", estimate })
    } catch {
      if (id === request.current) setLoad({ kind: "failed" })
    }
  }, [])
  useEffect(() => {
    void fetchEstimate()
  }, [fetchEstimate])
  const reload = useCallback(() => {
    setLoad({ kind: "loading" })
    return fetchEstimate()
  }, [fetchEstimate])
  return { load, reload }
}
