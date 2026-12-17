import catalog from './styles.json' with { type: 'json' }
import { tr } from './i18n.ts'
import { modelStyleId, styleId, type Project, type Scene, type Style } from './model.ts'

const catalogById = new Map(catalog.map((style) => [style.id, style]))
export const defaultStyle: Style = catalogById.get(modelStyleId)!

export function styleName(style: Pick<Style, 'id' | 'name'>) {
  return catalogById.has(style.id) ? tr(style.name) : style.name
}
export function styleSubtitle(style: Style) {
  return catalogById.has(style.id) && style.subtitle ? tr(style.subtitle) : style.subtitle
}

export function allStyles(custom: Style[]): Style[] {
  return [defaultStyle, ...custom, ...catalog.filter((s) => s.id !== modelStyleId)]
}

export function visualStyle(
  project: Pick<Project, 'style' | 'customStyles'>,
  scene?: Pick<Scene, 'style'>,
) {
  const id = styleId(project, scene)
  return (
    catalogById.get(id) ||
    project.customStyles.find((style) => style.id === id) || { id, name: id, image: '' }
  )
}
