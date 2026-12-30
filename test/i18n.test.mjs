import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import test from 'node:test'
import ts from 'typescript'
import {
  browserLanguage, language, languageChoice, languages, locale, localized, modelLabel,
  preferenceKey, setLanguage, subscribeLanguage, systemMessage, tr,
} from '../src/i18n.ts'
import { timelineAudioMuteLabel } from '../src/audioMuteLabel.ts'
import { productionContext } from '../src/assistantContext.ts'
import { reviewPrompt } from '../src/director.ts'
import { jobTitle } from '../src/generationActivity.ts'
import { styleName } from '../src/visualStyles.ts'

const src = fileURLToPath(new URL('../src/', import.meta.url))
const json = (file) => JSON.parse(readFileSync(join(src, file), 'utf8'))
const english = json('locales/en.json')
const slots = (text) => (text.match(/\{\d+\}/g) ?? []).sort()

test('all language packs have the same messages and keep the argument slots', () => {
  for (const code of Object.keys(languages).filter((code) => code !== 'ru')) {
    const pack = json('locales/' + code + '.json')
    assert.deepEqual(Object.keys(pack).sort(), Object.keys(english).sort(), code)
    for (const [key, value] of Object.entries(pack)) {
      const label = code + ' · ' + key
      assert.ok(value.trim(), label)
      assert.deepEqual(slots(value), slots(key), label)
    }
  }
})

test('all literal UI translations, label maps and built-in style labels exist in the catalogs', () => {
  const missing = new Set()
  function check(text) {
    const key = text?.trim()
    if (key && /[а-яё]/i.test(key) && !Object.hasOwn(english, key)) missing.add(key)
  }
  function visit(node) {
    if (ts.isCallExpression(node) && ts.isIdentifier(node.expression)) {
      const arg = node.arguments[0]
      if (arg && node.expression.text === 'tr' && ts.isStringLiteralLike(arg)) check(arg.text)
      if (arg && node.expression.text === 'localized' && ts.isObjectLiteralExpression(arg)) {
        for (const item of arg.properties) {
          if (ts.isPropertyAssignment(item) && ts.isStringLiteralLike(item.initializer)) check(item.initializer.text)
        }
      }
    }
    ts.forEachChild(node, visit)
  }
  for (const file of readdirSync(src, { recursive: true })) {
    if (!/\.tsx?$/.test(file)) continue
    visit(ts.createSourceFile(file, readFileSync(join(src, file), 'utf8'), ts.ScriptTarget.Latest))
  }
  for (const style of json('styles.json')) {
    check(style.name)
    check(style.subtitle)
  }
  assert.deepEqual([...missing], [])
})

test('automatic detection follows the first supported browser preference and handles regional variants', () => {
  for (const [tag, expected] of Object.entries({
    'en-GB': 'en', 'ru-RU': 'ru', 'zh-Hant-TW': 'zh', 'de-AT': 'de',
    'fr-CA': 'fr', 'ES_mx': 'es', 'pt-PT': 'pt', 'el-GR': 'el',
  })) assert.equal(browserLanguage(['ja', tag, 'ru']), expected)
  assert.equal(browserLanguage(['ja-JP', 'it-IT']), 'en')
  assert.equal(browserLanguage([]), 'en')
})

test('language changes are live, persisted only for explicit selections and last request wins', async (t) => {
  const values = new Map()
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
  const changes = []
  const stop = subscribeLanguage(() => changes.push(language))
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
    setItem: (key, val) => values.set(key, val), removeItem: (key) => values.delete(key),
  } })
  t.after(() => {
    stop()
    if (previous) Object.defineProperty(globalThis, 'localStorage', previous)
    else delete globalThis.localStorage
  })
  const labels = localized({ ready: 'Готово' })
  await Promise.all([setLanguage('zh'), setLanguage('pt')])
  assert.equal(locale, 'pt-BR')
  assert.equal(values.get(preferenceKey), 'pt')
  assert.deepEqual(changes, ['pt'])
  await setLanguage('en')
  assert.equal(labels.ready, 'Done')
  assert.equal(tr(' Видео '), ' Video ')
  assert.equal(tr('В очереди {0}', '$& {1}'), 'Queued $& {1}')
  assert.equal(systemMessage('В очереди 12'), 'Queued 12')
  assert.equal(systemMessage('Уникальная ошибка провайдера'), 'Уникальная ошибка провайдера')
  assert.equal(modelLabel('X · по аудио'), 'X · from audio')
  assert.equal(modelLabel('Локальное распознавание речи'), 'Local speech recognition')
  assert.equal(modelLabel('Видео'), 'Видео')
  assert.equal(jobTitle({ name: 'Видео · Быстрый фильм', kind: 'export', spec: {} }), 'Видео · Quick film')
  assert.equal(styleName({ id: 'custom', name: 'Видео' }), 'Видео')
  await setLanguage('auto')
  assert.equal(languageChoice(), 'auto')
  assert.equal(values.has(preferenceKey), false)
  Object.defineProperty(globalThis, 'localStorage', { get() { throw Error('blocked') } })
  await setLanguage('ru')
  assert.equal(labels.ready, 'Готово')
})

test('provider activation and timeline audio muting keep distinct localized actions', async (t) => {
  t.after(() => setLanguage('ru', false))
  await setLanguage('en', false)

  // Registry power controls translate these tokens with trailing whitespace.
  // tr() trims keys for lookup but preserves the spacing around a translation.
  assert.equal(tr('Включить ') + 'Provider', 'Enable Provider')
  assert.equal(tr('Отключить ') + 'Provider', 'Disable Provider')
  assert.equal(tr('Выключить'), 'Disable')

  assert.equal(timelineAudioMuteLabel(false, 'Speech'), 'Mute track “Speech” throughout the film')
  assert.equal(timelineAudioMuteLabel(true, 'Speech'), 'Unmute track “Speech” throughout the film')
  assert.equal(timelineAudioMuteLabel(false, 'Speech', 'At the edge'), 'Mute track “Speech” in scene “At the edge”')
  assert.equal(timelineAudioMuteLabel(true, 'Speech', 'At the edge'), 'Unmute track “Speech” in scene “At the edge”')

  for (const code of Object.keys(languages)) {
    await setLanguage(code, false)
    for (const muted of [false, true]) {
      const whole = timelineAudioMuteLabel(muted, 'TRACK')
      assert.ok(whole.includes('TRACK'), code)
      assert.ok(!whole.includes('{0}'), code)
      const scene = timelineAudioMuteLabel(muted, 'TRACK', 'SCENE')
      assert.ok(scene.includes('TRACK'), code)
      assert.ok(scene.includes('SCENE'), code)
      assert.ok(!/\{[01]\}/.test(scene), code)
    }
  }
  await setLanguage('zh', false)
  assert.equal(timelineAudioMuteLabel(false, 'TRACK', 'SCENE'), '将场景“SCENE”中的轨道“TRACK”静音')
})

test('UI localization never changes assistant instructions or author text', async () => {
  const project = { id: 'p', name: 'Мой фильм' }
  const scene = { id: 's', name: 'Видео' }
  const prompt = reviewPrompt(project, scene, { id: 't' }, 2.4)
  assert.match(prompt, /^Review the edit of the film «Мой фильм»/)
  assert.match(prompt, /shot «Видео»/)
  for (const code of Object.keys(languages)) {
    await setLanguage(code, false)
    assert.equal(reviewPrompt(project, scene, { id: 't' }, 2.4), prompt)
    const context = productionContext({
      page: { kind: 'editor', title: tr('Монтаж') },
      card: { kind: 'scene', id: scene.id, title: scene.name },
    })
    assert.equal(context.page.title, 'editor')
    assert.equal(context.card.title, 'Видео')
  }
  await setLanguage('ru', false)
})
