import assert from 'node:assert/strict'
import test from 'node:test'
import { blankProject, blankScene } from '../src/model.ts'
import { bindVisual, editVisual, languageEdition, removeLook, removeSharedVisual, removeVisual } from '../src/visualReferences.ts'
import { setProjectFrameReference } from '../src/projectFrames.ts'
import { groupProjects } from '../src/projectFolders.ts'
import { isProject, mapProjectMedia, portableProject } from '../src/package.ts'

test('A language edition keeps the mounted video and linked cast while its speech can change independently', () => {
  const source = blankProject('Серия', 'create')
  const shot = blankScene('Пустой бокал', 3)
  shot.takes = [{ id: 'first', url: '/media/test.mp4', poster: '', start: 0, duration: 3, model: 'avatar' }]
  shot.takeId = 'first'
  shot.mix.voice.url = '/media/ru.wav'
  source.scenes = [shot]
  source.visuals = [{ id: 'actor', kind: 'Персонаж', name: 'Милана', looks: [], voice: { language: 'ru', preset: 'Russian_BrightHeroine' } }]
  const edition = languageEdition(source, 'english', 'en', 'английский')
  assert.equal(edition.voiceLanguage, 'en')
  assert.equal(edition.dubOf, source.id)
  assert.deepEqual(edition.visuals[0].sharedFrom, { projectId: source.id, visualId: 'actor' })
  assert.deepEqual(edition.scenes[0].takes, shot.takes)
  assert.equal(edition.scenes[0].takeId, 'first')
  assert.notEqual(edition.scenes[0].id, shot.id)
  edition.scenes[0].mix.voice.url = '/media/en.wav'
  assert.equal(shot.mix.voice.url, '/media/ru.wav')
})

test('Editing a legacy look keeps its ID and deleting its object preserves same-name siblings and shared images', () => {
  const p = blankProject('Фильм', 'create')
  const look = { id: 'selected', name: 'Дневной', image: '/media/shared.webp' }
  const alternate = { ...look, id: 'other', name: 'Ночной' }
  const visual = { id: 'one', name: 'Гараж', kind: 'Фон', looks: [look, alternate] }
  const twin = { ...visual, id: 'two' }
  p.visuals = [visual, twin]
  p.scenes = [blankScene('А'), blankScene('Б')]
  p.scenes[0].bindings = { one: look.id, two: alternate.id }
  p.scenes[1].bindings = { one: alternate.id }
  const expected = { name: visual.name, kind: visual.kind, look }
  const updated = editVisual(p, 'one', expected, {
    ...expected,
    look: { ...look, image: '/media/new.webp' },
  })
  assert.deepEqual(updated.scenes[0].bindings, p.scenes[0].bindings)
  assert.equal(updated.scenes[0].revision, p.scenes[0].revision + 1)
  assert.equal(updated.scenes[1], p.scenes[1])
  assert.equal(updated.visuals[0].looks[1], alternate)
  assert.equal(updated.visuals[1], twin)
  assert.throws(() => editVisual(updated, 'one', expected, expected), /изменился/)
  const removed = removeVisual(updated, 'one')
  assert.deepEqual(
    removed.scenes.map((s) => s.bindings),
    [{ two: alternate.id }, {}],
  )
  assert.deepEqual(removed.visuals, [twin])
})

test('An assigned reference can be renamed, replaced and removed independently for each target', () => {
  const p = blankProject('Фильм', 'create')
  const scene = blankScene('План')
  const first = { image: '/media/1.webp', label: 'Гараж' }
  const second = { image: '/media/2.webp', label: 'Улица' }
  scene.frameReferences = [{ ...first, target: 'scene' }]
  scene.keys.last.references = [first, second]
  p.scenes = [scene]
  const renamed = { image: '/media/3.webp', label: 'Дверь' }
  assert.throws(
    () =>
      setProjectFrameReference(p, scene.id, second, 'key:last', 'key:last', scene.revision, first),
    /уже назначено/,
  )
  const next = setProjectFrameReference(
    p,
    scene.id,
    renamed,
    'key:last',
    'key:last',
    scene.revision,
    first,
  )
  assert.deepEqual(next.scenes[0].keys.last.references, [renamed, second])
  assert.deepEqual(next.scenes[0].frameReferences, scene.frameReferences)
  assert.equal(next.scenes[0].revision, scene.revision + 1)
  const removed = setProjectFrameReference(next, scene.id, renamed, 'key:last', undefined)
  assert.deepEqual(removed.scenes[0].keys.last.references, [second])
  assert.deepEqual(removed.scenes[0].frameReferences, scene.frameReferences)
})

test('Removing the last wizard look clears its scene and draft links and keeps the character and voice', () => {
  const p = blankProject('Серия', 'create')
  const look = { id: 'young', name: 'Молодая', image: '/media/actor.webp' }
  const voice = { language: 'ru', preset: 'Russian_BrightHeroine' }
  const plan = { language: 'ru', text: 'Привет', description: 'Женский голос' }
  const actor = { id: 'actor', name: 'Милана', kind: 'Персонаж', looks: [look], voice }
  const scene = { ...blankScene('Начало'), bindings: { [actor.id]: look.id } }
  p.visuals = [actor]
  p.scenes = [scene, blankScene('Конец')]
  p.wizard = { script: '', attachments: [], notes: [], guides: { [look.id]: { url: look.image } },
    voices: { [look.id]: plan, [actor.id]: plan }, plannedLooks: [look.id] }
  const workspace = { projects: [p] }
  const source = { projectId: p.id, visualId: actor.id }
  const expected = { ...actor, look }
  const removed = removeLook(workspace, source, expected).projects[0]
  assert.deepEqual(removed.visuals, [{ ...actor, looks: [] }])
  assert.deepEqual(removed.scenes[0].bindings, {})
  assert.equal(removed.scenes[0].revision, scene.revision + 1)
  assert.equal(removed.scenes[1], p.scenes[1])
  assert.deepEqual(removed.wizard.guides, {})
  assert.deepEqual(removed.wizard.voices, { [actor.id]: plan })
  assert.deepEqual(removed.wizard.plannedLooks, [])
  assert.equal(isProject(portableProject(removed)), true)
  assert.throws(() => removeLook(workspace, source, { ...expected, look: { ...look, name: 'Новый образ' } }), /изменился/)
})

test('A shared reference keeps its origin and can be bound to multiple scenes without appearing twice', () => {
  const origin = blankProject('Эпизод 01', 'create')
  const destination = blankProject('Эпизод 02', 'create')
  const unfiled = blankProject('Короткометражка', 'create')
  const folder = { id: 'series', name: 'Сериал 1' }
  origin.folderId = destination.folderId = folder.id
  origin.created = 2
  destination.created = 1
  destination.updatedAt = 3
  const look = { id: 'look', name: 'Пальто', image: '/media/actor.webp' }
  const voice = { language: 'ru', sample: { url: '/media/voice.wav', name: 'Образец' } }
  const actor = { id: 'actor', name: 'Граф', kind: 'Персонаж', looks: [look], voice }
  const local = { ...actor, name: 'Другой персонаж' }
  origin.visuals = [actor]
  destination.visuals = [local]
  destination.scenes = [blankScene('Начало'), blankScene('Конец')]
  const [first, last] = destination.scenes
  const source = { projectId: origin.id, visualId: actor.id }
  const workspace = { projectFolders: [folder], projects: [origin, destination, unfiled] }
  const grouped = groupProjects(workspace.projectFolders, workspace.projects)
  assert.deepEqual(grouped.folders[0].projects, [origin, destination])
  assert.deepEqual(grouped.unfiled, [unfiled])

  const once = bindVisual(workspace, destination.id, first.id, source, look.id)
  const twice = bindVisual(once, destination.id, last.id, source, look.id)
  const linkedProject = twice.projects[1]
  const [untouched, linked] = linkedProject.visuals
  assert.equal(untouched, local)
  assert.notEqual(linked.id, actor.id)
  assert.deepEqual(linked.sharedFrom, source)
  assert.deepEqual(linked.voice, voice)
  assert.deepEqual(linkedProject.scenes.map((scene) => scene.bindings), [{ [linked.id]: look.id }, { [linked.id]: look.id }])

  const packed = portableProject(linkedProject)
  assert.equal(packed.folderId, undefined)
  assert.equal(packed.visuals[1].sharedFrom, undefined)
  assert.equal(packed.visuals[1].looks[0].image, look.image)
  assert.equal(mapProjectMedia(packed, (url) => url.replace('/media/', '/import/')).visuals[1].voice.sample.url,
    '/import/voice.wav')
  assert.deepEqual(packed.scenes, linkedProject.scenes)
  const unbound = bindVisual(twice, destination.id, first.id, source)
  assert.deepEqual(unbound.projects[1].scenes.map((scene) => scene.bindings), [{}, { [linked.id]: look.id }])
  const removed = removeSharedVisual(unbound, source)
  assert.deepEqual(removed.projects[0].visuals, [])
  assert.deepEqual(removed.projects[1].visuals, [local])
  assert.deepEqual(removed.projects[1].scenes.map((scene) => scene.bindings), [{}, {}])
})
