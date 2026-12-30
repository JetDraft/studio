import test from 'node:test'
import assert from 'node:assert/strict'
import { sliceDialogue } from '../src/dialogue.ts'

test('spoken words stay with their shot after a cut, manual fragments require a listening check', () => {
  const dialogue = {
    status: 'ready',
    language: 'ja',
    cues: [
      {
        start: 0.3,
        end: 2.4,
        kind: 'speech',
        speaker: 'on',
        text: 'またね',
        words: [
          { start: 0.3, end: 1.3, text: 'また' },
          { start: 1.8, end: 2.4, text: 'ね' },
        ],
      },
    ],
  }
  assert.equal(sliceDialogue(dialogue, 0, 1).cues[0].text, 'また')
  const second = sliceDialogue(dialogue, 1, 3).cues[0]
  assert.equal(second.text, 'ね')
  assert.equal(second.start, 0.8)
  assert.equal(sliceDialogue(dialogue, 2.6, 3).status, 'no_speech')
  const manual = { ...dialogue, cues: [{ ...dialogue.cues[0], words: undefined }] }
  assert.equal(sliceDialogue(manual, 1, 3).cues[0].kind, 'uncertain')
})
import {
  blankProject,
  blankScene,
  clipTime,
  frameSpec,
  missingFrameInput,
  spans,
  locate,
  remap,
  sliceScene,
  trimScene,
  splitScene,
  specFor,
  updateScene,
  moveScene,
  completeJob,
  nativeSoundTake,
  hasOnCameraSpeech,
  usesSeparateVoice,
  sceneSoundLayers,
  previewTake,
  resetSceneSound,
  voiceSoundTake,
  pickedKeys,
  setPickedKeys,
  timelineKeys,
  timecode,
} from '../src/model.ts'
import { assignedReferences, projectFrameOptions, setProjectFrameReference } from '../src/projectFrames.ts'

test('Folder sounds alone enable Effects playback and show their actual positions on the waveform', () => {
  const scene = blankScene('У реки', 6)
  scene.effectsShift = .25
  scene.audioLanes = { effects: { gain: .5, muted: false, fadeIn: 0, fadeOut: 0 } }
  scene.folderSounds = [
    { role: 'effect', url: 'srv:bell', at: .8, offset: .2, gain: .4 },
    { role: 'ambience', url: 'srv:wind', at: 1, gain: .3 },
    { role: 'music', url: 'srv:piano', at: 4, gain: .6 },
    { role: 'effect', at: 1, gain: 1 },
    { role: 'effect', url: 'srv:outside', at: 6, gain: 1 },
  ]
  const effects = () => sceneSoundLayers(scene, 6, false, 'effects')
  assert.deepEqual(effects(), [
    { asset: 'srv:bell', offset: .2, length: 6, gain: .2, repeat: false, delay: 1.05 },
    { asset: 'srv:wind', offset: 0, length: 6, gain: .15, repeat: true, delay: 1 },
    { asset: 'srv:piano', offset: 0, length: 6, gain: .3, repeat: true, delay: 4 },
  ])
  assert.deepEqual(sceneSoundLayers(scene, 6, false, 'voice'), [])
  assert.deepEqual(sceneSoundLayers(scene, 6, false, 'music'), [])
  scene.audioLanes.effects.muted = true
  assert.ok(effects().every((layer) => layer.gain === 0))
})

test('Resetting scene sound restores native audio and keeps recordings available', () => {
  const scene = blankScene('Перебивка')
  const defaults = blankScene('Настройки по умолчанию').mix
  const original = { id: 'original', url: '/media/original.mp4', start: 0, duration: 6 }
  const synced = { ...original, id: 'synced', parentTakeId: original.id, syncedVoice: '/media/voice.wav' }
  scene.takes = [original, synced]
  scene.takeId = synced.id
  scene.muteTake = true
  scene.mix.origin = { url: '/media/override.wav', name: 'Замена', gain: 0.2, muted: true }
  scene.mix.voice = { url: synced.syncedVoice, name: 'Речь', gain: 0.4, muted: false }
  scene.mix.music = { url: '/media/music.wav', name: 'Музыка', gain: 0.7, muted: false, offset: 1 }

  const reset = { ...scene, ...resetSceneSound(scene) }
  assert.equal(reset.muteTake, false)
  assert.equal(reset.takeId, synced.id)
  assert.deepEqual(reset.mix.origin, defaults.origin)
  assert.deepEqual(reset.mix.ambience, defaults.ambience)
  assert.deepEqual(reset.mix.voice, { ...scene.mix.voice, gain: defaults.voice.gain, muted: true })
  assert.deepEqual(reset.mix.music, { ...scene.mix.music, gain: defaults.music.gain, muted: true })
  assert.equal(nativeSoundTake(reset, synced), original)
  assert.equal(resetSceneSound(reset).audioReset, reset.audioReset + 1)
  assert.equal(scene.mix.voice.muted, false)
})

test('The waveform follows the current speech and uses embedded audio for its matching synchronized take', () => {
  const scene = blankScene('Диалог')
  const take = { id: 'synced', url: '/media/synced.mp4', syncedVoice: '/media/old.wav', start: 0, duration: 6 }
  scene.voiceover = { track: '/media/new.wav' }
  scene.takes = [take]
  scene.takeId = take.id
  scene.mix.voice.url = take.syncedVoice
  assert.equal(voiceSoundTake(scene, take), take)
  assert.equal(sceneSoundLayers(scene, 6)[0].asset, take.url)
  scene.mix.voice.url = scene.voiceover.track
  assert.equal(usesSeparateVoice(scene, take), true)
  assert.equal(voiceSoundTake(scene, take), undefined)
  assert.equal(sceneSoundLayers(scene, 6)[0].asset, scene.mix.voice.url)
  scene.voiceover.lines = [{ character: 'София' }]
  assert.equal(hasOnCameraSpeech(scene), true)
  scene.voiceover.lines[0].offscreen = true
  assert.equal(hasOnCameraSpeech(scene), false)
  scene.mix.voice.url = '/media/uploaded.wav'
  assert.equal(voiceSoundTake(scene, take), undefined)
  scene.mix.voice.url = scene.voiceover.track
  scene.voiceover.synthesis = { model: 'test', speed: 1, pause: 0, emotion: '' }
  assert.equal(voiceSoundTake(scene, take), undefined)
  assert.equal(voiceSoundTake(scene, { ...take, audioDriven: true }), undefined)
})

test('Scene moves use stable IDs, preserve the complete shot and keep intervening scenes in order', () => {
  const p = blankProject('Монтаж', 'create')
  const [a, b, c, d] = p.scenes = [blankScene('План', 6), blankScene('План', 3), blankScene('Вход', 2), blankScene('Финал', 4)]
  b.keys.first = { image: '/media/s1-a.webp', chosen: true, sketch: '' }
  b.takeId = 'chosen'
  b.mix.voice.url = '/media/voice.wav'
  const moved = moveScene(p, b.id, a.id, 'before')
  assert.equal(moved.scenes[0], b)
  assert.deepEqual(moved.scenes, [b, a, c, d])
  assert.equal(spans(moved.scenes, 'source')[1].start, b.seconds)
  assert.deepEqual(p.scenes, [a, b, c, d])
  assert.equal(moveScene(moved, b.id, a.id, 'before'), moved)
  assert.equal(moveScene(moved, b.id, b.id, 'after'), moved)
  const added = blankScene('Новая сцена')
  const fresh = { ...moved, scenes: [added, ...moved.scenes] }
  assert.deepEqual(moveScene(fresh, b.id, d.id, 'after').scenes, [added, a, c, d, b])
  assert.throws(() => moveScene(fresh, 'deleted', a.id, 'before'), /удалена/)
  assert.throws(() => moveScene(fresh, a.id, 'deleted', 'after'), /удалена/)
})

test('The gallery offers current keyframes, hides replacements in flight and keeps assigned references independent', () => {
  const p = blankProject('Фильм', 'create')
  const donor = blankScene('Гараж'), subject = blankScene('Клоун')
  p.scenes = [subject, blankScene('Переход'), donor]
  donor.keys.last = { image: '/media/s1-a.webp', sketch: '', chosen: true }
  const job = { projectId: p.id, sceneId: donor.id, name: donor.name, time: 1, spec: { kind: 'image', slot: 'last' }, status: 'done', output: donor.keys.last.image }
  const frames = projectFrameOptions(p, [job, { ...job, status: 'stale', output: '/media/s2-a.webp' },
    { ...job, sceneId: 'removed', output: '/media/s3-a.webp' }, { ...job, projectId: 'other', output: 'foreign' },
    { ...job, spec: { kind: 'image', lookName: 'Образ' }, output: 'look' }, { ...job, status: 'error', output: 'failed' }])
  assert.deepEqual(frames.map((f) => f.image), ['/media/s1-a.webp'])
  assert.deepEqual(projectFrameOptions(p, [job, {...job, status: 'queued', output: ''}]), [])
  assert.deepEqual(projectFrameOptions(p, [job], (id, slot) => id === donor.id && slot === 'last'), [])
  const chosen = frames[0]
  const linked = setProjectFrameReference(p, subject.id, chosen, undefined, 'last')
  const end = linked.scenes[0]
  assert.equal(missingFrameInput(end, 'last'), '')
  assert.ok(missingFrameInput(end, 'first'))
  assert.equal(end.revision, subject.revision + 1)
  assert.equal(end.keys, subject.keys)
  assert.deepEqual(frameSpec(linked, end, 'first').refs, [])
  const independent = { ...linked, scenes: [end] }
  assert.deepEqual(projectFrameOptions(independent, [job]), [])
  donor.keys.last = { image: '', sketch: '', chosen: false }
  assert.deepEqual(projectFrameOptions(linked, [job]), [])
  assert.deepEqual(frameSpec(independent, end, 'last').refs, [chosen.image])
  assert.throws(() => setProjectFrameReference(independent, end.id, chosen, 'scene', undefined), /изменился/)
  const whole = setProjectFrameReference(independent, end.id, chosen, 'last', 'scene')
  assert.deepEqual(specFor(whole, whole.scenes[0], 'model', 5).refs, [chosen.image])
  assert.equal(setProjectFrameReference(whole, end.id, chosen, 'scene', undefined).scenes[0].frameReferences, undefined)
})

test('An exact reference follows its key through selection, renumbering, promotion and a cut', () => {
  const p = blankProject('Раскадровка', 'create')
  const scene = blankScene('Мастерская', 8)
  const keys = [0, 2, 4, 6, 7].map((at) => ({ id: 'frame-' + at, at, image: '/media/s1-a.webp', sketch: '' }))
  Object.assign(scene, setPickedKeys(keys))
  const image = { image: '/media/s2-b.webp', label: 'Мастера' }
  scene.frameReferences = [{ ...image, target: 'last' }]
  p.scenes = [scene]
  const project = setProjectFrameReference(p, scene.id, image, 'last', 'key:middle:frame-4', scene.revision)
  const edited = project.scenes[0]
  assert.deepEqual(assignedReferences(edited), [{ ...image, target: 'key:middle:frame-4' }])
  assert.deepEqual(timelineKeys(edited).map((k) => frameSpec(project, edited, k.slot).refs), [[], [], [image.image], [], []])
  assert.deepEqual(specFor(project, edited, 'video', 8).refs, [])
  assert.throws(() => setProjectFrameReference(project, scene.id, image, undefined, 'key:first', scene.revision), /изменилась/)
  assert.throws(() => setProjectFrameReference(project, scene.id, image, undefined, 'key:middle:gone'), /удалён/)
  const two = setProjectFrameReference(project, scene.id, image, undefined, 'key:middle:frame-6')
  assert.equal(assignedReferences(two.scenes[0]).length, 2)
  const one = setProjectFrameReference(two, scene.id, image, 'key:middle:frame-6', undefined)
  assert.deepEqual(assignedReferences(one.scenes[0]), assignedReferences(edited))
  const addedEarlier = { ...edited, ...setPickedKeys([...pickedKeys(edited), { ...keys[0], id: 'new', at: 1 }]) }
  assert.equal(timelineKeys(addedEarlier).find((k) => k.key.references?.length).number, 4)
  const right = sliceScene(addedEarlier, 4, 8, true)
  assert.equal(right.keys.first.id, 'frame-4')
  assert.deepEqual(frameSpec(project, right, 'first').refs, [image.image])
  assert.deepEqual(assignedReferences(sliceScene(addedEarlier, 0, 4)), [])
  const removed = { ...edited, ...setPickedKeys(pickedKeys(edited).filter((k) => k.id !== 'frame-4')) }
  assert.deepEqual(assignedReferences(removed), [])
})

function fixture() {
  const p = blankProject('Монтаж', 'adapt')
  const s = blankScene('Платформа', 10)
  s.keys.first.image = '/media/s2-b.webp'
  s.keys.last.image = '/media/s2-b-end.webp'
  s.source = { url: '/media/s2-a.mp4', poster: '/media/s2-a.webp', start: 20, duration: 10 }
  s.frames = [
    { at: 0, image: 'a' },
    { at: 4, image: 'b' },
    { at: 9, image: 'c' },
  ]
  p.scenes = [s]
  const spec = specFor(p, s, 'Аниматик', 4)
  const job = {
    id: 'request',
    projectId: p.id,
    sceneId: s.id,
    name: s.name,
    revision: s.revision,
    spec,
    status: 'running',
    time: 0,
  }
  return {
    s,
    p,
    job,
    w: {
      version: 1,
      projects: [p],
      active: p.id,
      jobs: [job],
      log: [],
      favorites: [],
      prefs: { compact: false, showHints: true, model: 'Аниматик', profile: 'Автор' },
    },
  }
}
test('Switching between durations preserves the local shot and fraction', () => {
  const { s, p } = fixture(),
    intro = blankScene('Начало', 3)
  s.takes = [{ id: 'v', url: 'file', poster: 'image', start: 0, duration: 4, model: 'Демо' }]
  s.takeId = 'v'
  p.scenes.unshift(intro)
  const a = spans(p.scenes, 'source'),
    b = spans(p.scenes, 'result')
  assert.equal(remap(locate(a, 8), b, 8), 5)
  assert.equal(locate(b, 3).scene.id, s.id)
  assert.equal(locate(b, 7).scene.id, s.id)
  assert.equal(timecode(1 / 24), '00:00:00:01')
  assert.equal(timecode(3601), '01:00:01:00')
})
test('Both monitors seek inside the same shot at a cut, including a two-frame shot', () => {
  const cuts = [blankScene('24', 4.25), blankScene('25', 2 / 24)]
  const list = spans(cuts, 'source')
  const cut = list[1].start
  assert.equal(locate(list, cut - 0.000001).scene.id, cuts[0].id)
  assert.equal(locate(list, cut).scene.id, cuts[1].id)
  for (const clip of [{ start: 48 + 22 / 24, duration: 2 / 24 }, { start: 0, duration: 3 }]) {
    const first = clipTime(clip, 0)
    const last = clipTime(clip, 1)
    assert.ok(first > clip.start && first < clip.start + 1 / 24)
    assert.ok(last > clip.start + clip.duration - 1 / 24 && last < clip.start + clip.duration)
  }
})
test('The result ruler follows the accepted video job and preserves source cuts and manual selections', () => {
  const { s, job } = fixture()
  const next = blankScene('Следующий план', 3)
  const scenes = [s, next]
  const jobs = new Map([[s.id, { video: job }]])
  const cut = (basis) => spans(scenes, basis, jobs)[1].start
  s.takes.push({ id: 'earlier', duration: 6 })
  assert.equal(cut('source'), 10)
  for (const status of ['queued', 'running']) {
    job.status = status
    assert.equal(cut('result'), 4)
    assert.equal(spans(scenes, 'result', jobs)[0].pendingVideoId, job.id)
  }
  s.takeId = 'earlier'
  assert.equal(cut('result'), 6)
  s.takeId = ''
  for (const status of ['cancelled', 'error', 'stale']) {
    job.status = status
    assert.equal(cut('result'), 6)
  }
  job.status = 'done'
  s.takes.push({ id: job.id, duration: 4.125 })
  s.takeId = job.id
  assert.equal(cut('result'), 4.125)
})
test('Trim and split preserve source offsets, relative frame times and audio offsets', () => {
  const { s } = fixture()
  s.mix.music = { name: 'music', url: 'asset:music', gain: 0.4, muted: false, offset: 1 }
  const next = sliceScene(s, 4, 10, true)
  assert.notEqual(next.id, s.id)
  assert.equal(next.source.start, 24)
  assert.equal(next.source.duration, 6)
  assert.deepEqual(next.frames, [
    { at: 0, image: 'b' },
    { at: 5, image: 'c' },
  ])
  assert.equal(next.mix.music.offset, 5)
  assert.equal(s.mix.music.offset, 1)
  assert.throws(() => sliceScene(s, 1, 12))
})
test('Trimming a four-second shot by one second keeps its cut and existing media', () => {
  const first = blankScene('First', 4), second = blankScene('Second', 4)
  first.source = { url: '/media/s1-a.mp4', poster: 'poster', start: 0, duration: 4 }
  first.takes = [{ ...first.source, id: 'version-1', version: 1, model: 'fixture' }]
  first.takeId = 'version-1'
  const before = JSON.stringify(first)
  const edited = trimScene(first, 0, 3)
  assert.equal(edited.id, first.id)
  assert.equal(edited.revision, first.revision + 1)
  assert.equal(edited.seconds, 3)
  assert.equal(edited.source.url, first.source.url)
  assert.equal(edited.source.duration, 3)
  assert.equal(edited.takeId, 'version-1')
  assert.deepEqual(edited.takes, [{ ...first.takes[0], duration: 3 }])
  assert.equal(previewTake(edited).id, 'version-1')
  for (const basis of ['source', 'result']) {
    const list = spans([edited, second], basis)
    assert.equal(list[1].start, 3)
    assert.equal(locate(list, 3 - 1 / 24).scene.id, first.id)
    assert.equal(locate(list, 3).scene.id, second.id)
    assert.equal(list[1].start + list[1].length, 7)
  }
  assert.equal(JSON.stringify(first), before)
})

test('Timeline trim maps offset source, selected and preview takes and keeps the edit metadata', () => {
  const { s } = fixture()
  const media = { url: 'asset:raw', poster: 'a', start: 20, duration: 12 }
  s.source = media
  s.takes = [
    { id: 'selected', url: 'asset:one', poster: 'a', start: 2, duration: 8, version: 2 },
    { id: 'preview', url: 'asset:two', poster: 'b', start: 1, duration: 6, version: 4 },
  ]
  s.takeId = 'selected'
  s.previewTakeId = 'preview'
  s.takeLocked = true
  s.lastTakeVersion = 7
  s.transitionIn = { type: 'cut', frames: 12 }
  s.transitionStart = { type: 'fadeblack', frames: 12 }
  s.transitionEnd = { type: 'fadewhite', frames: 24 }
  s.mix.music = { name: 'music', url: 'asset:music', gain: 0.4, muted: false, offset: 1 }
  s.mix.voice = { name: 'voice', url: 'asset:voice', gain: 0.8, muted: false, offset: 0.5 }
  s.voiceover = { target: 'original', track: 'asset:voice', seconds: 12, lines: [
    { start: 0, end: 1, text: 'before' },
    { start: 2, end: 5, text: 'inside-left' },
    { start: 7, end: 11, text: 'inside-right' },
  ] }
  const original = JSON.stringify(s)
  const next = trimScene(s, 2.5, 7.5)
  assert.equal(next.seconds, 5)
  assert.deepEqual([next.source.url, next.source.start, next.source.duration], ['asset:raw', 23, 6])
  assert.deepEqual(next.takes.map((take) => [take.id, take.url, take.start, take.duration]), [
    ['selected', 'asset:one', 4, 4], ['preview', 'asset:two', 2.5, 3],
  ])
  assert.equal(next.takeId, 'selected')
  assert.equal(previewTake(next).id, 'preview')
  assert.equal(next.takeLocked, true)
  assert.equal(next.lastTakeVersion, 7)
  assert.equal(next.revision, s.revision + 1)
  assert.deepEqual(next.transitionIn, s.transitionIn)
  assert.deepEqual(next.transitionStart, s.transitionStart)
  assert.deepEqual(next.transitionEnd, s.transitionEnd)
  assert.equal(next.mix.music.offset, 3)
  assert.equal(next.mix.voice.offset, 3.5)
  assert.equal(next.voiceover.seconds, 6)
  assert.deepEqual(next.voiceover.lines.map((line) => [line.start, line.end, line.text]), [
    [0, 2, 'inside-left'], [4, 6, 'inside-right'],
  ])
  assert.equal(JSON.stringify(s), original)
  assert.equal(sliceScene(s, 2.5, 7.5).takes.length, 0)
  assert.throws(() => trimScene(s, 7, 5))
  const sourceOnly = trimScene({ ...s, takes: [], takeId: '', previewTakeId: undefined, takeLocked: undefined }, 2.5, 7.5)
  assert.equal(sourceOnly.source.start, 23)
  assert.equal(sourceOnly.source.duration, 6)
  assert.deepEqual(sourceOnly.takes, [])
  assert.equal(sourceOnly.takeId, '')
  assert.equal(sourceOnly.mix.music.offset, 3.5)
})

test('A razor cut partitions the source, mounted take, preview take and sound', () => {
  const { s, p } = fixture()
  const entry = { type: 'wipeleft', frames: 8 }
  s.transitionIn = entry
  s.transitionStart = { type: 'fadeblack', frames: 12 }
  s.transitionEnd = { type: 'fadewhite', frames: 24 }
  s.takes = [
    { id: 'mounted', url: 'asset:a', poster: 'a', start: 1, duration: 8, version: 2 },
    { id: 'preview', url: 'asset:b', poster: 'b', start: 0, duration: 6, version: 4 },
  ]
  s.takeId = 'mounted'
  s.previewTakeId = 'preview'
  s.mix.music = { name: 'music', url: 'asset:music', gain: 0.4, muted: false, offset: 1 }
  const neighbor = blankScene('Следующая сцена')
  p.scenes = [s, neighbor]
  const [left, right, next] = splitScene(p, s, 2.5, 'right').scenes
  assert.equal(left.id, s.id)
  assert.equal(right.id, 'right')
  assert.equal(next, neighbor)
  assert.equal(left.transitionIn, entry)
  assert.equal(right.transitionIn.type, 'cut')
  assert.equal(left.transitionStart, s.transitionStart)
  assert.equal(right.transitionStart, undefined)
  assert.equal(left.transitionEnd, undefined)
  assert.equal(right.transitionEnd, s.transitionEnd)
  assert.deepEqual([left.source.start, left.source.duration, right.source.start, right.source.duration], [20, 2.5, 22.5, 7.5])
  assert.deepEqual(left.takes.map((t) => [t.start, t.duration]), [[1, 2], [0, 1.5]])
  assert.deepEqual(right.takes.map((t) => [t.start, t.duration]), [[3, 6], [1.5, 4.5]])
  assert.equal(left.takeId, 'mounted')
  assert.equal(right.takeId, 'mounted')
  assert.equal(previewTake(right).id, 'preview')
  assert.equal(right.mix.music.offset, 3)
  assert.equal(s.mix.music.offset, 1)
  assert.throws(() => splitScene(p, s, 0, 'right'))
  assert.throws(() => splitScene(p, { ...s, revision: s.revision - 1 }, 2.5, 'right'))
})
test('Results commit to the originating project once even when another project is open', () => {
  const { s, p, w } = fixture(),
    other = blankProject('Другой проект', 'create')
  const switched = { ...w, active: other.id, projects: [p, other] }
  const next = completeJob(switched, 'request', 'asset:v', 'img', 4)
  assert.equal(next.active, other.id)
  assert.equal(next.projects[0].scenes[0].takeId, 'request')
  assert.equal(next.projects[1], other)
  assert.equal(next.jobs[0].status, 'done')
  assert.equal(next.log[0].projectId, p.id)
  assert.equal(completeJob(next, 'request', 'asset:again', 'img', 4), next)
  assert.equal(s.takes.length, 0)
})
test('A video completed for previous inputs can be previewed without replacing the cut', () => {
  for (const mutate of [
    (p, s) => updateScene(p, s.id, { script: 'Новые указания' }),
    (p) => ({ ...p, style: 'another' }),
  ]) {
    const { s, p, w } = fixture()
    s.takes = [{ id: 'mounted', duration: 6 }]
    s.takeId = 'mounted'
    w.jobs[0].spec.selection = s.takeId
    w.projects = [mutate(p, s)]
    const next = completeJob(w, 'request', 'asset:v', 'img', 4)
    const result = next.projects[0].scenes[0]
    assert.equal(result.takes.length, 2)
    assert.equal(result.takeId, 'mounted')
    assert.equal(previewTake(result).id, 'request')
    assert.equal(next.jobs[0].status, 'stale')
    assert.equal(next.jobs[0].output, 'asset:v')
  }
})
test('An explicitly selected take survives a background completion', () => {
  const { s, w } = fixture()
  s.takeId = 'manually-chosen'
  const next = completeJob(w, 'request', 'asset:v', 'img', 4)
  assert.equal(next.projects[0].scenes[0].takeId, 'manually-chosen')
  assert.equal(next.projects[0].scenes[0].takes.at(-1).id, 'request')
})
test('Cancelled jobs never replace scene output', () => {
  const { w } = fixture()
  w.jobs[0].status = 'cancelled'
  assert.equal(completeJob(w, 'request', 'asset:v', 'img', 4), w)
})
