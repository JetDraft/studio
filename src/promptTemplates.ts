import { useEffect, useState } from 'react'
import { api } from './api'

export type PromptTemplate = { id: string; title: string; text: string }
type TemplateLibrary = { items: PromptTemplate[]; revision: string }
const path = 'prompts/templates'
const changedEvent = 'kontrplan-prompt-templates'

export function usePromptTemplates(enabled: boolean) {
  const [library, setLibrary] = useState<TemplateLibrary>()
  const [error, setError] = useState('')
  const [reloadCount, setReloadCount] = useState(0)

  useEffect(() => {
    if (!enabled) return
    const controller = new AbortController()
    function apply(data: TemplateLibrary) {
      setLibrary(data)
      setError('')
    }
    function onChange(event: Event) {
      controller.abort()
      apply((event as CustomEvent<TemplateLibrary>).detail)
    }
    window.addEventListener(changedEvent, onChange)
    api<TemplateLibrary>(path, undefined, undefined, controller.signal).then((data) => {
      if (!controller.signal.aborted) apply(data)
    }).catch((failure: Error) => {
      if (!controller.signal.aborted) setError(failure.message)
    })
    return () => {
      controller.abort()
      window.removeEventListener(changedEvent, onChange)
    }
  }, [enabled, reloadCount])

  return { library, error, reload: () => setReloadCount((value) => value + 1) }
}

export async function savePromptTemplates(items: PromptTemplate[], revision: string) {
  const library = await api<TemplateLibrary>(path, { items, revision }, 'PUT')
  window.dispatchEvent(new CustomEvent(changedEvent, { detail: library }))
}
