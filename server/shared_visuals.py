"""Keep the references used by a project in sync with their source project."""

from fastapi import HTTPException


def copied_look_ids(visual, updated, scenes, *, strict=True):
    """Resolve local IDs on first link only. Match by media, never just a similar name."""
    current = {look['id'] for look in updated['looks']}
    bound = {scene['bindings'].get(visual['id']) for scene in scenes}
    aliases = {}
    for look in visual['looks']:
        local_id = look['id']
        if local_id in current or local_id not in bound or not look.get('image'):
            continue
        matches = [other for other in updated['looks'] if other.get('image') == look['image']]
        if len(matches) > 1:
            matches = [other for other in matches
                       if all(other.get(key, '') == look.get(key, '') for key in ('name', 'description'))]
        if len(matches) == 1:
            aliases[local_id] = matches[0]['id']
        elif strict:
            raise HTTPException(422, f'Не удалось однозначно сопоставить образ «{updated["name"]}» '
                                'с оригиналом. Выберите один из сохранённых вариантов.')
    return aliases


def sync_shared_visuals(projects, previous=()):
    old_links = {(p['id'], v['id']): v.get('sharedFrom') for p in previous for v in p.get('visuals', [])}
    origins = {(project['id'], visual['id']): visual for project in projects for visual in project.get('visuals', [])
               if not visual.get('sharedFrom')}
    for project in projects:
        visuals = project.get('visuals', [])
        for index, visual in enumerate(visuals):
            source = visual.get('sharedFrom')
            if not source:
                continue
            original = origins.get((source['projectId'], source['visualId']))
            if original is None:
                # Deleting a project preserves the saved reference in projects that use it.
                visual.pop('sharedFrom')
                continue
            if visual.get('folderVisualId'):
                continue
            updated = dict(original, id=visual['id'], sharedFrom=source)
            updated.pop('folderVisualId', None)
            if updated == visual:
                continue
            visuals[index] = updated
            old_looks = {look['id']: (look['image'], look.get('name')) for look in visual['looks']}
            new_looks = {look['id']: (look['image'], look.get('name')) for look in updated['looks']}
            renamed = any(visual.get(field) != updated.get(field) for field in ('name', 'kind'))
            aliases = (copied_look_ids(visual, updated, project['scenes'])
                       if old_links.get((project['id'], visual['id'])) != source else {})
            for scene in project['scenes']:
                selected = scene['bindings'].get(visual['id'])
                if not selected:
                    continue
                if selected in aliases:
                    scene['bindings'][visual['id']] = aliases[selected]
                    scene['revision'] += 1
                elif selected not in new_looks:
                    del scene['bindings'][visual['id']]
                    scene['revision'] += 1
                elif renamed or old_looks.get(selected) != new_looks[selected]:
                    scene['revision'] += 1
