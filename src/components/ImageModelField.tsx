import { modelLabel, tr } from '../i18n.ts'
import { useStudio } from '../session'
import { Field } from './UI'

export function ImageModelField() {
  const { catalog, w, rememberModel } = useStudio()
  const models = (catalog.value?.catalog.image || []).filter((m) => m.configured)
  const model = models.find((m) => m.id === w.prefs.imageModel) || models[0]
  return (
    <Field label={tr('Модель изображений')}>
      <select
        value={model?.id || ''}
        disabled={!models.length}
        onChange={(e) => rememberModel({ imageModel: e.target.value })}
      >
        {!models.length && <option value="">{tr('Нет подключений')}</option>}
        {models.map((m) => (
          <option key={m.id} value={m.id}>
            {modelLabel(m.label)}
          </option>
        ))}
      </select>
    </Field>
  )
}
