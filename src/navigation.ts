import { useMemo, useSyncExternalStore } from 'react'
import type { Panel } from './session'
import type { ReferencePlacement } from './projectFrames'

export type StudioPage = {
  projectId: string
  section?: Panel
  detail?: Panel
  sceneId?: string
  placement?: ReferencePlacement
  layers?: Record<string, unknown>
  newProjectImportId?: string
}

const hashFor = (page: StudioPage) => page.projectId ? '#p/' + page.projectId
  : page.section?.kind === 'wizard' && page.section.jobId ? '#wizard/' + page.section.jobId : '#projects'
export function currentPage(): StudioPage {
  const projectId = location.hash.match(/^#p\/([^/]+)/)?.[1] || ''
  const entry = history.state?.kontrplan
  if (entry?.hash === location.hash && entry.page.projectId === projectId) {
    if (entry.page.section?.kind === 'projects') {
      return { projectId: '', section: { kind: 'projects' }, layers: entry.page.layers }
    }
    if (entry.page.section?.kind === 'profile') return { ...entry.page, section: { kind: 'settings' } }
    return entry.page
  }
  const wizardId = location.hash.match(/^#wizard\/([\da-f-]{36})$/)?.[1]
  return projectId
    ? { projectId, sceneId: location.hash.split('/s/')[1] }
    : wizardId ? { projectId, section: { kind: 'wizard', jobId: wizardId } }
    : location.hash === '#projects'
      ? { projectId, section: { kind: 'projects' } }
      : { projectId }
}
function snapshot() {
  return JSON.stringify(currentPage())
}
let shown: string | undefined
const displayed = () => (shown ??= snapshot())
const listeners = new Set<() => void>()
let beforeTraversal: (() => void) | undefined
export function guardBrowserTraversal(guard: () => void) {
  beforeTraversal = guard
  return () => {
    if (beforeTraversal === guard) beforeTraversal = undefined
  }
}
function publish() {
  const next = snapshot()
  if (shown === next) return
  shown = next
  listeners.forEach((listener) => listener())
}
function restore() {
  if (snapshot() !== shown) beforeTraversal?.()
  publish()
}
function subscribe(listener: () => void) {
  if (!listeners.size) {
    window.addEventListener('popstate', restore)
    window.addEventListener('hashchange', restore)
  }
  listeners.add(listener)
  publish()
  return () => {
    listeners.delete(listener)
    if (!listeners.size) {
      window.removeEventListener('popstate', restore)
      window.removeEventListener('hashchange', restore)
    }
  }
}
export function useStudioPage(): StudioPage {
  const value = useSyncExternalStore(subscribe, displayed)
  return useMemo(() => JSON.parse(value), [value])
}
export function navigate(page: StudioPage, replace = false, hash = hashFor(page)) {
  const before = snapshot()
  if (hash === location.hash && before === JSON.stringify(page)) return
  const parent = replace ? history.state?.kontrplan?.parent : before
  history[replace ? 'replaceState' : 'pushState'](
    { ...history.state, kontrplan: { hash, page, parent } },
    '',
    hash,
  )
  publish()
}
export function openProject(projectId: string) {
  navigate({ projectId })
}
export function openWizardRun(jobId: string) {
  navigate({ projectId: '', section: { kind: 'wizard', jobId } })
}
export function openProjectImport(projectId: string, jobId: string) {
  navigate({ projectId, section: { kind: 'queue', jobId }, newProjectImportId: jobId })
}
export function openCatalog(replace = true) {
  navigate({ projectId: '', section: { kind: 'projects' } }, replace)
}
// Browser Back and Forward restore nested dialogs along with their owning project and panel.
export function usePageLayer<T>(key: string, initial: T): [T, (value: T) => void] {
  const page = useStudioPage()
  const value = (page.layers?.[key] as T | undefined) ?? initial
  function set(next: T) {
    const current = currentPage()
    if (
      current.projectId !== page.projectId ||
      current.sceneId !== page.sceneId ||
      JSON.stringify(current.section) !== JSON.stringify(page.section) ||
      JSON.stringify(current.detail) !== JSON.stringify(page.detail)
    )
      return
    const layers = { ...current.layers }
    if (next === initial && JSON.stringify(layers[key]) !== JSON.stringify(page.layers?.[key]))
      return
    if (next === initial) delete layers[key]
    else layers[key] = next
    const target = { ...current }
    if (Object.keys(layers).length) target.layers = layers
    else delete target.layers
    if (snapshot() === JSON.stringify(target)) return
    if (next === initial && history.state?.kontrplan?.parent === JSON.stringify(target))
      history.back()
    else navigate(target, next === initial, location.hash)
  }
  return [value, set]
}
