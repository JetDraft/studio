import { tr } from '../i18n.ts'
export function VideoAudioOption({ checked, onChange, outputOnly, disabled }: {
  checked: boolean
  onChange: (checked: boolean) => void
  outputOnly?: boolean
  disabled?: boolean
}) {
  return <>
    <label className="checkline">
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      {tr('Сгенерировать звук вместе с видео')}
    </label>
    {checked && <p className="note">{tr('Звук, который создаст видеомодель, попадёт на дорожку «Звук модели».')}</p>}
    {outputOnly && !checked && <p className="note">{tr('Если провайдер вернёт звук, JetDraft уберёт его из готового дубля.')}</p>}
  </>
}
