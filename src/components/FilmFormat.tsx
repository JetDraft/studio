import { tr } from '../i18n.ts'
import { useState } from 'react'
import { Button, Dialog, Field } from './UI'
import { useStudio } from '../session'

export type FilmRatio = '16:9' | '9:16'

export function FilmFormat({ value, onChange }: { value?: FilmRatio; onChange: (value: FilmRatio) => void }) {
  return (
    <Field label={tr('Формат видео')}>
      <select value={value ?? '16:9'} onChange={(e) => onChange(e.target.value as FilmRatio)}>
        <option value="16:9">{tr('Горизонтальное · 16:9')}</option>
        <option value="9:16">{tr('Вертикальное · 9:16')}</option>
      </select>
    </Field>
  )
}

export function FilmSettings({ close }: { close: () => void }) {
  const { p, changeProject } = useStudio()
  const [ratio, setRatio] = useState<FilmRatio>(p.aspectRatio || '16:9')
  const [fade, setFade] = useState(!!p.fadeCuts)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  async function save() {
    if (saving) return
    setSaving(true)
    try {
      if (ratio !== (p.aspectRatio || '16:9') || fade !== !!p.fadeCuts)
        await changeProject((pr) => ({ ...pr, aspectRatio: ratio, fadeCuts: fade }), 'Изменены формат и переходы фильма')
      close()
    } catch (e) {
      setError((e as Error).message)
      setSaving(false)
    }
  }
  return <Dialog title={tr('Формат фильма')} close={close}>
    <FilmFormat value={ratio} onChange={setRatio} />
    <label className="checkline"><input type="checkbox" checked={fade} onChange={(e) => setFade(e.target.checked)} />
      {tr('Короткое затемнение на стыках без выбранного перехода')}
    </label>
    {error && <p role="alert" className="error">{error}</p>}
    <div className="actions"><Button primary disabled={saving} onClick={() => void save()}>{tr('Готово')}</Button></div>
  </Dialog>
}
