import test from 'node:test'
import assert from 'node:assert/strict'
import { sceneFrames, visibleFrames } from '../src/sourceFrames.ts'
import { blankScene, sliceScene } from '../src/model.ts'

test('Every decoded frame in a cut is available without counting the three storyboard previews twice', () => {
  const scene = blankScene('План', 3)
  scene.source = { url: 'source', duration: 3, start: 191 / 24, poster: 'poster' }
  scene.frames = [0, 35, 71].map((n) => ({ at: n / 24, image: 'img' + n }))
  const index = { count: 1308, step: 1 / 24 }
  const book = sceneFrames(scene, index)
  assert.equal(book.count, 72)
  assert.equal(book.get(0).raw, 191)
  assert.equal(book.get(71).raw, 262)
  assert.equal(book.get(71).thumb, 'img71')
  assert.equal(sceneFrames(sliceScene(scene, 0, 1 / 24), index).count, 1)
  assert.equal(sceneFrames(sliceScene(scene, 0, 30 / 24), index).count, 30)
  assert.ok(visibleFrames(book, 210).length < visibleFrames(book, 650).length)
  assert.equal(visibleFrames(book, 5100).length, 72)
})
test('Manual images and a drawing are nested chronologically, leaving space in sparse scenes', () => {
  const scene = blankScene('Авторская сцена', 10)
  scene.frames = [
    { at: 0, image: 'a' },
    { at: 9, image: 'b', origin: 'sketch', id: 'b' },
  ]
  scene.sketch = 'b'
  const manual = sceneFrames(scene)
  assert.equal(manual.count, 2)
  const cells = visibleFrames(manual, 500)
  assert.equal(cells.length, 2)
  assert.ok(cells[1].x - (cells[0].x + cells[0].width) > 300)
  scene.source = { url: 'raw', start: 1, duration: 10, poster: '' }
  const withVideo = sceneFrames(scene, { count: 12, step: 1 })
  assert.equal(withVideo.count, 11)
  assert.equal(withVideo.get(9).raw, 10)
  assert.equal(withVideo.get(10).id, 'b')
})
test('Trimmed VFR material uses the presentation timestamps and retains a partially visible first frame', () => {
  const scene = blankScene('VFR', 0.28)
  scene.source = { url: 'raw', start: 0.09, duration: 0.28, poster: '' }
  const book = sceneFrames(scene, { count: 6, times: [0, 0.04, 0.11, 0.14, 0.3, 0.37] })
  assert.deepEqual(
    Array.from({ length: book.count }, (_, i) => book.get(i).raw),
    [1, 2, 3, 4],
  )
  assert.equal(book.get(0).at, 0)
  assert.equal(book.fromTime(0.1), 2)
})

test('A curated scene keeps sparse storyboard points and can expose every source frame again', () => {
  const scene = blankScene('Отбор', 3)
  scene.source = { url: 'raw', start: 1, duration: 3, poster: 'a' }
  scene.storyboard = true
  scene.frames = [
    { at: 0, image: 'a' },
    { at: 0.5, image: 'b', id: 'picked', origin: 'video', sourceIndex: 15 },
    { at: 2, image: 'c', id: 'draw', origin: 'sketch' },
  ]
  const index = { count: 50, step: 0.1 }
  const all = sceneFrames(scene, index),
    board = sceneFrames(scene, index, true)
  assert.equal(all.count, 31)
  assert.equal(board.count, 2)
  assert.equal(board.get(0).raw, 15)
  assert.equal(all.get(5).id, 'picked')
  const trimmed = sliceScene(scene, 1, 2.5)
  assert.deepEqual(
    trimmed.frames.map((f) => [f.at, f.image]),
    [
      [0, 'b'],
      [1, 'c'],
    ],
  )
  assert.equal(sceneFrames(trimmed, index, true).count, 2)
})
