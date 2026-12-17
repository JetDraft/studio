// The Russian source message is the lookup key. Keep IDs, authored text and prompts out of tr().
export const languages = {
  en: 'English', zh: '简体中文', de: 'Deutsch', fr: 'Français',
  es: 'Español', ru: 'Русский', pt: 'Português', el: 'Ελληνικά',
} as const
export type Language = keyof typeof languages
export type LanguageChoice = Language | 'auto'
export const preferenceKey = 'kontrplan.ui.language'
const formats = {
  ru: 'ru-RU', en: 'en-US', zh: 'zh-CN', de: 'de-DE',
  fr: 'fr-FR', es: 'es-ES', pt: 'pt-BR', el: 'el-GR',
}
function supported(value: string): value is Language {
  return Object.hasOwn(languages, value)
}
export function browserLanguage(preferences: readonly string[]): Language {
  for (const tag of preferences) {
    const code = tag.toLowerCase().split(/[-_]/)[0]
    if (supported(code)) return code
  }
  return 'en'
}
function preference(): LanguageChoice {
  try {
    const value = localStorage.getItem(preferenceKey)
    if (value && supported(value)) return value
  } catch { /* Storage can be disabled. */ }
  return 'auto'
}
export function detectedLanguage() {
  return browserLanguage(navigator.languages?.length ? navigator.languages : [navigator.language])
}

type Dictionary = Record<string, string>
const catalogs = {
  en: () => import('./locales/en.json', { with: { type: 'json' } }),
  zh: () => import('./locales/zh.json', { with: { type: 'json' } }),
  de: () => import('./locales/de.json', { with: { type: 'json' } }),
  fr: () => import('./locales/fr.json', { with: { type: 'json' } }),
  es: () => import('./locales/es.json', { with: { type: 'json' } }),
  pt: () => import('./locales/pt.json', { with: { type: 'json' } }),
  el: () => import('./locales/el.json', { with: { type: 'json' } }),
} satisfies Record<Exclude<Language, 'ru'>, () => Promise<{ default: Dictionary }>>
let dictionary: Dictionary = {}
let choice: LanguageChoice = 'auto'
export let language: Language = 'ru'
export let locale = formats.ru
export const languageChoice = () => choice
export const languageSnapshot = () => choice + '/' + language
export function byLocale<T>(build: () => T) {
  const cache = new Map<Language, T>()
  return () => {
    if (!cache.has(language)) cache.set(language, build())
    return cache.get(language)!
  }
}
const listeners = new Set<() => void>()
export function subscribeLanguage(listener: () => void) {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

export function tr(source: string, ...args: (string | number)[]): string {
  if (!args.length && language === 'ru') return source
  const key = source.trim()
  const pattern = Object.hasOwn(dictionary, key) ? source.replace(key, () => dictionary[key]) : source
  return args.length ? pattern.replace(/\{(\d+)\}/g, (token, n) => String(args[Number(n)] ?? token)) : pattern
}

// These names are supplied by the studio. Custom model and provider names stay intact.
const builtInNames = new Set([
  'Локальная обработка', 'Локальная модель', 'Локальный runtime', 'Локальный аниматик',
  'Локальное распознавание речи', 'Локальная проверка артикуляции', 'Поиск склеек', 'Описание планов',
  'Распознавание речи', 'Исходная запись', 'JetDraft', 'Схема движения', 'Звук по сценарию',
])
export function modelLabel(name: string) {
  if (language === 'ru' || !/[А-Яа-яЁё]/.test(name)) return name
  const labels = name.split(' · ')
  return labels.map((part, index) => index || builtInNames.has(part) ? tr(part) : part).join(' · ')
}

// Module-level label maps must also follow a language switch without remounting the editor.
export function localized<T extends Record<string, string>>(source: T): Record<keyof T, string> {
  const result = {} as Record<keyof T, string>
  for (const key in source) {
    Object.defineProperty(result, key, { enumerable: true, get: () => tr(source[key]) })
  }
  return result
}

// Server errors and progress strings already contain values. Match only complete known messages.
let patterns: { parts: string[]; key: string }[] = []
export function systemMessage(source: string | null | undefined = ''): string {
  if (!source) return ''
  if (language === 'ru' || !/[А-Яа-яЁё]/.test(source)) return source
  const text = source.trim()
  if (Object.hasOwn(dictionary, text)) return tr(source)
  for (const { parts, key } of patterns) {
    if (!text.startsWith(parts[0]) || !text.endsWith(parts[parts.length - 1])) continue
    let offset = parts[0].length
    const args: string[] = []
    for (let i = 1; i < parts.length; i++) {
      const end = i === parts.length - 1 ? text.length - parts[i].length : text.indexOf(parts[i], offset)
      if (end < offset) break
      args.push(text.slice(offset, end))
      offset = end + parts[i].length
    }
    if (args.length === parts.length - 1) return tr(key, ...args)
  }
  return source
}

let pending = 0
export async function setLanguage(next: LanguageChoice, persist = true) {
  const current = ++pending
  const code = next === 'auto' ? detectedLanguage() : next
  const messages: Dictionary = code === language ? dictionary : code === 'ru' ? {} :
    (await catalogs[code]()).default
  if (current !== pending) return
  dictionary = messages
  patterns = Object.keys(messages).filter((key) => key.includes('{0}') && !key.startsWith('{'))
    .map((key) => ({ key, parts: key.split(/\{\d+\}/) }))
    .sort((a, b) => b.parts[0].length - a.parts[0].length)
  language = code
  locale = formats[code]
  choice = next
  if (persist) {
    try {
      if (next === 'auto') localStorage.removeItem(preferenceKey)
      else localStorage.setItem(preferenceKey, next)
    } catch { /* Keep the selection in memory for this session. */ }
  }
  if (typeof document !== 'undefined') {
    document.documentElement.lang = code === 'zh' ? 'zh-Hans' : code
    document.title = tr('JetDraft — монтажная область')
  }
  for (const listener of listeners) listener()
}

export async function startLanguage() {
  const restore = () => setLanguage(preference(), false).catch(() => setLanguage('ru', false))
  window.addEventListener('languagechange', () => {
    if (choice === 'auto') void restore()
  })
  window.addEventListener('storage', (e) => {
    if (e.key === preferenceKey || e.key === null) void restore()
  })
  await restore()
}
