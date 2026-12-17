import test from 'node:test'
import assert from 'node:assert/strict'
import { blankProject, blankScene } from '../src/model.ts'
import { isProject, mapProjectMedia } from '../src/package.ts'

test('The portable package rewrites only media references', () => {
  const p = blankProject('Проба', 'create'),
    s = blankScene('План')
  p.scenes = [s]
  p.musicBed = { url: 'asset:drawing', name: 'Тема.mp3', gain: .35, fadeIn: .4, fadeOut: .6, duration: 30 }
  p.wizard = { script: 'asset:drawing', attachments: [{ name: 'Фото', mime: 'image/png', url: 'asset:drawing' }],
    guides: { look: { url: 'asset:drawing' } }, voices: {}, notes: [] }
  s.audioLanes = { music: { gain: .25, fadeIn: .5, fadeOut: .5, muted: true } }
  s.script = 'asset:drawing'
  s.keys.first.image = 'asset:drawing'
  const motion = {url: 'asset:drawing', start: 0, duration: 5, hasAudio: false}
  s.motionGuide = {sourceKey: 'stamp', aspect: '9:16', seconds: 5, outline: motion, clay: motion, poster: 'asset:drawing'}
  s.keys.last.originalImage = 'asset:drawing'
  s.keys.last.geometryOnly = true
  s.keys.last.preserveSmallObjects = false
  s.frameReferences = [{ image: 'asset:drawing', label: 'Другая сцена · Конечный кадр', target: 'first' }]
  const reference = { image: 'asset:drawing', label: 'Станция' }
  s.keys.last.references = [reference]
  s.middleKeys = [{ id: 'middle', image: '/media/s1-a.webp', sketch: '', at: 1.5, references: [reference] }]
  const copy = mapProjectMedia(p, (key) => (key === 'asset:drawing' ? 'asset:new-id' : key))
  assert.equal(copy.scenes[0].keys.first.image, 'asset:new-id')
  assert.equal(copy.scenes[0].motionGuide.outline.url, 'asset:new-id')
  assert.equal(copy.scenes[0].motionGuide.clay.url, 'asset:new-id')
  assert.equal(copy.scenes[0].motionGuide.poster, 'asset:new-id')
  assert.equal(copy.scenes[0].keys.last.originalImage, 'asset:new-id')
  assert.equal(copy.scenes[0].keys.last.geometryOnly, true)
  assert.equal(copy.scenes[0].keys.last.preserveSmallObjects, false)
  assert.equal(copy.musicBed.url, 'asset:new-id')
  assert.equal(copy.wizard.attachments[0].url, 'asset:new-id')
  assert.equal(copy.wizard.guides.look.url, 'asset:new-id')
  assert.equal(copy.wizard.script, 'asset:drawing')
  assert.deepEqual(copy.scenes[0].audioLanes, s.audioLanes)
  assert.deepEqual(copy.scenes[0].frameReferences, [{ ...s.frameReferences[0], image: 'asset:new-id' }])
  assert.deepEqual(copy.scenes[0].middleKeys[0].references, [{ ...reference, image: 'asset:new-id' }])
  assert.deepEqual(copy.scenes[0].keys.last.references, copy.scenes[0].middleKeys[0].references)
  assert.equal(copy.scenes[0].script, 'asset:drawing')
  assert.equal(s.keys.first.image, 'asset:drawing')
  assert.equal(isProject(copy), true)
  copy.scenes[0].middleKeys[0].references.push(reference, reference)
  assert.equal(isProject(copy), false)
})
test('Incomplete objects and duplicate scene IDs are rejected before import', () => {
  const p = blankProject('Проба', 'create')
  p.scenes = [blankScene('План')]
  assert.equal(isProject(p), true)
  assert.equal(isProject({ ...p, scenes: [...p.scenes, ...p.scenes] }), false)
  assert.equal(isProject({ ...p, visuals: [{ name: 'Кукла', looks: [] }] }), false)
  assert.equal(isProject({ ...p, resolution: 'bad' }), false)
  for (const resolution of ['360p', '480p', '768p', '1440p', '2160p'])
    assert.equal(isProject({ ...p, resolution }), true)
  assert.equal(isProject({ ...p, scenes: [{ ...p.scenes[0], mix: {} }] }), false)
})
