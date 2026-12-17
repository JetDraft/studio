import { test } from 'node:test'
import assert from 'node:assert/strict'
import { blankScene, blankProject, removeTake, splitScene, updateScene } from '../src/model.ts'
import { pilotCandidate, filmStatus, sceneFlags, frameTime, localClock } from '../src/director.ts'
import { generationLabel } from '../src/generationActivity.ts'

function film() {
  const a = { id: 'a', start: 0, duration: 6, url: 'first', poster: 'poster', model: 'video' }
  const b = { ...a, id: 'b', duration: 3 }
  const scene = { ...blankScene('Взгляд'), takes: [a, b], takeId: 'a', takeLocked: true }
  return { ...blankProject('Фильм', 'create'), scenes: [scene] }
}

test('readiness uses mounted cuts, regardless of how many storyboard slots have images', () => {
  const p = film()
  assert.deepEqual(filmStatus(p), { total: 1, mounted: 1, seconds: 6, locked: 1, ready: true })
  assert.equal(filmStatus({ ...p, scenes: [] }).ready, false)
  const preview = { ...p.scenes[0], previewTakeId: 'b', direction: { at: 6 } }
  assert.equal(filmStatus({ ...p, scenes: [preview] }).seconds, 6)
  assert.equal(sceneFlags(preview).length, 2)
})

test('suggest a challenging pilot among unmounted scenes only', () => {
  const p = film()
  const shot = blankScene('Акцент')
  shot.direction = { at: 2.5, sound: 'щелчок' }
  p.scenes.push(blankScene('Тишина'), shot)
  assert.equal(pilotCandidate(p).scene.id, shot.id)
  assert.equal(pilotCandidate(film()), undefined)
})

test('approved take cannot be replaced or removed accidentally', () => {
  const p = film(),
    id = p.scenes[0].id
  assert.equal(removeTake(p, id, 'a'), p)
  assert.equal(updateScene(p, id, { takeId: 'b' }), p)
  assert.equal(updateScene(p, id, { takeId: 'b', takeLocked: false }, false).scenes[0].takeId, 'b')
  assert.equal(removeTake(p, id, 'b').scenes[0].takes.length, 1)
})

test('a split keeps both mounted halves locked and shifts the event locally', () => {
  const p = film()
  const s = p.scenes[0]
  s.direction = { at: 4.5, beat: 'Щелчок', sound: 'Ручка' }
  s.title = 'Вечер'
  const [a, b] = splitScene(p, s, 3, 'right').scenes
  assert.ok(a.takeLocked && b.takeLocked)
  assert.equal(a.direction.at, undefined)
  assert.equal(b.direction.at, 1.5)
  assert.equal(b.title, undefined)
})

test('review timestamps and the balance hold are explicit', () => {
  assert.equal(frameTime(3.876), 93 / 24)
  assert.equal(localClock(59.999), '01:00,00')
  assert.equal(localClock(-0.5), '−00:00,50')
  assert.match(
    generationLabel({ phase: 'balance-hold', status: 'queued', spec: { kind: 'video' } }),
    /Пауза/,
  )
})
