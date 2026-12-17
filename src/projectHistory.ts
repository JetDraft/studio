import { tr } from './i18n.ts'
import type { Project, Scene } from './model.ts'

export type HistoryDirection = 'undo' | 'redo'
type Fields = Record<string, unknown>
type Row = Fields & { id: string }
type Change = (current: unknown, undo: boolean) => unknown
type Scope = 'project' | 'scene' | 'value'

export class HistoryConflict extends Error {
  constructor(label?: string) {
    super((label ? label + '. ' : '') + tr('Этот шаг затрагивает данные, которые уже изменились.'))
  }
}

const isRecord = (value: unknown): value is Fields =>
  value !== null && typeof value === 'object' && !Array.isArray(value)

function equal(a: unknown, b: unknown): boolean {
  if (a === b) return true
  if (Array.isArray(a) && Array.isArray(b))
    return a.length === b.length && a.every((value, i) => equal(value, b[i]))
  if (!isRecord(a) || !isRecord(b)) return false
  return [...new Set([...Object.keys(a), ...Object.keys(b)])].every((key) =>
    equal(field(a, key), field(b, key)),
  )
}

const field = (value: Fields, key: string) => (Object.hasOwn(value, key) ? value[key] : undefined)

function rows(value: unknown): Map<string, Row> | undefined {
  if (!Array.isArray(value)) return undefined
  const byId = new Map<string, Row>()
  for (const item of value) {
    if (!isRecord(item) || typeof item.id !== 'string' || byId.has(item.id)) return undefined
    byId.set(item.id, item as Row)
  }
  return byId
}

function sceneContent(row: Row) {
  const { revision, lastTakeVersion, folderSounds, ...content } = row
  return content
}

// Use IDs for ordered collections so insertions from the worker or another tab don't shift a patch.
function rowChanges(
  before: Map<string, Row>,
  after: Map<string, Row>,
  stored: Map<string, Row>,
  scenes: boolean,
): Change | undefined {
  const removed = [...before.values()].filter((row) => !after.has(row.id))
  const added = [...after.values()]
    .filter((row) => !before.has(row.id))
    .map((row) => stored.get(row.id) ?? row)
  const common = [...before.keys()].filter((id) => after.has(id))
  const nextCommon = [...after.keys()].filter((id) => before.has(id))
  const reordered = common.some((id, i) => id !== nextCommon[i])
  const changes = new Map<string, Change>()
  for (const id of common) {
    const change = difference(
      before.get(id),
      after.get(id),
      stored.get(id) ?? after.get(id),
      scenes ? 'scene' : 'value',
    )
    if (change) changes.set(id, change)
  }
  if (!removed.length && !added.length && !reordered && !changes.size) return undefined
  const beforeOrder = removed.length ? [...before.keys()] : []
  const afterOrder = added.length ? [...after.keys()] : []

  return (current, undo) => {
    const byId = rows(current)
    if (!byId) throw new HistoryConflict()
    for (const row of undo ? added : removed) {
      const actual = byId.get(row.id)
      if (
        !actual ||
        !equal(scenes ? sceneContent(actual) : actual, scenes ? sceneContent(row) : row)
      )
        throw new HistoryConflict()
      byId.delete(row.id)
    }
    for (const [id, change] of changes) {
      if (!byId.has(id)) throw new HistoryConflict()
      byId.set(id, change(byId.get(id), undo) as Row)
    }
    let result = [...byId.values()]
    if (reordered) {
      const from = undo ? nextCommon : common
      const to = undo ? common : nextCommon
      const members = new Set(from)
      if (
        !equal(
          result.filter((row) => members.has(row.id)).map((row) => row.id),
          from,
        )
      )
        throw new HistoryConflict()
      let i = 0
      result = result.map((row) => (members.has(row.id) ? byId.get(to[i++])! : row))
    }

    const restoring = undo ? removed : added
    if (!restoring.length) return result
    const byAnchor = new Map<string | undefined, Row[]>()
    const insert = new Map(restoring.map((row) => [row.id, row]))
    let anchor: string | undefined
    for (const id of undo ? beforeOrder : afterOrder) {
      const row = insert.get(id)
      if (row) {
        if (byId.has(id)) throw new HistoryConflict()
        const group = byAnchor.get(anchor) || []
        group.push(scenes ? { ...row, revision: Number(row.revision) + 1 } : row)
        byAnchor.set(anchor, group)
      } else if (byId.has(id)) {
        anchor = id
      }
    }
    return [
      ...(byAnchor.get(undefined) || []),
      ...result.flatMap((row) => [row, ...(byAnchor.get(row.id) || [])]),
    ]
  }
}

function fieldChanges(
  before: Fields,
  after: Fields,
  stored: Fields,
  scope: Scope,
): Change | undefined {
  const changes = new Map<string, Change>()
  for (const key of new Set([...Object.keys(before), ...Object.keys(after)])) {
    if (
      (scope === 'project' && key === 'updatedAt') ||
      (scope === 'scene' && (key === 'revision' || key === 'lastTakeVersion'))
    )
      continue
    const previous = field(before, key)
    const next = field(after, key)
    if (previous === next) continue
    const value = field(stored, key)
    const optionalMap =
      (scope === 'project' && key === 'audioMuted') || (scope === 'scene' && key === 'audioLanes')
    const change =
      scope === 'project' && key === 'scenes'
        ? rowChanges(rows(previous)!, rows(next)!, rows(value)!, true)
        : optionalMap
          ? optionalMapChange(previous, next, value)
          : difference(previous, next, value)
    if (change) changes.set(key, change)
  }
  if (scope === 'scene') {
    // Revisions invalidate stale forms. Version numbers stay reserved after a take is removed.
    if (changes.size && before.revision !== after.revision)
      changes.set('revision', (value) => Number(value) + 1)
    if (before.lastTakeVersion !== after.lastTakeVersion && changes.has('takes')) {
      const version = Math.max(
        Number(before.lastTakeVersion || 0),
        Number(after.lastTakeVersion || 0),
      )
      changes.set('lastTakeVersion', (value) => Math.max(Number(value || 0), version))
    }
  }
  if (!changes.size) return undefined
  return (current, undo) => {
    if (!isRecord(current)) throw new HistoryConflict()
    return {
      ...current,
      ...Object.fromEntries(
        [...changes].map(([key, change]) => [key, change(field(current, key), undo)]),
      ),
    }
  }
}

function optionalMapChange(before: unknown, after: unknown, stored: unknown): Change | undefined {
  const change = fieldChanges(
    (before ?? {}) as Fields,
    (after ?? {}) as Fields,
    (stored ?? {}) as Fields,
    'value',
  )
  if (!change) return undefined
  return (current, undo) => {
    const next = change(current ?? {}, undo) as Fields
    return (undo ? before : stored) === undefined &&
      Object.values(next).every((value) => value === undefined)
      ? undefined
      : next
  }
}

function difference(
  before: unknown,
  after: unknown,
  stored: unknown,
  scope: Scope = 'value',
): Change | undefined {
  if (before === after) return undefined
  if (isRecord(before) && isRecord(after) && isRecord(stored))
    return fieldChanges(before, after, stored, scope)
  if (Array.isArray(before) && Array.isArray(after) && Array.isArray(stored)) {
    const previous = rows(before),
      next = rows(after),
      accepted = stored === after ? next : rows(stored)
    if (previous && next && accepted) return rowChanges(previous, next, accepted, false)
    if (stored !== after && equal(before, after)) return undefined
  }
  if (equal(before, stored)) return undefined
  return (current, undo) => {
    const [source, target] = undo ? [stored, before] : [before, stored]
    if (!equal(current, source) && !equal(current, target)) throw new HistoryConflict()
    return target
  }
}

export type ProjectEdit = {
  label: string
  apply: (project: Project, direction: HistoryDirection) => Project
}

export function projectEdit(
  before: Project,
  after: Project,
  label: string,
  stored = after,
): ProjectEdit | undefined {
  const change = difference(before, after, stored, 'project')
  if (change)
    return {
      label,
      apply: (project, direction) => change(project, direction === 'undo') as Project,
    }
}

export type AudioSelection = Pick<Scene, 'id' | 'revision' | 'mix' | 'voiceover'>

export function sceneEdit(
  before: AudioSelection,
  after: AudioSelection,
  label: string,
): ProjectEdit | undefined {
  const change = difference(before, after, after, 'scene')
  if (!change) return undefined
  const id = before.id
  return {
    label,
    apply: (project, direction) => {
      if (!project.scenes.some((scene) => scene.id === id)) throw new HistoryConflict()
      return {
        ...project,
        scenes: project.scenes.map((scene) =>
          scene.id === id ? (change(scene, direction === 'undo') as Scene) : scene,
        ),
      }
    },
  }
}
