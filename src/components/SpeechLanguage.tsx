import { locale, tr } from '../i18n.ts'
import { useMemo } from 'react'
import { languageName } from '../dialogue'
import { useStudio } from '../session'
import { Field } from './UI'

const common = ['ru', 'en', 'ja']
export function SpeechLanguage({
  value,
  onChange,
  cue = false,
}: {
  value: string
  onChange: (value: string) => void
  cue?: boolean
}) {
  const languages = useStudio().catalog.value?.analysis.languages
  const options = useMemo(
    () =>
      (languages || [])
        .filter((c) => !common.includes(c))
        .sort((a, b) => languageName(a).localeCompare(languageName(b), locale)),
    [languages, locale],
  )
  return (
    <Field label={cue ? tr('Язык реплики') : tr('Язык исходной речи')}>
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        {cue ? (
          <option value="">{tr('Как в сцене')}</option>
        ) : (
          <>
            <option value="auto">{tr('Определить автоматически')}</option>
            <option value="mixed">{tr('Несколько языков · определять по репликам')}</option>
          </>
        )}
        {cue && value === 'und' && <option value="und">{tr('Язык не определён')}</option>}
        {common.map((c) => (
          <option key={c} value={c}>
            {languageName(c)}
          </option>
        ))}
        <optgroup label={tr('Другие языки')}>
          {options.map((c) => (
            <option key={c} value={c}>
              {languageName(c)}
            </option>
          ))}
        </optgroup>
      </select>
    </Field>
  )
}
