import assert from 'node:assert/strict'
import test from 'node:test'
import {
  blankProject,
  blankScene,
  moveScene,
  removeTake,
  splitScene,
  trimScene,
  updateScene,
} from '../src/model.ts'
import { HistoryConflict, projectEdit, sceneEdit } from '../src/projectHistory.ts'

const take = (id, version = 1) => ({
  id,
  version,
  url: `/media/${id}.mp4`,
  poster: '',
  model: 'test',
  start: 3,
  duration: 8,
})
const project = (...names) => ({
  ...blankProject('Монтаж', 'edit'),
  scenes: names.map((name) => ({ ...blankScene(name, 8), id: name })),
})
const saved = (value) => JSON.parse(JSON.stringify(value))
const order = (value) => value.scenes.map((scene) => scene.id)

test('undo restores the deleted scene and its media between its neighbours while preserving a background result', () => {
  const before = project('a', 'b', 'c')
  const [a, b, c] = before.scenes
  b.source = take('source')
  b.takes = [take('cut')]
  b.takeId = 'cut'
  b.mix.voice.url = '/media/voice.wav'
  const after = { ...before, scenes: [a, c] }
  const entry = projectEdit(before, after, 'Delete')
  const background = updateScene(
    saved(after),
    'c',
    { takes: [take('worker')], takeId: 'worker' },
    false,
  )
  const restored = entry.apply({ ...background, updatedAt: 20 }, 'undo')
  assert.deepEqual(order(restored), ['a', 'b', 'c'])
  assert.deepEqual(restored.scenes[1], { ...b, revision: b.revision + 1 })
  assert.equal(restored.scenes[2].takeId, 'worker')
  const redone = entry.apply(saved(restored), 'redo')
  assert.deepEqual(redone.scenes, background.scenes)
  assert.equal(redone.updatedAt, 20)
})

test('a cut is one step and restores both ranges and stable IDs after a server round trip', () => {
  const before = project('a', 'b')
  const [a] = before.scenes
  a.source = { ...take('source'), start: 15 }
  a.takes = [take('cut')]
  a.takeId = 'cut'
  const cut = splitScene(before, a, 2, 'right')
  const entry = projectEdit(before, cut, 'Split')
  const undone = entry.apply(saved(cut), 'undo')
  assert.deepEqual(order(undone), ['a', 'b'])
  assert.deepEqual(undone.scenes[0].source, a.source)
  assert.deepEqual(undone.scenes[0].takes, a.takes)
  assert.ok(undone.scenes[0].revision > cut.scenes[0].revision)
  const redone = entry.apply(saved(undone), 'redo')
  assert.deepEqual(order(redone), ['a', 'right', 'b'])
  assert.deepEqual(
    redone.scenes.map((scene) => scene.takes),
    cut.scenes.map((scene) => scene.takes),
  )
  assert.ok(redone.scenes[0].revision > undone.scenes[0].revision)
  assert.deepEqual(order(entry.apply(saved(redone), 'undo')), ['a', 'b'])
})

test('trim undo and redo restore take ranges without dropping the locked selection or preview', () => {
  const before = project('a', 'b')
  const [a, b] = before.scenes
  a.source = { ...take('source'), start: 15 }
  a.takes = [take('selected', 2), { ...take('preview', 4), duration: 6 }]
  a.takeId = 'selected'
  a.takeLocked = true
  a.previewTakeId = 'preview'
  a.transitionEnd = { type: 'fadewhite', frames: 24 }
  const after = { ...before, scenes: [trimScene(a, 0, 7), b] }
  const entry = projectEdit(before, after, 'Trim')
  const restored = entry.apply(saved(after), 'undo')
  assert.deepEqual(restored.scenes[0].source, a.source)
  assert.deepEqual(restored.scenes[0].takes, a.takes)
  assert.equal(restored.scenes[0].seconds, 8)
  assert.equal(restored.scenes[0].takeId, 'selected')
  assert.equal(restored.scenes[0].takeLocked, true)
  assert.equal(restored.scenes[0].previewTakeId, 'preview')
  assert.deepEqual(restored.scenes[0].transitionEnd, a.transitionEnd)
  assert.ok(restored.scenes[0].revision > after.scenes[0].revision)
  const redone = entry.apply(saved(restored), 'redo')
  assert.deepEqual(redone.scenes[0].source, after.scenes[0].source)
  assert.deepEqual(redone.scenes[0].takes, after.scenes[0].takes)
  assert.equal(redone.scenes[0].seconds, 7)
  assert.equal(redone.scenes[0].takeLocked, true)
  assert.equal(redone.scenes[0].previewTakeId, 'preview')
  assert.ok(redone.scenes[0].revision > restored.scenes[0].revision)
  assert.deepEqual(redone.scenes[1], b)
})

test('undoing a reorder preserves a newly inserted scene and edits to a moved scene', () => {
  const before = project('a', 'b', 'c')
  const after = moveScene(before, 'a', 'c', 'after')
  const entry = projectEdit(before, after, 'Move')
  const withImport = updateScene(
    {
      ...after,
      scenes: after.scenes.toSpliced(1, 0, { ...blankScene('imported'), id: 'imported' }),
    },
    'a',
    { script: 'Edited in another tab' },
  )
  const restored = entry.apply(withImport, 'undo')
  assert.deepEqual(order(restored), ['a', 'imported', 'b', 'c'])
  assert.equal(restored.scenes[0].script, 'Edited in another tab')
  assert.deepEqual(entry.apply(restored, 'redo'), withImport)
})

test('undoing a take removal retains newly generated takes and reserves version numbers', () => {
  const before = project('a')
  before.scenes[0].takes = [take('old', 4)]
  before.scenes[0].takeId = 'old'
  const after = removeTake(before, 'a', 'old')
  const entry = projectEdit(before, after, 'Remove take')
  const generated = {
    ...after.scenes[0],
    takes: [take('new', 5)],
    lastTakeVersion: 5,
    previewTakeId: 'new',
  }
  const restored = entry.apply({ ...after, scenes: [generated] }, 'undo').scenes[0]
  assert.deepEqual(
    restored.takes.map((item) => item.id),
    ['old', 'new'],
  )
  assert.equal(restored.lastTakeVersion, 5)
  assert.equal(restored.previewTakeId, 'new')
  assert.deepEqual(entry.apply({ ...after, scenes: [restored] }, 'redo').scenes[0], generated)
})

test('a conflicting cut undo leaves both scenes and the new right-hand take intact', () => {
  const before = project('a')
  const cut = splitScene(before, before.scenes[0], 2, 'right')
  const entry = projectEdit(before, cut, 'Split')
  const withTake = updateScene(cut, 'right', { takes: [take('new')], takeId: 'new' }, false)
  assert.throws(() => entry.apply(withTake, 'undo'), HistoryConflict)
  assert.deepEqual(order(withTake), ['a', 'right'])
  assert.equal(withTake.scenes[1].takeId, 'new')
})

test('independent mixer fields and background changes survive history playback', () => {
  const before = project('a')
  const after = { ...before, audioMuted: { voice: true } }
  const entry = projectEdit(before, after, 'Mute voice')
  assert.equal(entry.apply(after, 'undo').audioMuted, undefined)
  const changed = { ...after, audioMuted: { voice: true, music: true } }
  assert.deepEqual(saved(entry.apply(changed, 'undo')).audioMuted, { music: true })
  const original = before.scenes[0]
  const selected = {
    ...original,
    mix: { ...original.mix, voice: { ...original.mix.voice, url: '/media/take.wav' } },
  }
  const selection = sceneEdit(original, selected, 'Select voice')
  const generated = { ...selected, takes: [take('worker')] }
  const restored = selection.apply({ ...before, scenes: [generated] }, 'undo').scenes[0]
  assert.equal(restored.mix.voice.url, '')
  assert.deepEqual(restored.takes, generated.takes)
})

test('a new timestamp, unchanged scene data and placeholder optional fields do not produce history', () => {
  const before = project('a')
  const after = updateScene(saved(before), 'a', { name: 'a', previewTakeId: undefined })
  assert.equal(projectEdit(before, { ...after, updatedAt: 100 }, 'No-op'), undefined)
})

test('a server-assigned folder reference survives redo without touching unrelated saved fields', () => {
  const before = project('a')
  const visual = { id: 'new', kind: 'Фон', name: 'Вокзал', looks: [] }
  const after = { ...before, visuals: [visual] }
  const canonical = { ...after, visuals: [{ ...visual, folderVisualId: 'library' }] }
  const stored = updateScene(canonical, 'a', { name: 'Updated elsewhere' })
  const entry = projectEdit(before, after, 'Add a reference', stored)
  const undone = entry.apply(saved(stored), 'undo')
  assert.deepEqual(undone.visuals, [])
  assert.equal(undone.scenes[0].name, 'Updated elsewhere')
  assert.deepEqual(entry.apply(undone, 'redo').visuals, canonical.visuals)
})
