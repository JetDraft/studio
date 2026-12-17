import type { ScenePlacement, Span } from './model'

export type TimelineMode = 'time' | 'shots'
export const clamp = (n: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, n))

// Align each thumbnail to its time and leave room for adjacent frames when their times are close.
export function keyTrackLayout(keys: { slot: string; at: number }[], seconds: number, width: number, picker: boolean) {
  const positions: Record<string, { left: string; width: string }> = {}
  if (!keys.length || width <= 0 || seconds <= 0) return positions
  const items = keys.map(({ slot, at }) => ({ slot, at, width: 78 }))
  if (picker && items.length > 1) {
    let gap = 1
    for (let i = 2; i < items.length; i++)
      if (items[i].at - items[i - 1].at > items[gap].at - items[gap - 1].at) gap = i
    items.splice(gap, 0, { slot: 'picker', at: (items[gap - 1].at + items[gap].at) / 2, width: 36 })
  }
  const spacing = Math.min(2, width / (3 * items.length))
  const wanted = items.reduce((sum, item) => sum + item.width, 0)
  const scale = Math.min(1, (width - spacing * (items.length - 1)) / wanted)
  let remaining = wanted * scale + spacing * (items.length - 1), cursor = 0
  for (const item of items) {
    const size = item.width * scale
    const left = clamp(width * item.at / seconds - size / 2, cursor, width - remaining)
    positions[item.slot] = { left: left / width * 100 + '%', width: size / width * 100 + '%' }
    cursor = left + size + spacing
    remaining -= size + spacing
  }
  return positions
}

export function timeUnit(spans: Span[], total: number, seconds: number, mode: TimelineMode) {
  const time = clamp(seconds, 0, total)
  if (mode === 'time' || !spans.length) return time
  if (time >= total) return spans.length
  let lo = 0,
    hi = spans.length - 1
  while (lo < hi) {
    const mid = Math.floor((lo + hi) / 2)
    if (spans[mid].start + spans[mid].length <= time) lo = mid + 1
    else hi = mid
  }
  const span = spans[lo]
  return lo + clamp((time - span.start) / span.length, 0, 1)
}
export function unitTime(spans: Span[], total: number, unit: number, mode: TimelineMode) {
  if (mode === 'time' || !spans.length) return clamp(unit, 0, total)
  if (unit >= spans.length) return total
  const at = Math.max(0, unit),
    i = Math.floor(at),
    span = spans[i]
  return span.start + (at - i) * span.length
}
export function sceneInsertion(list: Span[], total: number, mode: TimelineMode, unit: number, from: number) {
  if (from < 0 || from >= list.length) return null
  const shot = mode === 'shots' ? clamp(unit, 0, list.length) : timeUnit(list, total, unit, 'shots')
  const index = Math.min(Math.floor(shot), list.length - 1)
  if (index === from) return null
  const target = list[index]
  // Dropping anywhere on a neighbour swaps the two. More distant shots have two insertion edges.
  const towardLeft = from > index
  const before = Math.abs(index - from) === 1 || Math.abs(shot - index - 0.5) < 0.01
    ? towardLeft : shot - index < 0.5
  const side: ScenePlacement = before ? 'before' : 'after'
  return { anchorId: target.scene.id, side }
}
export function scaleRange(mode: TimelineMode, units: number, viewport: number) {
  const fit = viewport / Math.max(units, 0.000001)
  const low = fit
  const high = Math.max(
    low,
    Math.min(
      12_000_000 / Math.max(units, 0.000001),
      viewport * 24,
    ),
  )
  const start =
    mode === 'shots'
      ? Math.max(200, Math.min(300, viewport / 4))
      : Math.max(fit, Math.min(160, viewport / 6))
  return { low, high, start: clamp(start, low, high) }
}
export function fitAt(
  start: number,
  length: number,
  total: number,
  viewport: number,
  scale: number,
) {
  return clamp(
    (start + length / 2) * scale - viewport / 2,
    0,
    Math.max(0, total * scale - viewport),
  )
}
export function tickStep(scale: number, spacing = 106) {
  const desired = spacing / Math.max(0.00001, scale)
  return (
    [
      1 / 24,
      2 / 24,
      3 / 24,
      6 / 24,
      0.5,
      1,
      2,
      5,
      10,
      15,
      30,
      60,
      120,
      300,
      600,
      1800,
      3600,
      7200,
      21600,
      86400,
    ].find((v) => v >= desired) || 86400
  )
}
