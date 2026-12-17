import { tr } from '../i18n.ts'
import { useLayoutEffect, useRef, useState } from 'react'

const preference = 'kontrplan.assistant-width'

export function AssistantDivider({ visible }: { visible: boolean }) {
  const ref = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState<number | null>(() => {
    try {
      const saved = Number(localStorage.getItem(preference))
      return Number.isFinite(saved) && saved > 0 ? saved : null
    } catch {
      return null
    }
  })
  const [bounds, setBounds] = useState({ min: 320, max: 640, current: 450 })
  const drag = useRef<{ pointer: number; x: number; start: number; saved: number | null }>(null)

  useLayoutEffect(() => {
    const app = ref.current?.closest<HTMLElement>('.app')
    if (!app || width === null) return
    app.style.setProperty('--assistant-preferred-width', width + 'px')
    return () => {
      app.style.removeProperty('--assistant-preferred-width')
    }
  }, [width])

  useLayoutEffect(() => {
    const panel = ref.current?.parentElement
    if (!visible || !panel) return
    const measure = () => {
      const style = getComputedStyle(panel)
      const current = Math.round(panel.getBoundingClientRect().width)
      const min = Number.parseFloat(style.getPropertyValue('--assistant-min-width'))
      const max = Number.parseFloat(style.maxWidth)
      if (!Number.isFinite(min) || !Number.isFinite(max)) return
      setBounds((old) =>
        old.current === current && old.min === min && old.max === max ? old : { current, min, max },
      )
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(panel)
    window.addEventListener('resize', measure)
    return () => {
      observer.disconnect()
      window.removeEventListener('resize', measure)
    }
  }, [visible])

  function choose(requested: number, persist = true) {
    const next = Math.round(Math.max(bounds.min, Math.min(bounds.max, requested)))
    setWidth(next)
    if (persist) {
      try {
        localStorage.setItem(preference, String(next))
      } catch {
        // Panel resizing works without browser storage.
      }
    }
  }

  return (
    <div
      ref={ref}
      className="assistant-divider"
      role="separator"
      tabIndex={0}
      aria-label={tr('Ширина панели ИИ-помощника')}
      aria-controls="studio-assistant"
      aria-orientation="vertical"
      aria-valuemin={bounds.min}
      aria-valuemax={bounds.max}
      aria-valuenow={bounds.current}
      title={tr('Потяните, чтобы изменить ширину панели')}
      onPointerDown={(e) => {
        if (e.button !== 0 || drag.current) return
        e.preventDefault()
        e.currentTarget.focus({ preventScroll: true })
        e.currentTarget.setPointerCapture(e.pointerId)
        drag.current = { pointer: e.pointerId, x: e.clientX, start: bounds.current, saved: width }
      }}
      onPointerMove={(e) => {
        const active = drag.current
        if (active?.pointer === e.pointerId) choose(active.start + active.x - e.clientX, false)
      }}
      onPointerUp={(e) => {
        const active = drag.current
        if (active?.pointer !== e.pointerId) return
        drag.current = null
        choose(active.start + active.x - e.clientX)
      }}
      onLostPointerCapture={(e) => {
        const active = drag.current
        if (active?.pointer !== e.pointerId) return
        drag.current = null
        setWidth(active.saved)
      }}
      onKeyDown={(e) => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return
        e.preventDefault()
        e.stopPropagation()
        choose(
          e.key === 'Home'
            ? bounds.min
            : e.key === 'End'
              ? bounds.max
              : bounds.current + (e.key === 'ArrowLeft' ? 16 : -16),
        )
      }}
    />
  )
}
