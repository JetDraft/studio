import { tr } from '../i18n.ts'
import { workModeLabels, type WorkMode } from '../model'

export function WorkModeSelect({
  value,
  onChange,
  disabled,
  className,
  reshoot,
  onReshoot,
}: {
  value: WorkMode | undefined
  onChange: (value: WorkMode) => void
  disabled?: boolean
  className?: string
  reshoot?: boolean
  onReshoot?: () => void
}) {
  return <select className={className} aria-label={tr('Режим работы')} title={tr('Режим работы')} value={reshoot ? 'reshoot' : value ?? ''}
    disabled={disabled} onChange={(event) => {
      if (event.target.value === 'reshoot') onReshoot?.()
      else onChange(event.target.value as WorkMode)
    }}>
    {value === undefined && <option value="" disabled>{tr('Выбрать режим работы')}</option>}
    {Object.entries(workModeLabels).map(([mode, label]) => <option key={mode} value={mode}>{label}</option>)}
    {onReshoot && <option value="reshoot">{tr('Пересъёмка по кадрам')}</option>}
  </select>
}
