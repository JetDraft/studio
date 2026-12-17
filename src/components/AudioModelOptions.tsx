import { useState } from 'react'
import type { ProviderModel } from '../api'
import { tr } from '../i18n'
import { Field } from './UI'

// Keep the corresponding request parameters with their controls. A provider
// switch must not send the previous model's options along with the new ones.
export function useAudioModelOptions(model: ProviderModel | undefined, disabled: boolean) {
  const [bpm, setBpm] = useState(90)
  const [steps, setSteps] = useState(25)
  const [influence, setInfluence] = useState<number>()
  if (model?.role === 'film-music') {
    const field = <Field label={tr('Темп, ударов в минуту')}>
      <input type="number" disabled={disabled} min={30} max={300} step={1} value={bpm || ''}
        onChange={(e) => setBpm(Number(e.target.value))} />
    </Field>
    return { field, params: { bpm }, valid: Number.isInteger(bpm) && bpm >= 30 && bpm <= 300 }
  }
  if (model?.role === 'effects' && model.provider === 'runware') {
    const field = <Field label={tr('Шаги генерации')}>
      <select value={steps} disabled={disabled} onChange={(e) => setSteps(+e.target.value)}>
        {[5, 10, 15, 20, 25, 30].map((n) => <option key={n} value={n}>{n}</option>)}
      </select>
    </Field>
    return { field, params: { effectSteps: steps }, valid: true }
  }
  if (model?.role === 'effects' && model.provider === 'fal') {
    const field = <Field label={tr('Влияние описания')}>
      <select value={influence ?? ''} disabled={disabled} onChange={(e) => setInfluence(e.target.value ? +e.target.value : undefined)}>
        <option value="">{tr('По модели')}</option>
        {[0, .25, .5, .75, 1].map((value) => <option key={value} value={value}>{value * 100}%</option>)}
      </select>
    </Field>
    return { field, params: { promptInfluence: influence }, valid: true }
  }
  return { field: null, params: {}, valid: true }
}
