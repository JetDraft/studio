import { tr } from './i18n.ts'
import { useCallback, useReducer, useRef } from 'react'
import { appendLog, updateProject, type Project, type Workspace } from './model'
import {
  HistoryConflict,
  projectEdit,
  type HistoryDirection,
  type ProjectEdit,
} from './projectHistory'
import type { Commit } from './storage'

type History = { undo: ProjectEdit[]; redo: ProjectEdit[] }
const limit = 50

export function useProjectHistory(commit: Commit, projectId: string) {
  const histories = useRef(new Map<string, History>())
  const queue = useRef(Promise.resolve())
  const pending = useRef(0)
  const [, redraw] = useReducer((value: number) => value + 1, 0)

  const serialize = useCallback(<T>(save: () => Promise<T>) => {
    pending.current++
    redraw()
    const result = queue.current.then(save).finally(() => {
      pending.current--
      redraw()
    })
    queue.current = result.then(
      () => {},
      () => {},
    )
    return result
  }, [])

  const record = useCallback(
    (id: string, save: () => Promise<ProjectEdit | undefined>) =>
      serialize(async () => {
        const edit = await save()
        if (!edit) return
        const history = histories.current.get(id) || { undo: [], redo: [] }
        history.undo.push(edit)
        if (history.undo.length > limit) history.undo.shift()
        history.redo.length = 0
        histories.current.set(id, history)
      }),
    [serialize],
  )

  const change = useCallback(
    (
      id: string,
      edit: (project: Project, workspace: Workspace) => Project,
      event?: string,
      detail = '',
    ) =>
      record(id, async () => {
        let attempt: { before: Project; after: Project } | undefined
        const saved = await commit((workspace) => {
          const project = workspace.projects.find((item) => item.id === id)
          if (!project) throw Error(tr('Проект уже удалён.'))
          const next = edit(project, workspace)
          // A conflict with another writer retries this callback with the latest project.
          attempt = { before: project, after: next }
          if (next === project) return workspace
          const changed = updateProject(workspace, id, () => next)
          return event ? appendLog(changed, id, event, detail) : changed
        })
        if (attempt) {
          const stored = saved.projects.find((project) => project.id === id)
          // Follow the saved values where the server normalizes a field touched by the edit.
          return projectEdit(attempt.before, attempt.after, event || 'Правка проекта', stored)
        }
      }),
    [commit, record],
  )

  const replay = useCallback(
    (direction: HistoryDirection) => {
      if (pending.current) return Promise.resolve()
      return serialize(async () => {
        const history = histories.current.get(projectId)
        const entry = history?.[direction].at(-1)
        if (!history || !entry) return
        let conflict = false
        await commit((workspace) => {
          const project = workspace.projects.find((item) => item.id === projectId)
          conflict = false
          try {
            if (!project) throw new HistoryConflict()
            const next = entry.apply(project, direction)
            return appendLog(
              updateProject(workspace, projectId, () => next),
              projectId,
              direction === 'undo' ? 'Отменена правка' : 'Повторена правка',
              entry.label,
            )
          } catch (error) {
            if (!(error instanceof HistoryConflict)) throw error
            conflict = true
            return workspace
          }
        })
        history[direction].pop()
        if (conflict) throw new HistoryConflict(entry.label)
        history[direction === 'undo' ? 'redo' : 'undo'].push(entry)
      })
    },
    [commit, projectId, serialize],
  )

  const history = histories.current.get(projectId)
  return {
    change,
    record,
    replay,
    undo: history?.undo.at(-1)?.label,
    redo: history?.redo.at(-1)?.label,
    busy: pending.current > 0,
  }
}

export type ProjectHistory = ReturnType<typeof useProjectHistory>
