import { tr } from '../i18n.ts'
import type { ReactNode } from 'react'
import { Wave, type WavePreviewLayer } from './Waveform'

export function AudioPreview({ label, url, layers, muted = false, actions, children }: {
  label: string
  url?: string
  layers?: WavePreviewLayer[]
  muted?: boolean
  actions?: ReactNode
  children?: ReactNode
}) {
  return <section className="ready-audio-player" aria-label={tr('Прослушивание')}>
    <div className="row-tools"><strong>{label}</strong>{actions}</div>
    {layers && <div className="ready-audio-wave"><Wave layers={layers} muted={muted} /></div>}
    {url && <audio key={url} src={url} controls preload="metadata" aria-label={label} />}
    {children}
  </section>
}
