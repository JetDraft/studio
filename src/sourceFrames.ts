import { byLocale, locale, tr } from './i18n.ts'
import type { Frame, Scene } from './model'

export type FrameIndex = { count: number; step?: number; times?: number[] }
export type SceneFrame = {
  at: number
  kind: 'video' | 'image' | 'sketch'
  raw?: number
  image?: string
  thumb?: string
  id?: string
}

function lowerBound(length: number, matches: (i: number) => boolean) {
  let lo = 0,
    hi = length
  while (lo < hi) {
    const mid = Math.floor((lo + hi) / 2)
    if (matches(mid)) hi = mid
    else lo = mid + 1
  }
  return lo
}

export function sceneFrames(scene: Scene, index?: FrameIndex, selectedOnly = false) {
  const clip = scene.source
  const rawCount = clip && !selectedOnly ? index?.count || 0 : 0
  const timestamp = (i: number) => index?.times?.[i] ?? i * (index?.step || 0)
  const first =
    rawCount && clip
      ? Math.max(0, lowerBound(rawCount, (i) => timestamp(i) > clip.start + 0.000002) - 1)
      : 0
  const end =
    rawCount && clip
      ? lowerBound(rawCount, (i) => timestamp(i) >= clip.start + clip.duration - 0.000002)
      : 0
  const decoded = Math.max(0, end - first)
  const atRaw = (i: number) =>
    Math.max(0, ((timestamp(first + i) - clip!.start) * scene.seconds) / clip!.duration)
  const extras: SceneFrame[] = []
  const sampled = new Map<number, string>()
  const chosen = new Map<number, Frame>()
  for (const f of scene.frames) {
    if (selectedOnly && clip && !f.origin) continue
    if (decoded && f.origin === 'video' && f.sourceIndex !== undefined) {
      chosen.set(f.sourceIndex, f)
    } else if (decoded && !f.origin) {
      const i = Math.min(
        decoded - 1,
        lowerBound(decoded, (k) => atRaw(k) >= f.at - 0.000002),
      )
      if (Math.abs(atRaw(i) - f.at) < 0.001) sampled.set(i, f.image)
    } else
      extras.push({
        at: f.at,
        kind: f.origin || 'image',
        raw: f.sourceIndex,
        image: f.image,
        id: f.id,
      })
  }
  if (scene.sketch && !scene.frames.some((f) => f.image === scene.sketch)) {
    extras.push({ at: 0, kind: 'sketch', image: scene.sketch })
  }
  extras.sort((a, b) => a.at - b.at)
  const positions = extras.map((f, i) => i + lowerBound(decoded, (k) => atRaw(k) > f.at + 1e-8))
  const count = decoded + extras.length
  function get(i: number): SceneFrame {
    const past = lowerBound(positions.length, (j) => positions[j] >= i)
    if (positions[past] === i) return extras[past]
    const local = i - past
    const saved = chosen.get(first + local)
    return {
      at: atRaw(local),
      raw: first + local,
      thumb: sampled.get(local),
      kind: 'video',
      image: saved?.image,
      id: saved?.id,
    }
  }
  function fromTime(t: number) {
    return Math.max(0, lowerBound(count, (i) => get(i).at > t + 0.000002) - 1)
  }
  return { count, decoded, get, fromTime, positions, seconds: scene.seconds }
}

export type FrameBook = ReturnType<typeof sceneFrames>
export type VisibleFrame = { i: number; x: number; width: number }
// Sample within time buckets. Sparse storyboard points leave their real gaps in the scene.
export function visibleFrames(book: FrameBook, width: number, from = 0, to = width) {
  const cells: VisibleFrame[] = []
  if (!book.count || to <= 0 || from >= width || width <= 0) return cells
  const slots = Math.max(1, Math.floor(width / 53)),
    slotWidth = width / slots
  const card = Math.min(79, slotWidth - Math.min(2, slotWidth / 8))
  const bucket = (i: number) =>
    Math.min(slots - 1, Math.floor((book.get(i).at / book.seconds) * slots))
  const last = Math.min(slots, Math.ceil(to / slotWidth) + 1)
  for (let n = Math.max(0, Math.floor(from / slotWidth) - 1); n < last; n++) {
    const a = lowerBound(book.count, (i) => bucket(i) >= n)
    const b = lowerBound(book.count, (i) => bucket(i) > n)
    if (a === b) continue
    const added = book.positions[lowerBound(book.positions.length, (j) => book.positions[j] >= a)]
    const i =
      added !== undefined && added < b
        ? added
        : a === 0
          ? a
          : b === book.count
            ? b - 1
            : Math.floor((a + b - 1) / 2)
    const center = (book.get(i).at / book.seconds) * width
    cells.push({
      i,
      x: Math.max(n * slotWidth, Math.min((n + 1) * slotWidth - card, center - card / 2)),
      width: card,
    })
  }
  return cells
}

const plural = byLocale(() => new Intl.PluralRules(locale))
export function frameCount(n: number) {
  const form = plural().select(n)
  return n + ' ' + (form === 'one' ? tr('кадр') : form === 'few' ? tr('кадра') : tr('кадров'))
}

export function withFrames(frames: Frame[], additions: Frame[]) {
  return [...frames, ...additions].sort((a, b) => a.at - b.at)
}
