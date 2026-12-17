import assert from 'node:assert/strict'
import test from 'node:test'
import {
  blankProject,
  blankScene,
  frameSpec,
  middleTarget,
  pickedKeys,
  replaceKey,
  setPickedKeys,
  sliceScene,
  removeTake,
  resultFrameAt,
  resultFrames,
  takeVersion,
} from '../src/model.ts'
import { chooseVideoModel, connectVideoProvider, modelsForInput, modelsForWorkMode, videoSetup } from '../src/videoGeneration.ts'
import { isProject, mapProjectMedia } from '../src/package.ts'

test('automatic selection prefers connected RunPod models and respects a model or provider chosen by the author', () => {
  const cloud = { id: 'other', provider: 'runware', configured: true }
  const runpod = { id: 'custom-profile', provider: 'runpod', configured: true }
  const catalog = [cloud, runpod]
  assert.equal(chooseVideoModel(catalog, undefined, '')?.id, runpod.id)
  assert.equal(chooseVideoModel(catalog, cloud.id, runpod.id)?.id, cloud.id)
  assert.equal(chooseVideoModel(catalog, undefined, cloud.id)?.id, cloud.id)
  assert.equal(chooseVideoModel(catalog, undefined, runpod.id, 'runware')?.id, cloud.id)
  assert.equal(chooseVideoModel([cloud, { ...runpod, configured: false }], undefined, runpod.id)?.id, cloud.id)
})

const models = [
  {
    id: 'frames',
    provider: 'vidu',
    modes: ['frames-to-video', 'text-to-video'],
    endOnlyMode: 'reference',
    configured: true,
    minSeconds: 1,
    maxSeconds: 16,
    integerSeconds: true,
    lastFrame: true,
    resolutions: ['540p', '720p'],
    modelAudio: { default: true },
  },
  {
    id: 'fixed',
    provider: 'fal',
    modes: ['frames-to-video'],
    configured: true,
    durations: [5, 10],
    resolutions: ['1080p'],
  },
  {
    id: 'edit',
    provider: 'vidu',
    modes: ['video-to-video'],
    configured: true,
    minSeconds: 3,
    maxSeconds: 15,
    resolutions: ['540p'],
  },
]

test('Video readiness reports a missing provider and uses any supported single scene input', () => {
  const project = blankProject('Монтаж', 'create')
  const scene = blankScene('Сцена', 5)
  const offline = [
    { ...models[0], configured: false },
    { ...models[0], id: 'local/animatic', provider: 'local' },
  ]
  for (const input of ['script', 'first', 'last']) {
    const shot = input === 'script'
      ? { ...scene, script: 'Камера приближается' }
      : { ...scene, keys: { ...scene.keys, [input]: { image: 'frame', sketch: '', chosen: true } } }
    const unavailable = videoSetup(project, shot, offline, 'frames', {})
    assert.equal(unavailable.needsProvider, true)
    assert.equal(unavailable.problem, connectVideoProvider)
    const connected = videoSetup(project, shot, models, 'frames', {})
    assert.equal(connected.needsProvider, false)
    assert.equal(connected.problem, '')
  }
})

test('A text-capable model can generate without picked frames in the project work modes', () => {
  const p = blankProject('Монтаж', 'create')
  const s = { ...blankScene('Сцена', 5), script: 'Камера отъезжает.', middleKeys: [] }
  const ltx = {
    ...models[0], id: 'ltx', provider: 'runpod', maxImages: 1,
    modes: [...models[0].modes, 'reference-to-video'],
    workModes: ['photo-prompt', 'photo-audio-prompt'],
    referenceFields: ['image', null, 'audio'], audioReferenceWithoutFrames: true,
  }
  const wan = { ...models[1], id: 'wan', provider: 'runpod', workModes: ['photo-prompt'] }
  const setup = (model) => videoSetup(p, s, [ltx, wan], 'ltx', { model })
  for (const mode of ltx.workModes) {
    p.workMode = mode
    const result = setup('ltx')
    assert.deepEqual([result.frames, result.minimum, result.problem], [[], 0, ''])
  }
  p.workMode = 'photo-prompt'
  assert.equal(setup('wan').problem, 'Добавьте ключевой кадр.')
  s.script = ''
  assert.equal(setup('ltx').problem, 'Добавьте описание сцены, начальный или конечный кадр.')
})

const legacyH3 = 'runpod/minimax-h3/references'
const h3 = {
  id: 'runpod/minimax-h3', aliases: [legacyH3], label: 'MiniMax H3', provider: 'runpod', configured: true,
  workModes: ['photo-prompt', 'photo-audio-prompt'], modes: ['frames-to-video', 'text-to-video', 'reference-to-video'],
  maxImages: 8, selectionLimit: 8, visualRefs: 9, endOnlyMode: 'native', resolutions: ['768p'],
  referenceFields: ['ref_images', 'ref_videos', 'ref_audios'], audioReferenceWithoutFrames: true,
  modelAudio: { default: true, withoutReference: true },
}

test('Runpod H3 is ready with a description, the opening frame, or the closing frame', () => {
  const project = blankProject('Вход', 'create')
  const scene = blankScene('Зал', 6)
  const cases = [['Камера движется.', '', ''], ['', 'opening', ''], ['  ', '', 'closing'], ['', 'opening', 'closing'], ['  ', '', '']]
  for (const workMode of h3.workModes) {
    project.workMode = workMode
    for (const [script, first, last] of cases) {
      scene.script = script
      scene.keys.first = { image: first || 'unselected-opening', sketch: '', chosen: !!first }
      scene.keys.last = { image: last || 'unselected-closing', sketch: '', chosen: !!last }
      const { problem, spec } = videoSetup(project, scene, [h3], h3.id, {})
      assert.deepEqual([spec.start, spec.end], [first, last])
      assert.equal(problem, script.trim() || first || last ? '' : 'Добавьте описание сцены, начальный или конечный кадр.')
    }
  }
})

test('Runpod H3 accepts a visible action written only in the director panel', () => {
  const project = blankProject('Волга', 'create')
  project.workMode = 'photo-prompt'
  const scene = blankScene('Коса', 6)
  scene.direction = { action: 'Катер отходит от берега.' }
  assert.equal(videoSetup(project, scene, [h3], h3.id, {}).problem, '')
  scene.direction = { action: '  ', sound: 'Плеск' }
  assert.match(videoSetup(project, scene, [h3], h3.id, {}).problem, /описание сцены/)
  scene.keys.last.prompt = 'Катер скрывается за поворотом.'
  assert.equal(videoSetup(project, scene, [h3], h3.id, {}).problem, '')
})

test('One Runpod H3 choice restores the old profile and uses both timeline input groups in either work mode', () => {
  const project = blankProject('Вход', 'create')
  const scene = blankScene('Зал', 8)
  project.scenes = [scene]
  scene.script = 'Существо вбегает, люди разбегаются.'
  scene.mix.voice.url = 'speech'
  const other = { ...models[0], workModes: h3.workModes }
  for (const workMode of h3.workModes) {
    project.workMode = workMode
    for (const [keys, references] of [[true, true], [true, false], [false, true]]) {
      scene.keys.first = { chosen: keys, image: 'opening', sketch: '' }
      scene.keys.last = { chosen: keys, image: 'closing', sketch: '' }
      scene.middleKeys = keys ? [{ at: 4, image: 'middle', sketch: '' }] : []
      scene.frameReferences = references ? ['Существо', 'Зал'].map((image) => ({ image, label: image, target: 'scene' })) : []
      const setup = videoSetup(project, scene, [other, h3], other.id, { model: legacyH3 })
      assert.equal(setup.problem, '')
      assert.equal(setup.spec.model, h3.id)
      assert.equal(setup.spec.useAudioReference, workMode === 'photo-audio-prompt')
      assert.deepEqual(setup.frames, keys ? ['opening', 'middle', 'closing'] : [])
      assert.deepEqual(setup.spec.refs, references ? ['Существо', 'Зал'] : [])
    }
    scene.frameReferences = []
    scene.middleKeys = [{
      id: 'door', at: 4, image: '', sketch: '', chosen: false, prompt: 'У двери',
      references: [{ image: 'door-photo', label: 'Дверь' }],
    }]
    const timed = videoSetup(project, scene, [h3], h3.id, {})
    assert.deepEqual([timed.frames, timed.spec.refs, timed.problem], [[], ['door-photo'], ''])
  }
})

test('Hosted H3 counts references attached to individual keys and leaves uploaded speech duration to preflight', () => {
  const project = { ...blankProject('Монтаж', 'create'), workMode: 'photo-audio-prompt' }
  const scene = { ...blankScene('Зал', 5), script: 'Камера движется по залу.' }
  scene.keys.first = { ...scene.keys.first, image: 'first', chosen: true, references: [{ image: 'portrait', label: 'Гость' }] }
  scene.frameReferences = [{ image: 'room', label: 'Зал', target: 'scene' }]
  scene.mix.voice = { ...scene.mix.voice, url: '/media/voice.wav' }
  const model = {
    ...models[0], id: 'copy', templateId: 'minimax:h3@max-refs', provider: 'runware',
    workModes: ['photo-audio-prompt'], modes: ['reference-to-video'], maxImages: 9, visualRefs: 9,
    referenceFields: ['referenceImages', 'referenceVideos', 'referenceAudios'], referenceImageRoles: true,
  }
  const setup = (m, choices = {}) => videoSetup(project, scene, [m], m.id, choices)
  const hosted = setup(model)
  assert.deepEqual(hosted.spec.refs, ['room', 'portrait'])
  assert.equal(hosted.automaticSeconds, false)
  const timed = { ...model, referenceAudioSetsMinimum: true }
  assert.equal(setup(timed).automaticSeconds, true)
  assert.equal(setup(timed, { seconds: 8 }).automaticSeconds, false)
  assert.equal(setup(timed, { useAudioReference: false }).automaticSeconds, false)
})

test('LTX accepts a voice track alone and keeps the closing frame in audio mode', () => {
  const project = blankProject('Монтаж', 'create')
  const scene = { ...blankScene('Без описания', 3), middleKeys: [] }
  const ltx = {
    ...models[0], id: 'runpod/ltx-2.5-dev-22b', provider: 'runpod', maxImages: 2,
    modes: [...models[0].modes, 'reference-to-video'], workModes: ['photo-audio', 'photo-audio-prompt'],
    referenceFields: ['image', null, 'audio'], audioReferenceWithoutFrames: true, fixedReferenceAudio: true,
    referenceAudioSetsMinimum: true, endOnlyMode: 'native', integerSeconds: false,
    modelAudio: { default: true, withoutReference: true },
  }
  const setup = (choices = {}) => videoSetup(project, scene, [ltx], ltx.id, choices)
  scene.mix.voice = { url: '/media/voice.wav', gain: 1, muted: false, name: 'Реплика' }
  scene.voiceover = { track: scene.mix.voice.url, seconds: 1.25, lines: [{ text: 'Пойдём!' }] }
  for (const mode of ltx.workModes) {
    project.workMode = mode
    const form = setup()
    assert.equal(form.problem, '')
    assert.equal(form.mode, 'reference')
    assert.equal(form.spec.seconds, mode === 'photo-audio' ? 1.25 : 3)
    assert.equal(form.showsModelAudio, false)
    assert.equal(form.spec.audio, undefined)
    assert.ok(setup({ useAudioReference: false }).problem)
  }
  assert.equal(setup({ useAudioReference: false }).spec.audio, true)
  scene.keys.last = { image: 'closing', chosen: true, sketch: '' }
  assert.equal(setup().endOnly, true)
  scene.keys.first = { image: 'opening', chosen: true, sketch: '' }
  assert.deepEqual(setup().frames, ['opening', 'closing'])
  project.audioMuted = { voice: true }
  assert.equal(setup().problem, '')
  assert.equal(setup().spec.useAudioReference, false)
  project.workMode = 'photo-audio'
  assert.match(setup().problem, /Добавьте запись/)
})

test('Model sound follows the selected profile across project work modes and is separate from speech', () => {
  const project = blankProject('Монтаж', 'create')
  const scene = { ...blankScene('Дождь', 5), script: 'Слышен шум дождя.' }
  scene.mix.voice = { ...scene.mix.voice, url: '/media/voice.wav' }
  const vidu = { ...models[0], workModes: ['photo-prompt'] }
  const references = {
    ...models[0], provider: 'runware', id: 'references', modes: ['reference-to-video'],
    workModes: ['photo-audio-prompt', 'photo-video-prompt', 'photo-audio-video-prompt'],
    referenceFields: ['referenceImages', 'referenceVideos', 'referenceAudios'],
  }
  const silent = { ...models[1], workModes: ['photo-prompt'] }
  for (const [model, mode] of [[vidu, 'photo-prompt'], ...references.workModes.map((mode) => [references, mode])]) {
    project.workMode = mode
    const setup = (choices) => videoSetup(project, scene, [model], model.id, choices)
    const expectedReference = mode.includes('audio')
    assert.deepEqual([setup({}).showsModelAudio, setup({}).spec.audio, setup({}).spec.useAudioReference], [true, true, expectedReference])
    assert.deepEqual([setup({ audio: false }).spec.audio, setup({ audio: false }).spec.useAudioReference], [false, expectedReference])
  }
  project.workMode = 'photo-prompt'
  const form = videoSetup(project, scene, [vidu, silent], vidu.id, { model: silent.id, audio: true })
  assert.equal(form.showsModelAudio, false)
  assert.equal(form.spec.audio, undefined)
})

test('Quick video and the settings drawer resolve the same inputs, saved choices and model limits', () => {
  const p = blankProject('Монтаж', 'adapt'),
    s = blankScene('Первый', 2.5)
  s.frames = [
    { at: 0, image: 'head' },
    { at: 2.4, image: 'tail' },
  ]
  const setup = (choices) => videoSetup(p, s, models, 'frames', choices)
  assert.equal(setup({}).spec.audio, false)
  assert.equal(setup({ audio: true }).spec.audio, true)
  assert.equal(setup({ model: 'fixed' }).spec.audio, undefined)
  assert.deepEqual([setup({}).spec.start, setup({}).spec.end], ['', ''])
  assert.equal(setup({}).problem, 'Добавьте описание сцены, начальный или конечный кадр.')
  s.script = 'Дверь открывается'
  assert.equal(setup({}).problem, '')
  s.script = ' '
  s.keys.last = { image: 'tail', sketch: '', chosen: true }
  s.middleKeys = []
  assert.deepEqual([setup({}).spec.start, setup({}).spec.end, setup({}).problem], ['', 'tail', ''])
  delete s.middleKeys
  s.keys.first = { image: 'head', sketch: '', chosen: true }
  s.keys.last = { image: 'tail', sketch: '' }
  assert.equal(setup({ model: 'fixed' }).missingKeys, false)
  s.keys.last.chosen = true
  assert.equal(setup({}).spec.seconds, 3)
  const fixed = setup({ model: 'fixed' })
  assert.deepEqual(
    [fixed.spec.model, fixed.spec.resolution, fixed.spec.seconds],
    ['fixed', '1080p', 5],
  )
  const saved = setup({ model: 'frames', resolution: '720p', seconds: 7 })
  assert.deepEqual(
    [saved.spec.resolution, saved.spec.seconds, saved.spec.start, saved.spec.end, saved.problem],
    ['720p', 7, 'head', 'tail', ''],
  )
  assert.ok(setup({ seconds: 0 }).problem)
  s.frameReferences = ['garage', 'workbench'].map((image) => ({ image, label: image, target: 'scene' }))
  const withReferences = (limits) => videoSetup(p, s, [{ ...models[0], ...limits }], 'frames', {})
  assert.match(withReferences({ visualRefs: 1 }).problem, /Лимит референсов для этой модели — 1/)
  assert.match(withReferences({ visualRefs: 3, combinedImageLimit: 3 }).problem, /до 3 изображений/)
  assert.equal(withReferences({ visualRefs: 2, combinedImageLimit: 4 }).problem, '')
  assert.equal(setup({}).problem, '')
  s.frameReferences[1].target = 'last'
  assert.deepEqual(withReferences({ visualRefs: 1 }).spec.refs, ['garage'])
  assert.equal(withReferences({ visualRefs: 1 }).problem, '')
  s.source = { url: 'source', poster: 'poster', duration: 4.25, start: 10 }
  const edit = setup({ inputMode: 'video', seconds: 10 })
  assert.equal(edit.spec.model, 'edit')
  assert.equal(edit.spec.seconds, 4.25)
  assert.equal(edit.problem, '')
  const fallback = videoSetup(
    p,
    s,
    models.map((m) => ({ ...m, configured: m.id !== 'frames' })),
    'fixed',
    { model: 'frames' },
  )
  assert.deepEqual([fallback.spec.model, fallback.problem], ['fixed', ''])
})

test('Provider and input selection offer only connected video models and replace an unavailable preference', () => {
  const p = blankProject('Сцены', 'edit'),
    s = blankScene('План', 3)
  s.source = { url: 'clip', poster: '', duration: 2.25, start: 12 }
  s.keys.first.image = 'head'
  s.keys.last.image = 'tail'
  const still = {
    configured: true,
    label: 'Kling',
    modes: ['frames-to-video'],
    workModes: ['photo-prompt'],
    resolutions: ['720p'],
    maxImages: 1,
  }
  const catalog = [
    { ...still, id: 'rw/kling', provider: 'runware' },
    { ...still, id: 'fal/kling', provider: 'fal', configured: false },
    { ...still, id: 'source', provider: 'runware', modes: ['video-to-video'], maxImages: 0 },
    { ...still, id: 'sound', provider: 'runware', modes: ['audio-to-video'] },
    { ...still, id: 'local', provider: 'local' },
  ]
  const frames = modelsForInput(catalog, 'frames')
  assert.deepEqual(
    frames.map((m) => m.id),
    ['rw/kling'],
  )
  assert.ok(!modelsForWorkMode(catalog, 'photo-prompt').some((model) => model.id === 'fal/kling'))
  assert.equal(chooseVideoModel(catalog, 'fal/kling', 'rw/kling', 'fal').id, 'rw/kling')
  const resolve = (inputMode, model) => videoSetup(p, s, catalog, 'rw/kling', { inputMode, model })
  const fallback = resolve('frames', 'fal/kling')
  assert.deepEqual([fallback.spec.model, fallback.problem], ['rw/kling', ''])
  const one = resolve('frames', 'rw/kling')
  assert.deepEqual(
    [one.spec.start, one.spec.end, one.spec.source, one.slots],
    ['head', '', undefined, ['first']],
  )
  s.keys.last.image = ''
  assert.equal(resolve('frames', 'rw/kling').problem, '')
  s.keys.last.image = 'tail'
  const edit = resolve('video', 'source')
  assert.deepEqual(
    [edit.spec.start, edit.spec.end, edit.spec.source, edit.slots, edit.problem],
    ['', '', s.source, [], ''],
  )
  const audio = resolve('audio', 'sound')
  assert.deepEqual(
    [audio.spec.seconds, audio.spec.source, audio.spec.end, audio.problem],
    [2.25, s.source, '', ''],
  )
  s.dialogue = { status: 'no_audio', language: 'und', cues: [] }
  assert.match(resolve('audio', 'sound').problem, /звуковой дорожки/)
  s.middleKeys = [{ at: 1, image: 'middle', sketch: '' }]
  s.mix.voice.url = '/media/approved.wav'
  const avatar = resolve('voice', 'sound')
  assert.deepEqual([avatar.frames, avatar.spec.start, avatar.spec.end, avatar.problem], [['head'], 'head', '', ''])
})

test('Frame shortcuts respect each storyboard endpoint and its own sketch', () => {
  const p = blankProject('Монтаж', 'adapt'),
    s = blankScene('План', 2)
  s.source = { url: 'video', poster: 'poster', duration: 2, start: 0 }
  s.storyboard = true
  s.frames = [
    { at: 0, image: 'raw' },
    { at: 0.3, image: 'first', origin: 'video' },
    { at: 1, image: 'last', origin: 'image' },
  ]
  assert.equal(frameSpec(p, s, 'last').start, 'last')
  s.keys.last.sketch = 'drawing'
  assert.equal(frameSpec(p, s, 'last').start, 'drawing')
  assert.equal(frameSpec(p, s, 'first').start, 'first')
  s.frames.splice(2, 0, { at: 0.3, image: 'opening drawing', origin: 'sketch' })
  s.frames.push({ at: 1, image: 'closing drawing', origin: 'sketch' })
  assert.equal(frameSpec(p, s, 'first').start, 'opening drawing')
  assert.equal(frameSpec(p, s, 'last').start, 'closing drawing')
  s.script = 'Бежевый мопс у кресла.'
  s.keys.last.prompt = 'Камера сверху.'
  assert.equal(frameSpec(p, s, 'last').script, 'Бежевый мопс у кресла.\nКамера сверху.')
})

test('The result monitor splits the shot evenly and holds a sole key throughout', () => {
  const s = blankScene('План', 4)
  const at = (...fractions) => fractions.map((f) => resultFrameAt(resultFrames(s), f))
  assert.deepEqual(at(0), [''])
  s.frames = [
    { at: 0, image: 'raw-1' },
    { at: 3.9, image: 'raw-2' },
  ]
  assert.deepEqual(at(0, 0.49, 0.5, 1), ['raw-1', 'raw-1', 'raw-2', 'raw-2'])
  s.keys.last.image = 'last'
  assert.deepEqual(at(0, 0.5, 1), ['last', 'last', 'last'])
  s.keys.first.image = 'first'
  assert.deepEqual(at(0, 0.4999, 0.5, 1), ['first', 'first', 'last', 'last'])
})

test('Removing an older take preserves version numbers and the clip selected for the cut', () => {
  const p = blankProject('Монтаж', 'adapt'),
    s = blankScene('План', 2)
  s.takes = ['a', 'b', 'c'].map((id) => ({
    id,
    url: id,
    poster: '',
    start: 0,
    duration: 2,
    model: 'demo',
  }))
  s.takeId = 'c'
  p.scenes = [s]
  const next = removeTake(p, s.id, 'b')
  const shot = next.scenes[0]
  assert.deepEqual(
    shot.takes.map((t) => takeVersion(shot, t)),
    [1, 3],
  )
  assert.equal(shot.takeId, 'c')
  const removed = removeTake(next, s.id, 'c').scenes[0]
  assert.equal(removed.lastTakeVersion, 3)
  assert.equal(removed.takeId, '')
  assert.equal(s.takes.length, 3)
})

test('Checked keys keep their order, identity, limits and package media through edits and cuts', () => {
  const p = blankProject('Фильм', 'adapt'),
    s = blankScene('Сцена', 4)
  s.source = { url: '/media/s1-a.mp4', poster: '', start: 0, duration: 4 }
  const frame = (n) => ({
    at: n / 2,
    image: '/media/k' + n + '.webp',
    sketch: '',
    sourceIndex: 5 * n,
  })
  Object.assign(s, setPickedKeys([5, 1, 3, 0, 7, 6, 4, 2].map(frame)))
  const all = pickedKeys(s)
  const catalog = [
    { ...models[0], maxImages: 15, selectionLimit: 8, referenceFrames: true, lastFrame: false },
  ]
  const setup = () => videoSetup(p, s, catalog, 'frames', {})
  assert.deepEqual(
    setup().spec.frameImages,
    Array.from({ length: 8 }, (_, n) => frame(n).image),
  )
  assert.equal(setup().problem, '')
  assert.match(videoSetup(p, s, models, 'frames', {}).problem, /выбрано 8/)
  const target = middleTarget(all[3])
  Object.assign(
    s,
    replaceKey(s, target, { ...all[3], image: '/media/new.webp', prompt: 'Сумерки' }),
  )
  assert.equal(frameSpec(p, s, target).script, 'Сумерки')
  assert.equal(setup().frames[3], '/media/new.webp')
  p.scenes = [s]
  const packed = mapProjectMedia(p, (k) => k.replace('new.webp', 'export.webp'))
  assert.ok(isProject(packed))
  assert.equal(packed.scenes[0].middleKeys[2].image, '/media/export.webp')
  const cut = pickedKeys(sliceScene(s, 1, 3))
  assert.deepEqual(
    cut.map((k) => k.at),
    [0, 0.5, 1, 1.5],
  )
  Object.assign(s, setPickedKeys([all[4]]))
  assert.deepEqual(setup().frames, [all[4].image])
  assert.equal(setup().problem, '')
  Object.assign(s, setPickedKeys([]))
  assert.ok(setup().missingKeys)
  assert.deepEqual(resultFrames(s), [])
})
