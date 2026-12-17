import { tr } from '../i18n.ts'
import { useEffect, useState } from 'react'

export function useFrameDepth(source: string, preserveSmallObjects: boolean, showObjects: boolean, compositionJob?: string) {
  const query = !source ? '' : showObjects
    ? '/api/frame-objects?' + new URLSearchParams(compositionJob ? { source, job: compositionJob } : { source })
    : '/api/frame-depth?' + new URLSearchParams({ source, details: String(preserveSmallObjects), ...(compositionJob && { job: compositionJob }) })
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState<{ query: string; attempt: number; url?: string; empty?: boolean; error?: string }>()
  useEffect(() => {
    setResult(undefined)
    if (!query) return
    const controller = new AbortController()
    let url: string | undefined
    async function load() {
      try {
        const response = await fetch(query, { signal: controller.signal })
        if (response.status === 204) {
          if (!controller.signal.aborted) setResult({ query, attempt, empty: true })
          return
        }
        if (!response.ok) {
          const details = await response.json().catch(() => null)
          throw Error(details?.detail || tr('Не удалось построить карту глубины.'))
        }
        const blob = await response.blob()
        if (controller.signal.aborted) return
        url = URL.createObjectURL(blob)
        setResult({ query, attempt, url })
      } catch (error) {
        if (!controller.signal.aborted) setResult({ query, attempt, error: (error as Error).message })
      }
    }
    void load()
    return () => {
      controller.abort()
      if (url) URL.revokeObjectURL(url)
    }
  }, [query, attempt])
  const current = result?.query === query && result.attempt === attempt ? result : undefined
  return { url: current?.url, empty: current?.empty, error: current?.error, retry: () => setAttempt((value) => value + 1) }
}
