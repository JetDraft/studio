import { tr } from './i18n.ts'
import { uid, updateProject, updateScene, type Look, type Project, type Visual, type VisualSource, type Workspace } from './model.ts'

export type VisualSnapshot = Pick<Visual, 'name' | 'kind'> & { look: Look }
export type LookSource = VisualSource | { folderId: string; visualId: string }

function currentLook(visual: Visual | undefined, expected: VisualSnapshot) {
  const look = visual?.looks.find((l) => l.id === expected.look.id)
  if (
    !visual ||
    !look ||
    visual.name !== expected.name ||
    visual.kind !== expected.kind ||
    look.image !== expected.look.image ||
    look.name !== expected.look.name ||
    look.description !== expected.look.description ||
    look.context !== expected.look.context
  )
    throw Error(tr('Референс изменился. Откройте его ещё раз.'))
  return { visual, look }
}

export function editVisual(
  project: Project,
  id: string,
  expected: VisualSnapshot,
  next: VisualSnapshot,
) {
  const { visual, look } = currentLook(project.visuals.find((v) => v.id === id), expected)
  const renamed = visual.name !== next.name || visual.kind !== next.kind
  return {
    ...project,
    visuals: project.visuals.map((v) =>
      v !== visual
        ? v
        : {
            ...v,
            name: next.name,
            kind: next.kind,
            ...(next.kind !== 'Персонаж' && { voice: undefined }),
            looks: v.looks.map((l) => (l !== look ? l : { ...l, ...next.look, id: l.id })),
          },
    ),
    scenes: project.scenes.map((s) => {
      const binding = s.bindings[id]
      return binding && (renamed || (binding === look.id && look.image !== next.look.image))
        ? { ...s, revision: s.revision + 1 }
        : s
    }),
  }
}

export function removeVisual(project: Project, id: string) {
  return {
    ...project,
    visuals: project.visuals.filter((v) => v.id !== id),
    scenes: project.scenes.map((scene) => {
      if (!(id in scene.bindings)) return scene
      const bindings = { ...scene.bindings }
      delete bindings[id]
      return { ...scene, bindings, revision: scene.revision + 1 }
    }),
  }
}

export function visualSource(projectId: string, visual: Visual): VisualSource {
  return visual.sharedFrom || { projectId, visualId: visual.id }
}

export function lookSource(workspace: Workspace, project: Project, visual: Visual): LookSource {
  if (project.folderId && visual.folderVisualId)
    return { folderId: project.folderId, visualId: visual.folderVisualId }
  const source = visualSource(project.id, visual)
  const owner = workspace.projects.find((item) => item.id === source.projectId)
  const sharedId = owner?.visuals.find((item) => item.id === source.visualId)?.folderVisualId
  return owner?.folderId && sharedId ? { folderId: owner.folderId, visualId: sharedId } : source
}

export function removeLook(workspace: Workspace, source: LookSource, expected: VisualSnapshot): Workspace {
  const folder = 'folderId' in source ? workspace.projectFolders?.find((item) => item.id === source.folderId) : undefined
  const local = 'projectId' in source ? workspace.projects.find((item) => item.id === source.projectId) : undefined
  const { visual, look } = currentLook((folder?.content?.visuals ?? local?.visuals)?.find((item) => item.id === source.visualId), expected)
  const remaining = visual.looks.filter((item) => item !== look)
  return {
    ...workspace,
    projectFolders: workspace.projectFolders?.map((item) => item === folder && item.content ? {
      ...item, content: { ...item.content, visuals: item.content.visuals.map((asset) =>
        asset === visual ? { ...asset, looks: remaining } : asset) },
    } : item),
    projects: workspace.projects.map((project) => {
      let next = project
      if (project === local) {
        next = { ...project,
          visuals: project.visuals.map((item) => item === visual ? { ...item, looks: remaining } : item),
          scenes: project.scenes.map((scene) => {
            if (scene.bindings[visual.id] !== look.id) return scene
            const bindings = { ...scene.bindings }
            delete bindings[visual.id]
            return { ...scene, bindings, revision: scene.revision + 1 }
          }),
        }
      }
      if (!project.wizard || !project.visuals.some((item) => {
        if (!item.looks.some((variant) => variant.id === look.id)) return false
        const owner = lookSource(workspace, project, item)
        return owner.visualId === source.visualId && ('folderId' in owner
          ? 'folderId' in source && owner.folderId === source.folderId
          : 'projectId' in source && owner.projectId === source.projectId)
      })) return next
      const wizard = { ...project.wizard, guides: { ...project.wizard.guides }, voices: { ...project.wizard.voices } }
      delete wizard.guides[look.id]
      delete wizard.voices[look.id]
      if (wizard.plannedLooks) wizard.plannedLooks = wizard.plannedLooks.filter((id) => id !== look.id)
      return { ...next, wizard }
    }),
  }
}

export function languageEdition(source: Project, id: string, language: string, label: string): Project {
  const edition = structuredClone(source)
  edition.id = id
  edition.name = source.name + ' · ' + label
  edition.created = Date.now()
  edition.updatedAt = edition.created
  edition.dubOf = source.id
  edition.voiceLanguage = language
  edition.scenes.forEach((scene) => { scene.id = uid() })
  edition.visuals.forEach((visual) => { visual.sharedFrom = visualSource(source.id, visual) })
  return edition
}

export function projectVisual(project: Project, source: VisualSource) {
  return project.visuals.find((visual) => {
    const origin = visualSource(project.id, visual)
    return origin.projectId === source.projectId && origin.visualId === source.visualId
  })
}

export function bindVisual(workspace: Workspace, projectId: string, sceneId: string, source: VisualSource, lookId?: string) {
  const project = workspace.projects.find((p) => p.id === projectId)
  const scene = project?.scenes.find((s) => s.id === sceneId)
  if (!project || !scene) throw Error(tr('Проект или сцена уже удалены.'))
  const owner = workspace.projects.find((p) => p.id === source.projectId)
  const original = owner?.visuals.find((v) => v.id === source.visualId && !v.sharedFrom)
  const folderVisualId = owner?.folderId === project.folderId ? original?.folderVisualId : undefined
  const aliases = folderVisualId ? project.visuals.filter((v) => v.folderVisualId === folderVisualId) : []
  const existing = aliases.find((v) => scene.bindings[v.id]) || projectVisual(project, source) || aliases[0]
  const bindings = { ...scene.bindings }
  let next = project
  if (lookId) {
    if (!original?.looks.some((look) => look.id === lookId)) throw Error(tr('Референс или образ уже удалены.'))
    const visual = existing || { ...original, id: uid(), sharedFrom: source, folderVisualId }
    if (bindings[visual.id] === lookId) return workspace
    if (!existing) next = { ...project, visuals: [...project.visuals, visual] }
    bindings[visual.id] = lookId
  } else {
    if (!existing || !bindings[existing.id]) return workspace
    delete bindings[existing.id]
  }
  return updateProject(workspace, projectId, () => updateScene(next, sceneId, { bindings }))
}

export function removeSharedVisual(workspace: Workspace, source: VisualSource): Workspace {
  const owner = workspace.projects.find((project) => project.id === source.projectId)
  const sharedId = owner?.visuals.find((visual) => visual.id === source.visualId)?.folderVisualId
  const folderId = sharedId && owner?.folderId
  return {
    ...workspace,
    ...(folderId && { projectFolders: workspace.projectFolders?.map((folder) =>
      folder.id === folderId && folder.content ? { ...folder, content: { ...folder.content,
        visuals: folder.content.visuals.filter((visual) => visual.id !== sharedId) } } : folder) }),
    projects: workspace.projects.map((project) => {
      if (folderId && project.folderId === folderId) {
        return project.visuals.filter((visual) => visual.folderVisualId === sharedId).reduce(
          (current, visual) => removeVisual(current, visual.id), project)
      }
      const visual = projectVisual(project, source)
      return visual ? removeVisual(project, visual.id) : project
    }),
  }
}
