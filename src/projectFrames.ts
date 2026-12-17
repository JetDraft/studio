import { tr } from './i18n.ts'
import {
  frameLabel,
  keyFor,
  selectedKeyImage,
  timelineKeys,
  updateScene,
  type FrameReference,
  type FrameTarget,
  type Job,
  type Project,
  type ReferenceImage,
  type Scene,
} from './model.ts'
import { projectGenerationJobs } from './generationActivity.ts'

export type ProjectFrame = ReferenceImage & { time?: number }
export type ReferenceTarget = FrameReference['target'] | `key:${FrameTarget}`
export type ReferencePlacement = {
  sceneId: string
  revision: number
  frame: ProjectFrame
  previous?: ReferenceTarget
}

export function assignedReferences(scene: Scene): (ReferenceImage & { target: ReferenceTarget })[] {
  return [
    ...(scene.frameReferences ?? []),
    ...timelineKeys(scene).flatMap(({ slot, key }) =>
      (key.references ?? []).map((r) => ({ ...r, target: `key:${slot}` as const })),
    ),
  ]
}

export function projectFrameOptions(
  project: Project, jobs: Job[], isSubmitting?: (sceneId: string, slot: FrameTarget) => boolean,
): ProjectFrame[] {
  const pending = projectGenerationJobs(jobs, project.id)
  const dates = new Map<string, number>()
  const images = new Map<string, ProjectFrame>()
  for (const job of jobs) {
    if (
      job.projectId !== project.id ||
      !job.sceneId ||
      job.spec.kind !== 'image' ||
      job.spec.lookName ||
      !job.output ||
      (job.status !== 'done' && job.status !== 'stale')
    )
      continue
    if (!dates.has(job.output)) dates.set(job.output, job.time)
  }
  for (const scene of project.scenes) {
    for (const { slot, label } of timelineKeys(scene)) {
      const image = selectedKeyImage(scene, slot)
      if (!image || images.has(image) || pending.get(scene.id)?.[slot] || isSubmitting?.(scene.id, slot)) continue
      images.set(image, { image, time: dates.get(image), label: `${scene.name} · ${slot.startsWith('middle:') ? label : frameLabel(slot)}` })
    }
  }
  return [...images.values()].sort((a, b) => (b.time ?? 0) - (a.time ?? 0))
}

export function setProjectFrameReference(
  project: Project,
  sceneId: string,
  frame: ProjectFrame,
  expected: ReferenceTarget | undefined,
  target: ReferenceTarget | undefined,
  revision?: number,
  previous?: ReferenceImage,
) {
  const scene = project.scenes.find((s) => s.id === sceneId)
  if (!scene) throw Error(tr('Сцена уже удалена.'))
  if (revision !== undefined && scene.revision !== revision)
    throw Error(tr('Сцена изменилась. Выберите кадр ещё раз.'))
  const matches = assignedReferences(scene).filter((r) => r.image === frame.image)
  const originalImage = previous?.image ?? frame.image
  if (
    expected &&
    !assignedReferences(scene).some(
      (r) =>
        r.image === originalImage &&
        r.target === expected &&
        (!previous || previous.label === r.label),
    )
  )
    throw Error(tr('Выбор кадра изменился. Проверьте референсы сцены.'))
  const replacing = !!(previous && expected && target === expected)
  if (
    target === expected &&
    (!replacing || (previous.image === frame.image && previous.label === frame.label))
  )
    return project
  if (
    target &&
    matches.some(
      (r) =>
        !(r.target === expected && r.image === originalImage) &&
        (r.target === target || (!r.target.startsWith('key:') && !target.startsWith('key:'))),
    )
  )
    throw Error(tr('Изображение уже назначено. Измените назначение у добавленного референса.'))
  let next = scene
  function edit(scope: ReferenceTarget, add: boolean) {
    const image = { image: frame.image, label: frame.label }
    if (scope === 'scene' || scope === 'first' || scope === 'last') {
      const items = next.frameReferences ?? []
      const refs = replacing
        ? items.map((r) =>
            r.image === originalImage && r.target === scope ? { ...image, target: scope } : r,
          )
        : add
          ? [...items, { ...image, target: scope }]
          : items.filter((r) => r.image !== originalImage || r.target !== scope)
      next = { ...next, frameReferences: refs.length ? refs : undefined }
      return
    }
    const slot = scope.slice(4) as FrameTarget
    const key = keyFor(next, slot)
    if (!key) throw Error(tr('Этот ключевой кадр уже удалён.'))
    const refs = replacing
      ? key.references?.map((r) => (r.image === originalImage ? image : r))
      : add
        ? [...(key.references ?? []), image]
        : key.references?.filter((r) => r.image !== originalImage)
    const changed = { ...key, references: refs?.length ? refs : undefined }
    if (slot === 'first' || slot === 'last')
      next = { ...next, keys: { ...next.keys, [slot]: changed } }
    else
      next = {
        ...next,
        middleKeys: next.middleKeys!.map((k) => (k === key ? { ...changed, at: k.at } : k)),
      }
  }
  if (expected && !replacing) edit(expected, false)
  if (target) edit(target, true)
  return updateScene(project, scene.id, next)
}
