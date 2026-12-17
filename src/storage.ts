import { tr } from './i18n.ts'
import { api, ApiError, upload, serverUrl, notifyWorkspace } from './api'
import { openCatalog } from './navigation'
import { isProject, mapProjectMedia, portableProject } from './package'
import { useCallback, useEffect, useRef, useState } from 'react'
import { uid, type Project, type Workspace } from './model'

let connection: Promise<IDBDatabase> | undefined
function db() {
  if (!connection)
    connection = new Promise((resolve, reject) => {
      const open = indexedDB.open('jetdraft-studio', 1)
      open.onupgradeneeded = () => {
        open.result.createObjectStore('workspace')
        open.result.createObjectStore('media')
      }
      open.onerror = () => reject(open.error)
      open.onsuccess = () => resolve(open.result)
    })
  return connection
}
type Mutate = (workspace: Workspace, deleted: ReadonlySet<string>) => Workspace
export type Commit = (fn: Mutate) => Promise<Workspace>
type Snapshot = { revision: number; workspace: Workspace; deletedProjectIds?: string[] }
async function saveChange(fn: Mutate): Promise<Snapshot> {
  for (let retries = 0; retries < 6; retries++) {
    const snapshot = await api<Snapshot>('workspace')
    const next = fn(snapshot.workspace, new Set(snapshot.deletedProjectIds))
    if (next === snapshot.workspace) return snapshot
    try {
      return await api<Snapshot>(
        'workspace',
        { revision: snapshot.revision, workspace: next },
        'PUT',
      )
    } catch (e) {
      if (!(e instanceof ApiError) || e.status !== 409) throw e
    }
  }
  throw Error(tr('Проект одновременно редактируется в другом окне. Повторите сохранение.'))
}
type StudioMode = { manualOnly: boolean; videoImport: boolean }
let boot: Promise<StudioMode> | undefined
async function initialize() {
  const session = await api<{ manualOnly: boolean; videoImport?: boolean }>('session', {})
  const mode = { manualOnly: session.manualOnly, videoImport: session.videoImport ?? !session.manualOnly }
  return mode
}
export function useWorkspace() {
  const [state, setState] = useState<Workspace>(),
    [mode, setMode] = useState<StudioMode>({ manualOnly: false, videoImport: true }),
    [error, setError] = useState('')
  const sync = useRef<() => Promise<void>>(async () => {})
  const revision = useRef(-1)
  const refresh = useCallback(() => sync.current(), [])
  const commit: Commit = useCallback(async (fn) => {
    try {
      const next = await saveChange(fn)
      if (next.revision >= revision.current) {
        revision.current = next.revision
        setState(next.workspace)
      }
      setError('')
      notifyWorkspace()
      return next.workspace
    } catch (e) {
      setError((e as Error).message)
      throw e
    }
  }, [])
  useEffect(() => {
    let alive = true
    let pending: Promise<void> | null = null
    let signature = ''
    const read = async () => {
      try {
        const flags = await (boot ||= initialize().catch((e) => {
          boot = undefined
          throw e
        }))
        const snapshot = await api<Partial<Snapshot> & { stamp: string; revision: number }>(
          'workspace' + (signature ? '?since=' + encodeURIComponent(signature) : ''),
        )
        if (alive && snapshot.workspace && snapshot.revision >= revision.current) {
          const route = location.hash.match(/^#p\/([^/]+)/)?.[1]
          if (route && snapshot.deletedProjectIds?.includes(route))
            openCatalog()
          revision.current = snapshot.revision
          signature = snapshot.stamp
          setMode(flags)
          setState(snapshot.workspace)
        }
        if (alive) setError('')
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) boot = undefined
        if (alive) setError((e as Error).message)
      }
    }
    const tick = () =>
      (pending ??= read().finally(() => {
        pending = null
      }))
    const refreshAfterChange = async () => {
      // A poll started before submission may still contain the previous queue.
      if (pending) await pending
      if (alive) await tick()
    }
    sync.current = refreshAfterChange
    tick()
    const timer = window.setInterval(tick, 3000)
    window.addEventListener('focus', tick)
    window.addEventListener('kontrplan-sync', refreshAfterChange)
    return () => {
      alive = false
      window.clearInterval(timer)
      window.removeEventListener('focus', tick)
      window.removeEventListener('kontrplan-sync', refreshAfterChange)
    }
  }, [])
  return { state, ...mode, commit, error, refresh }
}
export const storeBlob = upload
export async function mediaBlob(key: string): Promise<Blob> {
  if (!key.startsWith('asset:')) {
    if (!serverUrl(key) && !key.startsWith('/media/') && !key.startsWith('/styles/'))
      throw Error(tr('Неизвестный источник материала'))
    const response = await fetch(serverUrl(key) || key)
    if (!response.ok) throw Error(tr('Файл недоступен'))
    return response.blob()
  }
  const database = await db()
  return new Promise((resolve, reject) => {
    const query = database.transaction('media').objectStore('media').get(key)
    query.onsuccess = () =>
      query.result ? resolve(query.result) : reject(Error(tr('Материал отсутствует в этом браузере')))
    query.onerror = () => reject(query.error)
  })
}
type Lease = { url: string; release: () => void }
const urls = new Map<string, { promise: Promise<string>; count: number }>()
export async function acquire(key: string): Promise<Lease> {
  if (serverUrl(key)) return { url: serverUrl(key), release: () => {} }
  if (!key || key.startsWith('/media/') || key.startsWith('/styles/'))
    return { url: key, release: () => {} }
  if (!key.startsWith('asset:')) throw Error(tr('Неизвестный источник материала'))
  let item = urls.get(key)
  if (!item) {
    item = { promise: mediaBlob(key).then((blob) => URL.createObjectURL(blob)), count: 0 }
    urls.set(key, item)
  }
  item.count++
  try {
    const url = await item.promise
    return {
      url,
      release: () => {
        if (--item!.count === 0) {
          URL.revokeObjectURL(url)
          urls.delete(key)
        }
      },
    }
  } catch (error) {
    urls.delete(key)
    throw error
  }
}
export function useMedia(key = '') {
  const [resolved, setResolved] = useState({ key: '', url: '' })
  useEffect(() => {
    if (!key.startsWith('asset:')) return
    let disposed = false,
      release: (() => void) | undefined
    void acquire(key)
      .then((lease) => {
        if (disposed) lease.release()
        else {
          release = lease.release
          setResolved({ key, url: lease.url })
        }
      })
      .catch(() => {
        if (!disposed) setResolved({ key, url: '' })
      })
    return () => {
      disposed = true
      release?.()
    }
  }, [key])
  if (serverUrl(key)) return serverUrl(key)
  return key.startsWith('/media/') || key.startsWith('/styles/')
    ? key
    : resolved.key === key
      ? resolved.url
      : ''
}
export function download(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob),
    a = document.createElement('a')
  a.href = url
  a.download = name
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 30000)
}
export async function downloadMedia(key: string, name: string) {
  const blob = await mediaBlob(key),
    type = blob.type
  const ext = type === 'audio/mp4'
    ? 'm4a'
    : type.includes('mp4')
    ? 'mp4'
    : type.includes('webm')
      ? 'webm'
      : type.includes('png')
        ? 'png'
        : type.includes('wav')
          ? 'wav'
          : type.includes('webp')
            ? 'webp'
            : (type.split('/')[1] || 'bin').split(';')[0]
  download(blob, name + '.' + ext)
}
function assetKeys(project: Project) {
  const found = new Set<string>()
  mapProjectMedia(project, (key) => {
    if (key.startsWith('asset:') || serverUrl(key)) found.add(key)
    return key
  })
  return [...found]
}
export async function importProject(file: File, manualOnly = false): Promise<Project> {
  const data = JSON.parse(await file.text())
  if (
    data?.format !== 'kontrplan/1' ||
    !data.assets ||
    typeof data.assets !== 'object' ||
    !isProject(data.project)
  )
    throw Error(tr('Пакет повреждён или создан в другой версии JetDraft.'))
  const project = portableProject(data.project),
    remap: Record<string, string> = {},
    records: { key: string; blob: Blob }[] = []
  for (const key of assetKeys(project)) {
    const encoded = data.assets[key]
    if (
      typeof encoded !== 'string' ||
      !/^data:(?:(?:image|video|audio|application)\/[\w.+-]+|text\/(?:plain|markdown))(?:;[^,]*)?;base64,/i.test(encoded)
    )
      throw Error(tr('В пакете отсутствует материал.'))
    if (manualOnly && !/^data:(image|audio)\//i.test(encoded))
      throw Error(tr('В ручном режиме доступны пакеты с изображениями и звуком.'))
    const blob = await (await fetch(encoded)).blob()
    records.push({ key, blob })
  }
  const id = uid()
  for (const record of records) remap[record.key] = await upload(record.blob, id)
  return { ...mapProjectMedia(project, (key) => remap[key] || key), id, created: Date.now() }
}
