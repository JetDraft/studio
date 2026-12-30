import test from 'node:test'
import assert from 'node:assert/strict'
import { timeUnit, unitTime, scaleRange, fitAt, tickStep, keyTrackLayout, sceneInsertion } from '../src/timelineScale.ts'

test('An irregularly timed key aligns to its time and nearby thumbnails stay individually selectable at any zoom', () => {
  const keys = [0, 0.05, 4, 8.2, 9].map((at, i) => ({ at, slot: 'k' + i }))
  for (const width of [1000, 250, 12]) {
    const layout = keyTrackLayout(keys, 10, width, width >= 70)
    const boxes = Object.values(layout).map((s) => [parseFloat(s.left), parseFloat(s.width)])
    assert.ok(boxes.every(([left, size]) => left >= 0 && size > 0 && left + size <= 100.00001))
    assert.ok(boxes.every(([left], i) => i === 0 || left + .00001 >= boxes[i - 1][0] + boxes[i - 1][1]))
    if (width === 1000) assert.ok(Math.abs(parseFloat(layout.k2.left) + parseFloat(layout.k2.width) / 2 - 40) < .00001)
  }
})

const lengths = [
  7 / 24,
  6 / 24,
  2 / 24,
  2 / 24,
  2 / 24,
  6 / 24,
  2 / 24,
  40 / 24,
  75 / 24,
  49 / 24,
  3,
]
let total = 0
const spans = lengths.map((length, index) => {
  const start = total
  total += length
  return { start, length, index }
})

test('Frame-accurate scrubbing in uniform shot columns and elapsed-time view', () => {
  for (const mode of ['shots', 'time']) {
    for (let frame = 0; frame / 24 < total; frame++) {
      const t = frame / 24
      assert.ok(Math.abs(unitTime(spans, total, timeUnit(spans, total, t, mode), mode) - t) < 1e-9)
    }
    assert.equal(unitTime(spans, total, Infinity, mode), total)
  }
  assert.equal(timeUnit(spans, total, spans[2].start, 'shots'), 2)
  assert.equal(timeUnit(spans, total, total, 'shots'), spans.length)
})
test('Fractional-frame-rate scrubbing preserves every frame and the shot at each cut', () => {
  const fps = 30000 / 1001
  const frameLengths = [7, 1, 19, 3]
  const frameCount = frameLengths.reduce((sum, length) => sum + length, 0)
  let duration = 0
  const fractionalSpans = frameLengths.map((frames, index) => {
    const start = duration
    const length = frames / fps
    duration += length
    return { start, length, index }
  })
  // Independent frame-space oracle: columns 0, 1, 2, 3 start at frames 0, 7, 8, 27.
  const cutFrames = [0, 7, 8, 27]
  const tolerance = 1e-9
  for (let frame = 0; frame < frameCount; frame++) {
    const t = frame / fps
    const column = cutFrames.findLastIndex((cut) => frame >= cut)
    const expectedShot = column + (frame - cutFrames[column]) / frameLengths[column]
    for (const mode of ['shots', 'time']) {
      const unit = timeUnit(fractionalSpans, duration, t, mode)
      const expectedUnit = mode === 'shots' ? expectedShot : t
      assert.ok(Math.abs(unit - expectedUnit) < tolerance, `${mode}: position at frame ${frame}`)
      assert.ok(
        Math.abs(unitTime(fractionalSpans, duration, unit, mode) - t) < tolerance,
        `${mode}: round trip at frame ${frame}`,
      )
      assert.ok(
        Math.abs(unitTime(fractionalSpans, duration, expectedUnit, mode) - t) < tolerance,
        `${mode}: inverse at independently calculated position for frame ${frame}`,
      )
    }
    // Even inverse functions that agree could still classify a cut into the wrong shot.
    assert.equal(Math.floor(timeUnit(fractionalSpans, duration, t, 'shots')), column, `shot at frame ${frame}`)
  }
  assert.equal(timeUnit(fractionalSpans, duration, duration, 'shots'), frameLengths.length)
  for (const mode of ['shots', 'time']) {
    assert.equal(unitTime(fractionalSpans, duration, Infinity, mode), duration)
  }
})

test('A scene can take a neighbour’s place or either edge of a distant shot in both timeline modes', () => {
  const clips = spans.map((sp) => ({ ...sp, scene: { id: 'scene-' + sp.index } }))
  for (const mode of ['shots', 'time']) {
    const drop = (from, shot) => sceneInsertion(clips, total, mode, mode === 'shots' ? shot : unitTime(clips, total, shot, 'shots'), from)
    assert.deepEqual(drop(1, .9), { anchorId: 'scene-0', side: 'before' })
    assert.deepEqual(drop(0, 1.05), { anchorId: 'scene-1', side: 'after' })
    assert.deepEqual(drop(0, 4.15), { anchorId: 'scene-4', side: 'before' })
    assert.deepEqual(drop(0, 4.85), { anchorId: 'scene-4', side: 'after' })
    assert.deepEqual(drop(5, 1.5), { anchorId: 'scene-1', side: 'before' })
    assert.deepEqual(drop(0, clips.length), { anchorId: 'scene-10', side: 'after' })
    assert.equal(drop(1, 1.4), null)
    assert.equal(drop(-1, 0), null)
  }
})
test('A two-frame cut fits at editing scale; fit to movie preserves the entire sequence', () => {
  const view = 1100,
    clip = spans[2],
    range = scaleRange('time', total, view)
  assert.equal(range.low * total, view)
  const scale = Math.min(range.high, (view * 0.8) / clip.length)
  const left = fitAt(clip.start, clip.length, total, view, scale)
  assert.ok(clip.start * scale >= left && (clip.start + clip.length) * scale <= left + view)
  assert.ok(clip.length * scale > view * 0.75)
  assert.equal(tickStep(range.high), 1 / 24)
  assert.ok(scaleRange('shots', 100, view).start >= 180)
  assert.ok(scaleRange('shots', 1, view).high > 72 * 53)
})
