import { byLocale, locale, localized, tr } from './i18n.ts'
export type DialogueWord = { start: number; end: number; text: string }
export type DialogueCue = DialogueWord & {
  character?: string
  voiceGender?: 'female' | 'male'
  kind: 'speech' | 'vocal' | 'uncertain'
  speaker: 'on' | 'off' | 'unknown'
  words?: DialogueWord[]
  language?: string
  alternative?: string
}
export type SceneDialogue = {
  status: 'ready' | 'no_speech' | 'no_audio' | 'unavailable' | 'error'
  language: string
  cues: DialogueCue[]
  edited?: boolean
  languageMode?: string
  engine?: string
}
const names = byLocale(() => new Intl.DisplayNames([locale], { type: 'language' }))
export function languageName(code: string) {
  if (code === 'und') return tr('Язык не определён')
  if (code === 'mul') return tr('Несколько языков')
  try {
    return names().of(code) || code
  } catch {
    return code
  }
}
export const speechStatus = localized({
  ready: 'Распознавание завершено.',
  no_speech: 'В этом отрезке модель не обнаружила речь.',
  no_audio: 'В исходнике нет звуковой дорожки.',
  unavailable: 'Локальная модель речи не подключена.',
  error: 'Не удалось распознать речь. Можно повторить анализ.',
})
export const cueKinds = localized({
  speech: 'Реплика',
  uncertain: 'Проверить на слух',
  vocal: 'Возглас без слов',
})
export const speakerLabels = localized({ unknown: 'Говорящий не определён', on: 'В кадре', off: 'За кадром' })

export function sliceDialogue(dialogue: SceneDialogue, start: number, end: number): SceneDialogue {
  const relative = (t: number) => Math.max(0, Math.min(end - start, t - start))
  const cues = dialogue.cues.flatMap((cue): DialogueCue[] => {
    if (cue.end <= start || cue.start >= end) return []
    if (cue.words?.length) {
      const words = cue.words
        .filter((word) => start <= (word.start + word.end) / 2 && (word.start + word.end) / 2 < end)
        .map((word) => ({ ...word, start: relative(word.start), end: relative(word.end) }))
      if (!words.length) return []
      return [
        {
          ...cue,
          start: words[0].start,
          end: words[words.length - 1].end,
          text: words
            .map((w) => w.text)
            .join('')
            .trim(),
          words,
        },
      ]
    }
    // A manually entered line has no word alignment. A cut through it needs an editorial check.
    const partial = cue.start < start || cue.end > end
    return [
      {
        ...cue,
        start: relative(cue.start),
        end: relative(cue.end),
        kind: partial && cue.kind === 'speech' ? 'uncertain' : cue.kind,
      },
    ]
  })
  return {
    ...dialogue,
    cues,
    status: dialogue.status === 'ready' && !cues.length ? 'no_speech' : dialogue.status,
  }
}
