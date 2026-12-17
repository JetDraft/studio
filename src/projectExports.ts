import { useEffect } from 'react'
import { notifyWorkspace, serverUrl, submitJobs } from './api'
import type { Job } from './model'
import { isExportJob } from './generationActivity'

const downloadKey = 'kontrplan.export-downloads'
let pending: Map<string, number> | undefined

function pendingDownloads() {
  if (!pending) {
    pending = new Map<string, number>()
    try {
      const saved: unknown = JSON.parse(sessionStorage.getItem(downloadKey) || '[]')
      if (Array.isArray(saved)) for (const entry of saved) {
        if (typeof entry === 'string') pending.set(entry, -1)
        else if (Array.isArray(entry) && typeof entry[0] === 'string' && typeof entry[1] === 'number') pending.set(entry[0], entry[1])
      }
    } catch {}
  }
  return pending
}

function saveDownloads(ids: Map<string, number>) {
  try {
    if (ids.size) sessionStorage.setItem(downloadKey, JSON.stringify([...ids]))
    else sessionStorage.removeItem(downloadKey)
  } catch {}
}

export function downloadExport(output: string) {
  const url = serverUrl(output)
  if (!url) return false
  const link = document.createElement('a')
  link.href = url + '?download=1'
  link.download = ''
  document.body.append(link)
  link.click()
  link.remove()
  return true
}

export function trackExportDownloads(ids: string[], after = -1) {
  const current = pendingDownloads()
  for (const id of ids) current.set(id, after)
  saveDownloads(current)
}

export async function submitExport(options: { projectId: string; draft?: boolean; animatic?: boolean; exportFormat?: 'mp4' | 'package' }) {
  const receipt = await submitJobs({ ...options, kind: 'export' })
  trackExportDownloads(receipt.ids)
  notifyWorkspace()
  return receipt
}

export function useExportDownloads(jobs: Job[] | undefined) {
  useEffect(() => {
    if (!jobs) return
    const check = () => {
      const ids = pendingDownloads()
      if (!ids.size) return
      const completed = jobs.filter((job) => {
        const after = ids.get(job.id)
        return after !== undefined && isExportJob(job) && (job.updatedAt ?? job.time) > after &&
          job.status !== 'queued' && job.status !== 'running'
      })
      if (!completed.length) return
      for (const job of completed) ids.delete(job.id)
      saveDownloads(ids)
      for (const job of completed) if (job.status === 'done' && job.output) downloadExport(job.output)
    }
    check()
    window.addEventListener('kontrplan-sync', check)
    return () => window.removeEventListener('kontrplan-sync', check)
  }, [jobs])
}
