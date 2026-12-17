import assert from 'node:assert/strict'
import test from 'node:test'
import { blankProject, blankScene, frameSpec, missingFrameInput } from '../src/model.ts'
import { mapProjectMedia } from '../src/package.ts'
import { videoSetup } from '../src/videoGeneration.ts'
import { allStyles, visualStyle } from '../src/visualStyles.ts'

test('The montage displays the frame generator’s default, project style and scene override', () => {
  const project = blankProject('Фильм', 'adapt')
  const scene = blankScene('План 23', 3)
  function check(name) {
    const style = visualStyle(project, scene)
    assert.equal(style.name, name)
    assert.equal(style.id, frameSpec(project, scene, 'first').style)
    return style
  }
  check('Стиль модели')
  project.style = ''
  check('Фотореализм')
  project.style = 'cinematic-drama'
  check('Кинодрама')
  scene.style = 'model-default'
  check('Стиль модели')
  scene.style = 'film-strip'
  assert.equal(check('Кинокадры на плёнке').image, '')
  project.customStyles.push({ id: 'gold', name: 'Золотой час', image: '/media/still.webp' })
  project.style = 'gold'
  assert.equal(visualStyle(project).name, 'Золотой час')
  check('Кинокадры на плёнке')
  scene.style = ''
  check('Золотой час')
  project.style = 'Сохранённый стиль'
  check('Сохранённый стиль')
})

test('All ranked JetDraft presets, photorealism and the empty style are available', () => {
  const styles = allStyles([])
  assert.equal(styles[0].id, 'model-default')
  const ranked = styles.filter((v) => v.rank !== undefined).sort((a, b) => a.rank - b.rank)
  assert.equal(ranked.length, 118)
  assert.deepEqual(
    ranked.slice(1, 5).map((s) => s.id),
    ['photorealism', '80s-flashback', 'candid-ugc', 'cinematic-drama'],
  )
  assert.deepEqual(
    styles.slice(2, 6).map((style) => [style.name, style.image]),
    [
      ['Короткий комикс', ''],
      ['Комикс в стиле манги', ''],
      ['Газета', ''],
      ['Обои с природой', ''],
    ],
  )
  assert.deepEqual(
    styles.slice(6, 22).map((style) => style.name),
    [
      'Схема в разрезе', 'Ночная вспышка', 'Чертежи', 'Цветовой анализ',
      'Пиксель-арт', 'Гид по макияжу', 'Каракули', 'Фигурка-болванчик',
      'Улучшение фото', 'Царский портрет', 'Пластилиновый мир', 'Сборная модель',
      'Мультяшная семья', 'Семья 70-х', 'Семья из 80-х', 'Семейные костюмы',
    ],
  )
  assert.deepEqual(styles.find((style) => style.id === 'pixel').aliases, ['Пиксельная история'])
  const custom = {
    id: 'blue',
    name: 'Синий',
    subtitle: 'Синева',
    category: 'custom',
    image: '/media/s1-a.webp',
  }
  const project = blankProject('Фильм', 'create', custom)
  assert.deepEqual(project.customStyles, [custom])
  assert.equal(visualStyle(project).id, custom.id)
})

test('Photo-prompt carries the assigned look and custom style without enabling the recorded voice', () => {
  const project = blankProject('Вход', 'create')
  const scene = blankScene('Комната', 12)
  project.scenes = [scene]
  project.workMode = 'photo-prompt'
  project.style = 'ink'
  project.customStyles = [{ id: 'ink', name: 'Тушь', image: 'srv:style' }]
  project.visuals = [{ id: 'creature', kind: 'Персонаж', name: 'Существо', looks: [{ id: 'main', image: 'srv:look' }] }]
  scene.bindings.creature = 'main'
  scene.mix.voice.url = 'srv:voice'
  assert.equal(missingFrameInput(scene, 'first', project), '')
  scene.script = 'Существо вбегает, люди разбегаются.'
  const profile = { id: 'runpod/minimax-h3/references', provider: 'runpod', configured: true, modes: ['reference-to-video'],
    referenceFields: ['ref_images', null, 'ref_audios'], workModes: ['photo-prompt','photo-audio-prompt'],
    resolutions: ['480p'], maxImages: 9, visualRefs: 9, combinedImageLimit: 9 }
  const setup = () => videoSetup(project, scene, [profile], profile.id, {})
  const photo = setup()
  assert.equal(photo.mode, 'reference')
  assert.equal(photo.problem, '')
  assert.equal(photo.showsAudioReference, false)
  assert.equal(photo.spec.useAudioReference, false)
  assert.deepEqual(photo.spec.refs, ['srv:look', 'srv:style'])
  project.workMode = 'photo-audio-prompt'
  assert.equal(setup().spec.useAudioReference, true)
  scene.style = 'model-default'
  assert.deepEqual(frameSpec(project, scene, 'first').refs, ['srv:look'])
  scene.keys.first = { image: 'srv:prepared', sketch: '', chosen: true,
    appearance: { image: 'srv:prepared', refs: ['srv:look'], style: 'model-default' } }
  const mapped = mapProjectMedia(project, (v) => v.replace('srv:', 'asset:'))
  assert.deepEqual(mapped.scenes[0].keys.first.appearance, {
    image: 'asset:prepared', refs: ['asset:look'], style: 'model-default',
  })
})
