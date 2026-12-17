"""Isolated local vision process. Existing CUDA runtime remains outside the API server."""
import argparse
import csv
import importlib.util
import json
from inspect import signature
from pathlib import Path

import numpy as np
from PIL import Image


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--runtime', required=True, type=Path)
    parser.add_argument('--plans', type=int, nargs='*')
    parser.add_argument('--prompts', type=Path)
    args = parser.parse_args()
    module_spec = importlib.util.spec_from_file_location('local_vision', args.runtime)
    runtime = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(runtime)
    manifest = json.loads((args.root / 'manifest.json').read_text(encoding='utf-8'))
    times = {}
    frame_index = args.root / 'frames.csv'
    if frame_index.exists():
        with frame_index.open(encoding='utf-8-sig', newline='') as source:
            times = {int(row['frame']): float(row['time_s']) for row in csv.DictReader(source)}
    shots = [s for s in manifest['shots'] if not args.plans or s['shot'] in args.plans]
    speech_file = args.root / 'dialogue.json'
    dialogue = json.loads(speech_file.read_text(encoding='utf-8')) if speech_file.is_file() else {}
    output = args.root / 'descriptions.json'
    prompts = json.loads(args.prompts.read_text(encoding='utf-8')) if args.prompts else {}
    document = json.loads(output.read_text(encoding='utf-8')) if output.exists() else {}
    if document.get('promptSignature') != prompts.get('signature') or document.get('source_sha256') != manifest['source_sha256']:
        document = {'source_sha256': manifest['source_sha256'], 'language': 'en', 'human_verified': False,
                    'plans': [], 'promptSignature': prompts.get('signature')}
    model = runtime.LocalVision('qwen3')

    def generate(prompt, frames, **options):
        if 'system_prompt' in signature(model.generate).parameters:
            return model.generate(prompt, frames, system_prompt=prompts.get('system'), **options)
        if prompts.get('customSystem'):
            prompt = prompts['system'] + '\n\n' + prompt
        return model.generate(prompt, frames, **options)

    def select(shot):
        images = sorted((args.root / shot['folder']).glob('frame_*.png'))
        if not images:
            raise ValueError('Plan frames missing')
        chosen = set(int(round(i)) for i in np.linspace(0, len(images) - 1, min(6, len(images))))
        previous = None
        changes = []
        for index, image in enumerate(images):
            with Image.open(image) as frame:
                small = np.asarray(frame.convert('RGB').resize((96, 72)), dtype=np.float32)
            changes.append((0 if previous is None else float(np.abs(small - previous).mean()), index))
            previous = small
        for score, index in sorted(changes, reverse=True):
            if len(chosen) >= 10 or score < .7:
                break
            if min(abs(index - other) for other in chosen) >= max(2, len(images) // 20):
                chosen.add(index)
        return [{'path': images[i], 'frame': shot['start_frame'] + i,
                 'time_s': times.get(shot['start_frame'] + i, shot['start_s'] + (shot['end_s'] - shot['start_s']) * i / max(1, len(images)))} for i in sorted(chosen)]

    if not document.get('context'):
        overview = [select(shot)[0] for shot in shots[::max(1, len(shots) // 8)][:8]]
        document['context'] = generate(prompts.get('overview', 'Describe the general visual setting and the recurring visible figures in this fragment. Keep uncertainty. Do not infer offscreen events.'),
                                       overview, max_tokens=500, image_size=(448, 336))
    for shot in shots:
        if any(entry['shot']['shot'] == shot['shot'] for entry in document['plans']):
            continue
        frames = select(shot)
        prompt = prompts.get('shot', 'Describe this continuous shot in English using the supplied timestamped frames. Cover characters, visible action and changes, composition, background, lighting, and uncertainty. Context is provisional.') + '\n' + document['context']['text']
        cues = dialogue.get(str(shot['shot']), [])
        if cues:
            prompt += (f"\nThis shot starts at source time {shot['start_s']:.3f}s. Local audio timings are relative to that start. "
                       + prompts.get('speech', 'Describe visible mouth motion, listening, and pauses. Only identify an on-screen speaker if supported by the frames. Do not invent or translate dialogue.') + '\n' +
                       json.dumps([{k:c[k] for k in ('start','end','kind')} | {'text':c['text'] if c['kind']=='speech' else ''} for c in cues],ensure_ascii=False))
        result = generate(prompt, frames, max_tokens=1000, image_size=(768, 576))
        document['plans'].append({'shot': shot, 'analyzed_frames': [{'frame': f['frame'], 'time_s': f['time_s']} for f in frames], 'analysis': result})
        temporary = output.with_suffix('.tmp')
        temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(output)
        print(f'Completed plan {shot["shot"]}', flush=True)


if __name__ == '__main__':
    main()
