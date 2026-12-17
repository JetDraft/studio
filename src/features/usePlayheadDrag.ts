import { useCallback, useEffect, useRef, useState, type PointerEvent, type RefObject } from 'react'
import type { Span } from '../model'
import { clamp, unitTime, type TimelineMode } from '../timelineScale'

type Options = {
  scroll: RefObject<HTMLDivElement | null>
  list: Span[]
  total: number
  mode: TimelineMode
  scale: number
  position: number
  time: number
  playing: boolean
  disabled: boolean
  seek: (time: number, playAfterSeek?: boolean) => void
  pan: (left: number) => void
}

type Drag = {
  pointerId: number
  ruler: HTMLDivElement
  startX: number
  pointerX: number
  grabOffset: number
  wasPlaying: boolean
  moved: boolean
  animationFrame: number
  lastTick: number
  lastTime: number
}

export function usePlayheadDrag(options: Options) {
  const axis = useRef<HTMLDivElement>(null)
  const latest = useRef(options)
  latest.current = options
  const drag = useRef<Drag | null>(null)
  const [scrubbing, setScrubbing] = useState(false)

  const stop = useCallback(() => {
    const gesture = drag.current
    if (!gesture) return
    drag.current = null
    cancelAnimationFrame(gesture.animationFrame)
    if (gesture.ruler.isConnected && gesture.ruler.hasPointerCapture(gesture.pointerId))
      gesture.ruler.releasePointerCapture(gesture.pointerId)
    setScrubbing(false)
  }, [])

  useEffect(() => {
    if (options.disabled) stop()
  }, [options.disabled, stop])
  useEffect(() => {
    const hidden = () => {
      if (document.hidden) stop()
    }
    window.addEventListener('blur', stop)
    document.addEventListener('visibilitychange', hidden)
    return () => {
      window.removeEventListener('blur', stop)
      document.removeEventListener('visibilitychange', hidden)
      stop()
    }
  }, [stop])

  function update(gesture: Drag, elapsed: number, released = false) {
    const { scroll, list, total, mode, scale, pan, seek } = latest.current
    const el = scroll.current
    if (!el) return false
    // The ruler moves with the content. Its visible left edge is after the frozen track labels.
    const left = gesture.ruler.getBoundingClientRect().left + el.scrollLeft
    const right = el.getBoundingClientRect().left + el.clientLeft + el.clientWidth
    const x = clamp(gesture.pointerX - gesture.grabOffset, left, right)
    const edge = Math.min(28, (right - left) / 4)
    const pressure =
      gesture.moved && edge > 0
        ? clamp((gesture.pointerX - right + edge) / edge, 0, 1) -
          clamp((left + edge - gesture.pointerX) / edge, 0, 1)
        : 0
    const maxLeft = el.scrollWidth - el.clientWidth
    const canPan =
      pressure < 0 ? el.scrollLeft > 0.5 : pressure > 0 && el.scrollLeft < maxLeft - 0.5
    if (canPan && elapsed > 0) {
      const speed = Math.sign(pressure) * (100 + 900 * pressure ** 2)
      pan(el.scrollLeft + (speed * elapsed) / 1000)
    }
    const time = unitTime(list, total, (x - left + el.scrollLeft) / scale, mode)
    if (released || Math.abs(time - gesture.lastTime) > 1e-8) {
      gesture.lastTime = time
      seek(time, released && gesture.wasPlaying)
    }
    return canPan
  }

  function tick(now: number) {
    const gesture = drag.current
    if (!gesture) return
    gesture.animationFrame = 0
    const elapsed = Math.min(40, now - gesture.lastTick)
    gesture.lastTick = now
    if (update(gesture, elapsed)) gesture.animationFrame = requestAnimationFrame(tick)
  }

  function down(e: PointerEvent<HTMLElement>) {
    const ruler = axis.current
    if (!ruler || options.disabled || drag.current || !e.isPrimary || e.button !== 0) return
    e.preventDefault()
    e.stopPropagation()
    const onHead = e.target instanceof Element && !!e.target.closest('[data-playhead]')
    const gesture: Drag = {
      pointerId: e.pointerId,
      ruler,
      startX: e.clientX,
      pointerX: e.clientX,
      grabOffset: onHead ? e.clientX - (ruler.getBoundingClientRect().left + options.position) : 0,
      wasPlaying: options.playing,
      moved: false,
      animationFrame: 0,
      lastTick: 0,
      lastTime: onHead ? options.time : -1,
    }
    drag.current = gesture
    ruler.focus({ preventScroll: true })
    ruler.setPointerCapture(e.pointerId)
    setScrubbing(true)
    if (onHead) options.seek(options.time)
    else update(gesture, 0)
  }
  function move(e: PointerEvent<HTMLElement>) {
    const gesture = drag.current
    if (!gesture || gesture.pointerId !== e.pointerId) return
    e.preventDefault()
    gesture.pointerX = e.clientX
    if (Math.abs(gesture.pointerX - gesture.startX) >= 3) gesture.moved = true
    if (!gesture.animationFrame) {
      gesture.lastTick = performance.now()
      gesture.animationFrame = requestAnimationFrame(tick)
    }
  }
  function up(e: PointerEvent<HTMLElement>) {
    const gesture = drag.current
    if (!gesture || gesture.pointerId !== e.pointerId) return
    e.preventDefault()
    gesture.pointerX = e.clientX
    if (!latest.current.disabled) update(gesture, 0, true)
    stop()
  }
  function cancel(e: PointerEvent<HTMLElement>) {
    if (drag.current?.pointerId === e.pointerId) stop()
  }
  return { axis, drag, scrubbing, down, move, up, cancel }
}
