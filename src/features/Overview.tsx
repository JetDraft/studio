import { tr } from '../i18n.ts'
import { useLayoutEffect, useRef } from 'react'
import type { Span } from '../model'
import { clamp, type TimelineMode } from '../timelineScale'

export function Overview({
  list,
  mode,
  total,
  viewport,
  extent,
  left,
  active,
  progress,
  detached,
  reveal,
  pan,
}: {
  list: Span[]
  mode: TimelineMode
  total: number
  viewport: number
  extent: number
  left: number
  active?: string
  progress: number
  detached: boolean
  reveal: () => void
  pan: (x: number) => void
}) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const grab = useRef(0)
  useLayoutEffect(() => {
    const el = canvas.current
    if (!el) return
    const paint = () => {
      const w = el.clientWidth,
        h = el.clientHeight,
        ratio = window.devicePixelRatio || 1
      if (!w || !h) return
      el.width = Math.round(w * ratio)
      el.height = Math.round(h * ratio)
      const ctx = el.getContext('2d')
      if (!ctx) return
      ctx.scale(ratio, ratio)
      for (const sp of list) {
        const begin = mode === 'shots' ? sp.index : sp.start,
          size = mode === 'shots' ? 1 : sp.length
        const x = (w * begin) / total,
          sw = (w * size) / total
        ctx.fillStyle = sp.scene.id === active ? '#b77867' : sp.scene.takeId ? '#7e729d' : '#526065'
        ctx.fillRect(x, 2, Math.max(0.75, sw - 1.5), h - 4)
      }
    }
    paint()
    const observer = new ResizeObserver(paint)
    observer.observe(el)
    return () => observer.disconnect()
  }, [list, mode, total, active])
  const size = Math.min(1, viewport / Math.max(1, extent))
  return (
    <div className="time-overview">
      {detached ? (
        <button
          className="overview-label return-to-head"
          onClick={reveal}
          title={tr('Вернуться к позиции воспроизведения и следовать за ней')}
        >
          {tr('К курсору')}
        </button>
      ) : (
        <span className="overview-label">{tr('Обзор · ')}{list.length}</span>
      )}
      <div
        className="overview-track"
        tabIndex={0}
        role="scrollbar"
        aria-orientation="horizontal"
        aria-label={tr('Обзор и прокрутка таймлайна')}
        aria-controls="montage-scroll"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round((100 * left) / Math.max(1, extent - viewport))}
        onDragStartCapture={(e) => e.preventDefault()}
        onPointerDown={(e) => {
          if (!e.isPrimary || e.button !== 0) return
          e.preventDefault()
          e.currentTarget.focus({ preventScroll: true })
          const r = e.currentTarget.getBoundingClientRect(),
            fraction = clamp((e.clientX - r.left) / r.width, 0, 1)
          const start = left / extent
          grab.current = fraction >= start && fraction <= start + size ? fraction - start : size / 2
          e.currentTarget.setPointerCapture(e.pointerId)
          pan((fraction - grab.current) * extent)
        }}
        onPointerMove={(e) => {
          if (e.currentTarget.hasPointerCapture(e.pointerId)) {
            const r = e.currentTarget.getBoundingClientRect()
            pan(((e.clientX - r.left) / r.width - grab.current) * extent)
          }
        }}
        onKeyDown={(e) => {
          const pos: Record<string, number> = {
            ArrowLeft: left - viewport / 4,
            ArrowRight: left + viewport / 4,
            Home: 0,
            End: extent,
          }
          if (e.key in pos) {
            e.preventDefault()
            e.stopPropagation()
            pan(pos[e.key])
          }
        }}
      >
        <canvas ref={canvas} aria-hidden="true" />
        <span
          className="overview-window"
          style={{ left: (100 * left) / Math.max(1, extent) + '%', width: size * 100 + '%' }}
        />
        <i className="overview-head" style={{ left: clamp(progress, 0, 1) * 100 + '%' }} />
      </div>
    </div>
  )
}
