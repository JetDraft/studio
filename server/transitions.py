"""Frame-accurate visual transitions on the existing 24 fps timeline."""

KINDS = {'cut', 'fade', 'fadeblack', 'fadewhite', 'wipeleft', 'wiperight', 'wipeup',
         'wipedown', 'slideleft', 'slideright', 'slideup'}


def validate_effect(effect):
    if (not isinstance(effect, dict) or effect.get('type') not in KINDS or
            type(effect.get('frames')) is not int or not 1 <= effect['frames'] <= 48):
        raise ValueError('Проверьте эффект и длительность перехода.')


def scene_effects(project, index, count):
    scenes = project['scenes']
    scene = scenes[index]
    next_scene = scenes[index + 1] if index + 1 < len(scenes) else None
    entry = scene.get('transitionStart') or (project.get('introTransition') if index == 0 else scene.get('transitionIn'))
    exit_fx = scene.get('transitionEnd') or (project.get('outroTransition') if next_scene is None else None)
    legacy = min(3, (count - 1) // 2) if project.get('fadeCuts') else 0
    fade_in = legacy if index and entry is None else 0
    fade_out = legacy if next_scene is not None and exit_fx is None and 'transitionIn' not in next_scene else 0
    start = entry['frames'] if entry and entry['type'] != 'cut' else fade_in
    end = exit_fx['frames'] if exit_fx and exit_fx['type'] != 'cut' else fade_out
    budget = count - 1
    if start + end > budget:
        start = int(budget * start / (start + end) + 0.5)
        end = budget - start
    return entry, exit_fx, start, end, fade_in, fade_out


def blend(kind, frames, offset=0, *, scene_edge=False):
    if kind not in KINDS - {'cut'}:
        raise ValueError('Неизвестный переход.')
    name = kind
    if kind in ('fadeblack', 'fadewhite'):
        if scene_edge:
            name = 'fade'
        else:
            # Limited-range YUV, with neutral chroma on both colour planes.
            luma = 16 if kind == 'fadeblack' else 235
            color = f'if(eq(PLANE,0),{luma},128)'
            name = f"custom:expr='if(gt(P,0.5),lerp({color},A,2*P-1),lerp(B,{color},2*P))'"
    return f'xfade=transition={name}:duration={frames / 24:.9f}:offset={offset / 24:.9f}'


def video_graph(project, index, count, size, base, args, previous, previous_seconds, source_label='[0:v]'):
    entry, exit_fx, start, end, fade_in, fade_out = scene_effects(project, index, count)
    if fade_in and start:
        base.append(f'fade=t=in:s=0:n={start}')
    if fade_out and end:
        base.append(f'fade=t=out:s={count - 1 - end}:n={end}')
    open_fx = entry and entry['type'] != 'cut' and start
    close_fx = exit_fx and exit_fx['type'] != 'cut' and end
    if not open_fx and not close_fx:
        return [source_label + ','.join(base) + '[v]']

    # FFmpeg 7 can clear the frame rate in setpts. xfade needs a constant rate on both inputs.
    fmt = 'format=yuv444p,setsar=1,setpts=PTS-STARTPTS,fps=24'
    filters = [source_label + ','.join(base) + ',' + fmt + '[shot]']
    current = '[shot]'
    dimensions = f's={size[0]}x{size[1]}:r=24'
    scene = project['scenes'][index]
    if open_fx:
        scene_edge = 'transitionStart' in scene
        if previous and not scene_edge:
            source = args.count('-i')
            args.extend(['-ss', max(0, previous_seconds - 1 / 24 - 0.001), '-i', previous])
            filters.append(f'[{source}:v]trim=end_frame=1,tpad=stop_mode=clone:stop={start + 1},{fmt}[before]')
        else:
            color = 'white' if scene_edge and entry['type'] == 'fadewhite' else 'black'
            filters.append(f'color={color}:{dimensions},trim=end_frame={start + 2},{fmt}[before]')
        filters.append('[before]' + current + blend(entry['type'], start, scene_edge=scene_edge) + '[joined]')
        current = '[joined]'
    if close_fx:
        scene_edge = 'transitionEnd' in scene
        color = 'white' if scene_edge and exit_fx['type'] == 'fadewhite' else 'black'
        filters.append(f'color={color}:{dimensions},trim=end_frame={end + 2},{fmt}[after]')
        filters.append(current + '[after]' + blend(exit_fx['type'], end, count - 1 - end, scene_edge=scene_edge) + '[ending]')
        current = '[ending]'
    filters.append(current + 'format=yuv420p[v]')
    return filters
