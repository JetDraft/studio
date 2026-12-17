import type { Project, ProjectFolder } from './model.ts'

export function groupProjects(folders: ProjectFolder[], projects: Project[]) {
  const groups = new Map(folders.map((folder) => [folder.id, { ...folder, projects: [] as Project[] }]))
  const unfiled: Project[] = []
  for (const project of projects) {
    const group = project.folderId ? groups.get(project.folderId) : undefined
    const list = group?.projects || unfiled
    list.push(project)
  }
  return { folders: [...groups.values()], unfiled }
}
