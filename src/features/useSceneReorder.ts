import { tr } from '../i18n.ts'
import { useEffect, useRef, useState, type DragEvent, type PointerEvent } from 'react'
import { moveScene, number, type ScenePlacement, type Span } from '../model'
import { useStudio } from '../session'
import { clamp, sceneInsertion, type TimelineMode } from '../timelineScale'

type Target = { anchorId: string; side: ScenePlacement }
export type SceneOrderPreview = { sourceId: string; target: Target | null }
type Gesture = {
  sourceId: string
  from: number
  fraction: number
  lane: HTMLElement
  scroll: HTMLElement
  x: number
  y: number
  target: Target | null
  frame: number
  lastTick: number
}
type Options = {
  list: Span[]
  total: number
  mode: TimelineMode
  scale: number
  time: number
  playing: boolean
  seek: (time: number) => void
}

export function useSceneReorder(options: Options) {
  const { p, point, panel, referencePlacement, changeProject, jump, toast } = useStudio()
  const latest = useRef(options)
  latest.current = options
  const activeCursor = useRef<number | null>(null)
  activeCursor.current = panel || referencePlacement ? null : point.serial
  const origin = useRef<HTMLElement | null>(null)
  const dragImage = useRef<HTMLSpanElement>(null)
  const drag = useRef<Gesture | null>(null)
  const saving = useRef(false)
  const mounted = useRef(false)
  const [preview, setPreview] = useState<SceneOrderPreview | null>(null)

  function stop() {
    if (drag.current) cancelAnimationFrame(drag.current.frame)
    drag.current = null
    origin.current = null
    setPreview(null)
  }
  useEffect(() => {
    mounted.current = true
    window.addEventListener('blur', stop)
    return () => {
      mounted.current = false
      window.removeEventListener('blur', stop)
      if (drag.current) cancelAnimationFrame(drag.current.frame)
      drag.current = null
    }
  }, [])
  useEffect(() => {
    if (panel || referencePlacement) stop()
  }, [panel, referencePlacement])

  function prepare(e: PointerEvent<HTMLElement>) {
    origin.current =
      e.isPrimary && e.button === 0 && e.target instanceof Element && !e.target.closest('.transition-mark')
        ? e.target.closest<HTMLElement>('.scene-row .segment[data-scene]')
        : null
  }
  function start(e: DragEvent<HTMLElement>) {
    const cell = origin.current
    const lane = cell?.parentElement
    const scroll = lane?.closest<HTMLElement>('.timeline-scroll')
    const { list, time, playing, seek } = latest.current
    const source = cell && list.find((span) => span.scene.id === cell.dataset.scene)
    if (
      !source ||
      !lane ||
      !scroll ||
      e.target !== lane ||
      panel ||
      referencePlacement ||
      saving.current ||
      list.length < 2
    ) {
      e.preventDefault()
      return
    }
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('application/x-kontrplan-scene', source.scene.id)
    if (dragImage.current) {
      dragImage.current.textContent = number(source.index) + '  ' + source.scene.name
      e.dataTransfer.setDragImage(dragImage.current, 12, 12)
    }
    if (playing) seek(time)
    const fraction =
      time >= source.start &&
      (time < source.start + source.length || source.index === list.length - 1)
        ? (time - source.start) / source.length
        : 0
    drag.current = {
      sourceId: source.scene.id,
      from: source.index,
      fraction,
      lane,
      scroll,
      x: e.clientX,
      y: e.clientY,
      target: null,
      frame: 0,
      lastTick: 0,
    }
    setPreview({ sourceId: source.scene.id, target: null })
  }
  function indicate(g: Gesture, target: Target | null) {
    if (g.target?.anchorId === target?.anchorId && g.target?.side === target?.side) return
    g.target = target
    setPreview({ sourceId: g.sourceId, target })
  }
  function haltPan(g: Gesture) {
    cancelAnimationFrame(g.frame)
    g.frame = 0
  }
  function update(g: Gesture, elapsed = 0) {
    const { list, total, mode, scale } = latest.current
    const lane = g.lane.getBoundingClientRect()
    const viewport = g.scroll.getBoundingClientRect()
    const left = lane.left + g.scroll.scrollLeft
    const right = viewport.left + g.scroll.clientLeft + g.scroll.clientWidth
    if (
      g.x < left ||
      g.x > right ||
      g.y < Math.max(lane.top, viewport.top) ||
      g.y >= Math.min(lane.bottom, viewport.bottom)
    ) {
      haltPan(g)
      indicate(g, null)
      return
    }
    // Continue scrolling at the frozen label or the right edge, even while the mouse is still.
    const edge = Math.min(36, (right - left) / 4)
    const pressure =
      edge > 0
        ? clamp((g.x - right + edge) / edge, 0, 1) - clamp((left + edge - g.x) / edge, 0, 1)
        : 0
    const canPan =
      pressure < 0
        ? g.scroll.scrollLeft > 0
        : pressure > 0 && g.scroll.scrollLeft < g.scroll.scrollWidth - g.scroll.clientWidth - 0.5
    if (canPan) {
      g.scroll.scrollLeft += pressure * elapsed * 1.2
      if (!g.frame) {
        g.lastTick = performance.now()
        g.frame = requestAnimationFrame(tick)
      }
    } else haltPan(g)
    if (list[g.from]?.scene.id !== g.sourceId)
      g.from = list.findIndex((sp) => sp.scene.id === g.sourceId)
    indicate(
      g,
      sceneInsertion(list, total, mode, (g.x - left + g.scroll.scrollLeft) / scale, g.from),
    )
  }
  function tick(now: number) {
    const g = drag.current
    if (!g) return
    g.frame = 0
    update(g, clamp(now - g.lastTick, 0, 40))
  }
  function over(e: DragEvent<HTMLElement>) {
    const g = drag.current
    if (!g) return
    g.x = e.clientX
    g.y = e.clientY
    update(g)
    e.preventDefault()
    e.dataTransfer.dropEffect = g.target ? 'move' : 'none'
  }
  function leave(e: DragEvent<HTMLElement>) {
    const g = drag.current
    if (!g || (e.relatedTarget instanceof Node && e.currentTarget.contains(e.relatedTarget))) return
    haltPan(g)
    indicate(g, null)
  }
  async function drop(e: DragEvent<HTMLElement>) {
    const g = drag.current
    if (!g) return
    e.preventDefault()
    g.x = e.clientX
    g.y = e.clientY
    update(g)
    const target = g.target
    stop()
    if (!target || saving.current) return
    saving.current = true
    const serial = activeCursor.current
    const dropTime = latest.current.time
    try {
      await changeProject(
        (project) => moveScene(project, g.sourceId, target.anchorId, target.side),
        'Изменён порядок сцен',
        p.scenes.find((scene) => scene.id === g.sourceId)?.name,
      )
      if (
        mounted.current &&
        serial !== null &&
        activeCursor.current === serial &&
        !latest.current.playing &&
        latest.current.time === dropTime
      )
        jump(g.sourceId, g.fraction)
      toast(tr('Порядок сцен сохранён'))
    } catch (error) {
      toast((error as Error).message)
    } finally {
      saving.current = false
    }
  }
  return { preview, dragImage, prepare, start, over, leave, drop, stop }
}
