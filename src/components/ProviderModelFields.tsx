import { locale, modelLabel, tr } from '../i18n.ts'
import type { ProviderModel } from '../api'
import { chooseVideoModel } from '../videoGeneration'
import { Field } from './UI'

export const providerNames: Record<string, string> = {
  openai: 'OpenAI',
  vidu: 'Vidu',
  runware: 'Runware',
  runpod: 'Runpod',
  fal: 'fal.ai',
}

export function ProviderModelFields({
  models,
  model,
  preferred = '',
  label = tr('Модель API'),
  disabled = false,
  onChange,
}: {
  models: ProviderModel[]
  model?: ProviderModel
  preferred?: string
  label?: string
  disabled?: boolean
  onChange: (selected: ProviderModel) => void
}) {
  const connection = (item: ProviderModel) => item.providerId || item.provider
  const providers = [...new Map(models.map((item) => [connection(item), item.providerLabel || providerNames[item.provider] || item.provider]))]
  const group = models.filter((item) => model && connection(item) === connection(model))
  return (
    <>
      <Field label={tr('Провайдер')}>
        <select
          value={model ? connection(model) : ''}
          disabled={disabled || !providers.length}
          onChange={(e) => {
            const candidates = models.filter((item) => connection(item) === e.target.value)
            const selected = chooseVideoModel(candidates, undefined, preferred)
            if (selected) onChange(selected)
          }}
        >
          {!providers.length && <option value="">{tr('Нет подключённых провайдеров')}</option>}
          {providers.map(([id, name]) => (
            <option key={id} value={id}>
              {modelLabel(name)}
            </option>
          ))}
        </select>
      </Field>
      <Field label={label}>
        <select
          value={model?.id || ''}
          disabled={disabled || !group.length}
          onChange={(e) => {
            const selected = group.find((m) => m.id === e.target.value)
            if (selected) onChange(selected)
          }}
        >
          {!group.length && <option value="">{tr('Нет подключённых моделей')}</option>}
          {group.map((m) => (
            <option key={m.id} value={m.id}>
              {modelLabel(m.label)}
            </option>
          ))}
        </select>
      </Field>
      {model?.gpu && <p className="note model-gpu">
        1 × {model.gpu.name} · {model.gpu.vramGb}{tr(' ГБ VRAM · ')}{model.gpu.precision} ·{' '}
        {model.gpu.usdPerHour.toLocaleString(locale, { minimumFractionDigits: 2 })}{tr(' USD/ч активного воркера')}
      </p>}
    </>
  )
}
