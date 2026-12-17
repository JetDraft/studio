import { tr } from '../i18n.ts'
import { useLayoutEffect, useRef, useState } from 'react'

const preference = 'kontrplan.monitor-height'

export function TimelineDivider({ expanded }: { expanded: boolean }) {
  const ref = useRef<HTMLDivElement>(null)
  const [height, setHeight] = useState<number | null>(() => {
    try {
      const value = Number(localStorage.getItem(preference))
      return Number.isFinite(value) && value > 0 ? value : null
    } catch {
      return null
    }
  })
  const [bounds, setBounds] = useState({ min: 56, max: 500, fit: 180 })
  const drag = useRef<{ y: number; height: number } | null>(null)
  const automaticHeight = expanded ? Math.max(bounds.fit, Math.round(bounds.max * 2 / 3)) : bounds.fit
  const actual = Math.max(bounds.min, Math.min(bounds.max, height ?? automaticHeight))
  useLayoutEffect(() => {
    const root = ref.current!.closest<HTMLElement>('.workspace')!
    const scroll = root.querySelector<HTMLElement>('.timeline-scroll')!
    const inner = root.querySelector<HTMLElement>('.timeline-inner')!
    function measure() {
      const screen = root.querySelector('.screen')
      if (!screen || !ref.current?.offsetHeight) return
      const available = Math.floor(screen.getBoundingClientRect().height + scroll.clientHeight)
      const max = Math.max(56, available - 96)
      const fit = Math.min(480, available - inner.offsetHeight - 2)
      setBounds((old) => (old.max === max && old.fit === fit ? old : { min: 56, max, fit }))
    }
    measure()
    const observer = new ResizeObserver(measure)
    for (const el of [root, inner, scroll, root.querySelector('.edit-top')!]) observer.observe(el)
    return () => observer.disconnect()
  }, [])
  useLayoutEffect(() => {
    const root = ref.current!.closest<HTMLElement>('.workspace')!
    root.style.setProperty('--monitor-height', actual + 'px')
    return () => {
      root.style.removeProperty('--monitor-height')
    }
  }, [actual])
  function choose(value: number | null, persist = true) {
    const next = value === null ? null : Math.max(bounds.min, Math.min(bounds.max, value))
    setHeight(next)
    if (persist)
      try {
        if (next === null) localStorage.removeItem(preference)
        else localStorage.setItem(preference, String(next))
      } catch {
        /* Resizing also works without local storage. */
      }
  }
  return (
    <div
      ref={ref}
      className="timeline-divider"
      role="separator"
      tabIndex={0}
      aria-label={tr('Высота мониторов и таймлайна')}
      aria-orientation="horizontal"
      aria-valuemin={bounds.min}
      aria-valuemax={bounds.max}
      aria-valuenow={actual}
      title={expanded ? tr('Потяните, чтобы изменить высоту. Двойной щелчок — вернуть высоту просмотра.')
        : tr('Потяните, чтобы изменить высоту. Двойной щелчок — показать все дорожки.')}
      onPointerDown={(e) => {
        if (e.button !== 0) return
        e.currentTarget.setPointerCapture(e.pointerId)
        drag.current = { y: e.clientY, height: actual }
      }}
      onPointerMove={(e) => {
        if (drag.current) choose(drag.current.height + e.clientY - drag.current.y, false)
      }}
      onPointerUp={(e) => {
        if (drag.current) choose(drag.current.height + e.clientY - drag.current.y)
        drag.current = null
      }}
      onLostPointerCapture={() => {
        drag.current = null
      }}
      onDoubleClick={() => choose(null)}
      onKeyDown={(e) => {
        if (!['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(e.key)) return
        e.preventDefault()
        e.stopPropagation()
        choose(
          e.key === 'Home'
            ? null
            : e.key === 'End'
              ? bounds.max
              : actual + (e.key === 'ArrowDown' ? 16 : -16),
        )
      }}
    />
  )
}
