import { useLayoutEffect, useRef, useState, type ReactNode } from "react"

import { cn } from "@/lib/utils"

/**
 * A row of tabs that scrolls sideways only when it doesn't fit, without a visible scrollbar. While more is hidden
 * to the right, the right edge fades out, so the cut reads as "scroll for more". A 4px padding inside an equal
 * negative margin leaves room for the focus rings, which the scrolling box would otherwise clip.
 */
export function ScrollStrip({ children, className, active }: { children: ReactNode; className?: string; active?: string }) {
  const ref = useRef<HTMLDivElement>(null)
  const [moreLeft, setMoreLeft] = useState(false)
  const [moreRight, setMoreRight] = useState(false)

  // Direct links, browser history and keyboard navigation can select an off-screen tab.
  useLayoutEffect(() => {
    const strip = ref.current
    const item = strip?.querySelector<HTMLElement>('[aria-current="page"], [aria-selected="true"]')
    if (!strip || !item || !active) return
    const reveal = () => {
      const bounds = strip.getBoundingClientRect()
      const tab = item.getBoundingClientRect()
      if (tab.left < bounds.left + 32 || tab.right > bounds.right - 32) {
        strip.scrollLeft += tab.left - bounds.left - (bounds.width - tab.width) / 2
      }
    }
    const observer = new ResizeObserver(reveal)
    observer.observe(strip)
    observer.observe(item)
    reveal()
    return () => observer.disconnect()
  }, [active])

  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const check = () => {
      setMoreLeft(el.scrollLeft > 1)
      setMoreRight(el.scrollWidth - el.clientWidth - el.scrollLeft > 1)
    }
    check()
    const observer = new ResizeObserver(check)
    observer.observe(el)
    if (el.firstElementChild) observer.observe(el.firstElementChild)
    el.addEventListener("scroll", check, { passive: true })
    return () => {
      observer.disconnect()
      el.removeEventListener("scroll", check)
    }
  }, [])

  return (
    <div
      ref={ref}
      className={cn(
        "-m-1 min-w-0 overflow-x-auto overflow-y-hidden p-1 no-scrollbar",
        moreLeft && "fade-left",
        moreRight && "fade-right",
        className,
      )}
    >
      {children}
    </div>
  )
}
