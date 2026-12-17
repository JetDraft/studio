import { useEffect, useState } from 'react'
import { api, serverUrl } from '../api'
import type { WaveLayer } from '../model'
import { mediaBlob } from '../storage'

type Peaks = { values: number[]; seconds: number; peak: number }
export type WavePreviewLayer = Omit<WaveLayer, 'length'> & { length?: number }
const waves = new Map<string, Promise<Peaks | null>>()
async function wavePath(key: string) {
  let cached = waves.get(key)
  if (!cached) {
    cached = (async () => {
      if (serverUrl(key)) return api<Peaks | null>('media/' + key.slice(4) + '/waveform')
      const data = await mediaBlob(key)
      if (data.size > 24 * 1024 * 1024) return null
      const audio = await new OfflineAudioContext(1, 1, 16000).decodeAudioData(
          await data.arrayBuffer(),
        ),
        pcm = audio.getChannelData(0)
      const bins = 1200,
        peaks = Array.from({ length: bins }, (_, i) => {
          const start = Math.floor((i * pcm.length) / bins),
            end = Math.floor(((i + 1) * pcm.length) / bins)
          let value = 0
          for (let j = start; j < end; j += Math.max(1, Math.floor((end - start) / 160)))
            value = Math.max(value, Math.abs(pcm[j]))
          return value
        })
      return { values: peaks, peak: Math.max(0.015, ...peaks), seconds: audio.duration }
    })().catch(() => null)
    waves.set(key, cached)
  }
  return cached
}
export function Wave({ layers, muted }: { layers: WavePreviewLayer[]; muted: boolean }) {
  const assets = JSON.stringify(layers.map((l) => l.asset))
  const [samples, setSamples] = useState<{ assets: string; peaks: (Peaks | null)[] }>()
  useEffect(() => {
    let alive = true
    void Promise.all((JSON.parse(assets) as string[]).map(wavePath)).then((peaks) => {
      if (alive) setSamples({ assets, peaks })
    })
    return () => {
      alive = false
    }
  }, [assets])
  const peaks = samples?.assets === assets ? samples.peaks : []
  const hasSound = peaks.some((sample) => sample && sample.peak > 0)
  const path = hasSound
    ? Array.from({ length: 180 }, (_, i) => {
        let level = 0
        for (const [n, layer] of layers.entries()) {
          const sample = peaks[n]
          if (!sample?.seconds) continue
          const elapsed = ((layer.length ?? sample.seconds) * i) / 180 - (layer.delay ?? 0)
          if (elapsed < 0) continue
          const time = layer.offset + elapsed
          const t = layer.repeat ? time % sample.seconds : time
          level +=
            ((sample.values[Math.floor((sample.values.length * t) / sample.seconds)] || 0) /
              sample.peak) *
            layer.gain
        }
        const amplitude = 12 * Math.min(1, level)
        return 'M' + i + ' ' + (14 - amplitude).toFixed(1) + 'v' + (2 * amplitude).toFixed(1)
      }).join('')
    : ''
  return (
    <svg
      viewBox="0 0 180 28"
      preserveAspectRatio="none"
      className={'wave ' + (muted ? 'off' : '')}
      aria-hidden="true"
    >
      <path d={'M0 14h180' + path} />
    </svg>
  )
}
