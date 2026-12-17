import { useEffect, useSyncExternalStore } from 'react'
import type { Job } from './model'

type Submission = {
  id: string
  projectId: string
  name: string
  sceneId?: string
  requestId: string
}
let pending: Submission[] = []
const listeners = new Set<() => void>()
const snapshot = () => pending
function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}
function publish(next: Submission[]) {
  pending = next
  for (const listener of listeners) listener()
}
export function sendingReference(submission: Submission) {
  publish([...pending, submission])
}
export function failedReference(id: string) {
  publish(pending.filter((r) => r.id !== id))
}

// Keep a slow submission visible when the author leaves the library and returns before the receipt.
export function useSendingReferences(projectId: string, sceneId: string | undefined, jobs: Job[]) {
  const list = useSyncExternalStore(subscribe, snapshot)
  const known = (item: Submission) => jobs.some((j) => j.batchId === item.requestId)
  useEffect(() => {
    if (pending.some(known)) publish(pending.filter((r) => !known(r)))
  }, [list, jobs])
  return list.filter(
    (r) => r.projectId === projectId && (!sceneId || r.sceneId === sceneId) && !known(r),
  )
}
