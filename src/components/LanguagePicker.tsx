import { Languages } from 'lucide-react'
import { useState } from 'react'
import { detectedLanguage, languageChoice, languages, setLanguage, tr, type LanguageChoice } from '../i18n'
import { Glyph } from './UI'

export function LanguagePicker() {
  const [error, setError] = useState(false)
  const [pending, setPending] = useState<LanguageChoice>()
  async function change(next: LanguageChoice) {
    setPending(next)
    setError(false)
    try {
      await setLanguage(next)
    } catch {
      setError(true)
    } finally {
      setPending(undefined)
    }
  }
  return (
    <div className="language-picker">
      <label>
        <Glyph icon={Languages} />
        {tr('Язык интерфейса')}
        <select value={pending ?? languageChoice()} onChange={(e) => void change(e.target.value as LanguageChoice)}>
          <option value="auto">{tr('Автоматически по браузеру')} · {languages[detectedLanguage()]}</option>
          {Object.entries(languages).map(([code, name]) =>
            <option key={code} lang={code} value={code}>{name}</option>)}
        </select>
      </label>
      {error && <span className="error" role="alert">{tr('Не удалось загрузить язык. Попробуйте ещё раз.')}</span>}
    </div>
  )
}
