"""Production API and assistant workflow with isolated storage and provider fixtures."""
import asyncio
import base64
import io
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch
from zipfile import ZipFile

import httpx
from fastapi.testclient import TestClient
from PIL import Image

from server.app import create_app
from server.config import Config
from server.media import ffmpeg
from server.providers import Providers
from server.store import uid
from server.voice_catalog import RUNWARE_SPEECH_MODEL


def enqueue_calls(*actions):
    return httpx.Response(200, json={'status': 'completed', 'output': [
        dict(type='function_call', id='fc_' + (identifier := uid()), call_id='call_' + identifier,
             name=name, arguments=json.dumps(arguments, ensure_ascii=False), status='completed')
        for name, arguments in actions]})


def answer(text):
    return httpx.Response(200, json={'status': 'completed', 'output': [
        {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': text}]}]})


def upload_test_mp3(client, folder):
    path = Path(folder) / 'music.mp3'
    ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000:duration=4', '-c:a', 'libmp3lame', path])
    return client.post('/api/v1/media', files={'file': ('Музыка.mp3', path.read_bytes(), 'audio/mpeg')}).raise_for_status().json()


class ProductionTest(unittest.TestCase):
    def test_runpod_resolution_limit_and_reshoot_pilot_precede_submission(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=False, manual_only=False))
            with TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                settings_url = '/api/studio/settings'
                revision = client.get(settings_url).json()['revision']
                settings = client.put(settings_url + '/providers/runpod', json=dict(
                    revision=revision, adapter='runpod', label='Runpod',
                    baseUrl='https://api.runpod.ai/v2/fixture-h3', key='fixture',
                )).raise_for_status().json()
                model = next(item for item in settings['models'] if item['id'] == 'runpod/minimax-h3')
                client.put(settings_url + '/models/runpod/minimax-h3', json=dict(
                    revision=settings['revision'], label=model['label'], providerId=model['providerId'],
                    nativeId=model['nativeId'], kind='video', params={'maxSecondsByResolution': {'768p': 6}},
                )).raise_for_status()
                created = client.post('/api/v1/projects', json=dict(
                    name='Ангар', reshoot={}, mode='edit', aspectRatio='9:16', resolution='768p',
                    scenes=[dict(name='Резервуар', seconds=6, script='A concrete bay.'),
                            dict(name='Коридор', seconds=11, script='A concrete corridor.'),
                            dict(name='Лестница', seconds=5, script='The stairway.')],
                )).raise_for_status().json()
                project_id, (first, second, third) = created['projectId'], created['scenes']
                project_url = '/api/v1/projects/' + project_id
                self.assertEqual(client.get(project_url).json()['scriptVideoLimits']['maxSeconds'], 6)
                media_path = Path(folder) / 'recording.mp4'
                ffmpeg(['-f', 'lavfi', '-i', 'color=s=64x64:d=11:r=24', '-c:v', 'libx264', media_path])
                upload = client.post('/api/v1/media', files={'file': ('recording.mp4', media_path.read_bytes(), 'video/mp4')})
                clip = upload.raise_for_status().json()
                for scene in (first, second, third):
                    change = client.post('/api/v1/actions/update_scene', json=dict(
                        projectId=project_id, sceneId=scene['id'], revision=scene['revision'],
                        videoReference=dict(url=clip['reference'], start=0, duration=scene['seconds'], hasAudio=False),
                    )).raise_for_status().json()['scenes'][0]
                    for slot, image in [('first', '/media/s1-a.webp'), ('last', '/media/s1-b.webp')]:
                        change = client.post('/api/v1/actions/set_keyframe', json=dict(
                            projectId=project_id, sceneId=scene['id'], revision=change['revision'], slot=slot, image=image,
                        )).raise_for_status().json()['scenes'][0]

                def plan(**fields):
                    return client.post('/api/v1/jobs/plan', json=dict(
                        projectId=project_id, kind='video', alternatives=False, **fields,
                    )).raise_for_status().json()

                batch = plan(operation='batch')
                self.assertEqual(batch['count'], 0)
                self.assertIn('пробный дубль', batch['rows'][0]['reason'])
                self.assertIn('768p', batch['rows'][1]['reason'])
                self.assertEqual(batch['rows'][1]['cutAt'], 6)
                self.assertEqual(plan(sceneId=second['id'], resolution='480p')['count'], 1)
                pilot = plan(sceneId=first['id'])
                self.assertEqual(pilot['count'], 1)
                job_id, = client.post('/api/v1/jobs', json=dict(
                    projectId=project_id, sceneId=first['id'], kind='video', alternatives=False,
                    planToken=pilot['token'], requestId=uid(),
                )).raise_for_status().json()['ids']
                store = app.state.store
                job = store.job(job_id)['value']
                self.assertEqual(job['request']['mode'], 'frames-to-video')
                self.assertEqual(len(job['request']['images']), 2)
                self.assertNotIn('referenceVideo', job['request'])
                self.assertEqual(store.claim('pilot', lane='generation')['id'], job_id)
                from server.studio import ref
                store.finish(job_id, 'pilot', dict(take=dict(video=clip['media'], poster=ref('/media/s1-a.webp'),
                                                             durationMs=6000)))
                project = client.get(project_url).json()['project']
                self.assertEqual(project['scenes'][0]['takes'][0]['reshootResolution'], '768p')
                client.post('/api/v1/actions/update_project', json=dict(
                    projectId=project_id, updatedAt=project['updatedAt'], reshoot={'approvedTakeId': job_id},
                )).raise_for_status()
                after = plan(operation='batch')
                self.assertEqual(after['count'], 1)
                self.assertEqual(after['rows'][0]['reason'], 'Уже готово')
                self.assertIn('лимит профиля', after['rows'][1]['reason'])
                client.post('/api/v1/actions/set_keyframe', json=dict(
                    projectId=project_id, sceneId=first['id'], revision=project['scenes'][0]['revision'],
                    slot='first', image='/media/s1-b.webp',
                )).raise_for_status()
                stale_pilot = plan(operation='batch')
                self.assertEqual(stale_pilot['count'], 0)
                self.assertIn('пробный дубль', stale_pilot['rows'][2]['reason'])

    def test_photo_prompt_allows_scene_audio_without_passing_it_to_video(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=False, manual_only=False))
            with TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                client.put('/api/providers/settings', json={'runwareKey': 'fixture'}).raise_for_status()
                created = client.post('/api/v1/projects', json={
                    'name': 'Сцена со звуком', 'workMode': 'photo-prompt',
                    'videoModel': 'minimax:h3@0', 'resolution': '768p',
                    'scenes': [{'name': 'У двери', 'seconds': 6, 'script': 'Лида оборачивается на звук.'}],
                }).raise_for_status().json()
                scene, = created['scenes']
                target = dict(projectId=created['projectId'], sceneId=scene['id'])
                media = upload_test_mp3(client, folder)
                updated = client.post('/api/v1/actions/update_scene', json=dict(
                    target, revision=scene['revision'], mix={'voice': {'url': media['reference']}},
                )).raise_for_status().json()
                client.post('/api/v1/actions/set_keyframe', json=dict(
                    target, revision=updated['scenes'][0]['revision'], slot='first', image='/media/s1-a.webp',
                )).raise_for_status()

                effects = dict(target, kind='voiceover', operation='batch', speech=False, ambience=True,
                               music=False, effectsModel='mirelo:1@1', ambiencePrompt='Шаги за дверью.')
                audio_plan = client.post('/api/v1/jobs/plan', json=effects).raise_for_status().json()
                self.assertEqual(audio_plan['count'], 1)
                self.assertEqual(audio_plan['rows'][0]['audioLane'], 'effects')
                client.post('/api/v1/jobs', json=dict(
                    effects, planToken=audio_plan['token'], requestId=uid(),
                )).raise_for_status()

                video = dict(target, kind='video', useAudioReference=True)
                video_plan = client.post('/api/v1/jobs/plan', json=video).raise_for_status().json()
                self.assertEqual(video_plan['count'], 1)
                self.assertEqual(video_plan['video']['inputMode'], 'frames')
                queued = client.post('/api/v1/jobs', json=dict(
                    video, planToken=video_plan['token'], requestId=uid(),
                )).raise_for_status().json()
                request = app.state.store.job(queued['ids'][0])['value']['request']
                self.assertFalse(request['useAudioReference'])
                self.assertNotIn('speechAudio', request)
                self.assertNotIn('referenceAudio', request)

    def test_agent_scopes_preview_to_one_scene_and_reuses_the_receipt(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=False, manual_only=False))
            with TestClient(app) as studio, TestClient(app) as agent:
                studio.post('/api/session', json={}).raise_for_status()
                studio.put('/api/providers/settings', json={'openaiKey': 'fixture'}).raise_for_status()
                token = studio.post('/api/production-tokens', json={'name': 'Проверка'}).json()['token']
                agent.headers['Authorization'] = 'Bearer ' + token
                created = agent.post('/api/v1/projects', json={'name': 'Выпуск', 'scenes': [
                    {'name': 'Первый план', 'script': 'Лида входит.'},
                    {'name': 'Второй план', 'script': 'Лида садится.'},
                ]}).json()
                project, (first, second) = created['projectId'], created['scenes']
                details = agent.post('/api/v1/actions/get_project', json={'projectId': project,
                                     'sceneIds': [second['id'], first['id']]}).json()
                self.assertEqual([item['id'] for item in details['scenes']], [first['id'], second['id']])

                preview_path, submit_path = '/api/v1/jobs/plan', '/api/v1/jobs'
                request = dict(projectId=project, sceneId=second['id'], kind='image')
                preview = agent.post(preview_path, json=request).json()
                self.assertEqual([(r['sceneId'], r['slot']) for r in preview['rows']], [(second['id'], 'first')])
                self.assertEqual(preview['count'], 1)
                self.assertEqual(preview['jobsWithoutEstimate'], 1)
                self.assertEqual(agent.post(preview_path, json=dict(request, sceneIds=[first['id']])).status_code, 422)

                agent.post('/api/v1/actions/update_scene', json=dict(projectId=project, sceneId=second['id'],
                           revision=second['revision'], script='Лида встаёт.')).raise_for_status()
                body = dict(request, requestId=uid(), planToken=preview['token'])
                self.assertEqual(agent.post(submit_path, json=body).status_code, 409)
                body['planToken'] = agent.post(preview_path, json=request).json()['token']
                submitted = agent.post(submit_path, json=body)
                submitted.raise_for_status()
                self.assertEqual(agent.post(submit_path, json=body).json(), submitted.json())
                job_id, = submitted.json()['ids']
                queued = agent.get('/api/v1/jobs', params=dict(projectId=project, sceneId=second['id'], status='queued')).json()
                self.assertEqual([job['id'] for job in queued['jobs']], [job_id])
                stop = dict(json={'jobIds': [job_id]}, headers={'Idempotency-Key': uid()})
                stopped = agent.post('/api/v1/jobs/stop', **stop).json()
                self.assertEqual(stopped['count'], 1)
                self.assertEqual(agent.post('/api/v1/jobs/stop', **stop).json(), stopped)
                self.assertEqual(agent.get('/api/v1/jobs/' + job_id).json()['status'], 'cancelled')

    def test_agent_can_preview_import_look_and_export_and_configure_an_edition(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=False, manual_only=False))
            with TestClient(app) as agent:
                agent.post('/api/session', json={}).raise_for_status()
                agent.put('/api/providers/settings', json={'runwareKey': 'fixture', 'openaiKey': 'fixture'}).raise_for_status()
                project = agent.post('/api/v1/projects', json=dict(name='Фильм', scenes=[dict(name='План')])).json()
                project_id, (scene,) = project['projectId'], project['scenes']
                actions, plan = '/api/v1/actions/', '/api/v1/jobs/plan'
                clip = app.state.store.config.root / 'public/media/s1-a.mp4'
                with clip.open('rb') as stream:
                    uploaded = agent.post('/api/v1/media', params={'project': project_id},
                                          files={'file': ('Сцена.mp4', stream, 'video/mp4')}).json()
                self.assertEqual(agent.get(uploaded['downloadPath']).status_code, 200)
                source = uploaded['reference']
                import_id = uid()
                request = dict(kind='analyze', projectId=import_id, source=source,
                               newProject=dict(id=import_id, name='Импорт', mode='edit'))
                planned = agent.post(plan, json=request)
                planned.raise_for_status()
                self.assertEqual(planned.json()['count'], 1)
                self.assertEqual(agent.get('/api/v1/projects/' + import_id).status_code, 404)
                imported = agent.post('/api/v1/jobs', json=dict(request, requestId=uid(), planToken=planned.json()['token']))
                imported.raise_for_status()
                self.assertFalse(app.state.store.job(imported.json()['ids'][0])['value']['request']['split'])

                project = agent.post(actions + 'update_project', json=dict(projectId=project_id,
                                     updatedAt=project['project']['updatedAt'], workMode='photo-audio-video-prompt',
                                     videoModel='minimax:h3@max-refs')).json()['project']
                models = agent.get('/api/v1/models', params=dict(projectId=project_id, kind='video', configuredOnly=True)).json()
                self.assertEqual(models['scriptVideoLimits']['inputMode'], 'reference')
                self.assertTrue(models['catalog']['video'])
                self.assertTrue(all(project['workMode'] in model['workModes'] for model in models['catalog']['video']))
                save_reference = dict(projectId=project_id, sceneId=scene['id'], revision=scene['revision'])
                saved = agent.post(actions + 'update_scene', json=dict(save_reference, videoReference=dict(url=source, duration=3)))
                saved.raise_for_status()
                full = agent.post(actions + 'get_project', json=dict(projectId=project_id, sceneId=scene['id'])).json()['scene']
                self.assertEqual(full['videoReference']['url'], source)
                agent.post(actions + 'update_scene', json=dict(save_reference, revision=full['revision'],
                           videoReference=None)).raise_for_status()

                cast = agent.post(actions + 'save_visual', json=dict(projectId=project_id, kind='Персонаж', name='Антон',
                                  voice=dict(language='ru', preset=models['voicePresets']['ru'][0]))).json()['visual']
                look = agent.post(plan, json=dict(kind='image', operation='look', projectId=project_id,
                                                  visualId=cast['id'], lookName='Основной', description='Мужчина в пальто.'))
                look.raise_for_status()
                self.assertEqual(look.json()['count'], 1)
                edition = agent.post(actions + 'create_language_edition', json=dict(projectId=project_id, language='en')).json()
                copy = agent.get('/api/v1/projects/' + edition['projectId']).json()['project']
                self.assertEqual((copy['dubOf'], copy['voiceLanguage']), (project_id, 'en'))
                self.assertNotEqual(copy['scenes'][0]['id'], scene['id'])
                self.assertEqual(copy['visuals'][0]['sharedFrom']['projectId'], project_id)
                export = agent.post(plan, json=dict(projectId=copy['id'], kind='export', draft=True, animatic=True))
                export.raise_for_status()
                self.assertEqual(export.json()['count'], 1)

    def test_project_default_and_video_jobs_use_the_mode_contract(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=False, manual_only=False))
            with TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                client.put('/api/providers/settings', json={'falKey': 'fixture', 'runwareKey': 'fixture'}).raise_for_status()
                snapshot = client.get('/api/workspace').json()
                snapshot['workspace']['prefs']['model'] = 'prunaai:p-video@2-audio'
                client.put('/api/workspace', json=snapshot).raise_for_status()
                models = client.get('/api/v1/models').json()
                default = models['defaults']['workMode']
                self.assertEqual(default, 'photo-audio-prompt')
                model = next(item for item in models['catalog']['video'] if item['id'] == models['defaults']['videoModel'])
                self.assertTrue(model['configured'])
                self.assertIn(default, model['workModes'])

                payload = dict(name='Проверка режима', scenes=[dict(name='План', seconds=3, script='Лида входит.')])
                created = client.post('/api/v1/projects', json=payload)
                created.raise_for_status()
                project = created.json()['project']
                self.assertEqual((project['workMode'], project['videoModel']), (default, model['id']))
                limits = client.get('/api/v1/projects/' + project['id']).json()['scriptVideoLimits']
                scene = created.json()['scenes'][0]
                media = app.state.store.config.root / 'public/media'
                first = '/media/' + next(media.glob('*.webp')).name
                client.post('/api/v1/actions/set_keyframe', json=dict(
                    projectId=project['id'], sceneId=scene['id'], revision=scene['revision'], slot='first',
                    image=first, chosen=True,
                )).raise_for_status()
                request = dict(kind='video', projectId=project['id'], sceneIds=[scene['id']], operation='single')
                preview = client.post('/api/v1/jobs/plan', json=request)
                preview.raise_for_status()
                video = preview.json()['video']
                self.assertEqual(video, {key: limits[key] for key in ('workMode', 'modelId', 'inputMode', 'aspectRatio', 'resolution')})
                self.assertIn(video['resolution'], limits['resolutions'])
                self.assertEqual(video['inputMode'], 'reference')
                self.assertEqual(preview.json()['count'], 1)
                self.assertNotIn('speechDelivery', preview.json()['rows'][0])
                self.assertEqual(client.post('/api/v1/jobs/plan', json=request | {'inputMode': 'frames'}).status_code, 400)

                explicit = client.post('/api/v1/projects', json=payload | {
                    'workMode': default, 'videoModel': 'fal-ai/ltx-2.3/audio-to-video',
                })
                explicit.raise_for_status()
                explicit_id = explicit.json()['projectId']
                contract = client.get('/api/v1/projects/' + explicit_id).json()['scriptVideoLimits']
                self.assertEqual((contract['inputMode'], contract['maxSeconds']), ('voice', 10))
                rejected = client.post('/api/v1/projects', json=payload | {'workMode': default, 'videoModel': 'viduq3-turbo'})
                self.assertEqual(rejected.status_code, 422)
                selected = client.post('/api/v1/projects', json=payload | {'workMode': 'photo-prompt', 'videoModel': 'viduq3-turbo',
                                                                         'aspectRatio': '9:16', 'resolution': '720p'})
                selected.raise_for_status()
                self.assertEqual((selected.json()['project']['workMode'], selected.json()['project']['aspectRatio']), ('photo-prompt', '9:16'))
                client.put('/api/providers/settings', json={'viduKey': 'fixture'}).raise_for_status()
                scene = selected.json()['scenes'][0]
                project_id = selected.json()['projectId']
                client.post('/api/v1/actions/set_keyframe', json=dict(projectId=project_id, sceneId=scene['id'],
                            revision=scene['revision'], slot='first', image='/media/s1-a.webp')).raise_for_status()
                request.update(projectId=project_id, sceneIds=[scene['id']])
                preview = client.post('/api/v1/jobs/plan', json=request).json()
                self.assertEqual(preview['video'], dict(workMode='photo-prompt', modelId='viduq3-turbo',
                                                        inputMode='frames', aspectRatio='9:16', resolution='720p'))
                self.assertEqual(preview['count'], 1)
                self.assertEqual(client.post('/api/v1/jobs/plan', json=request | {'resolution': '480p'}).status_code, 400)
                hd = client.post('/api/v1/jobs/plan', json=request | {'resolution': '1080p'}).raise_for_status().json()
                self.assertEqual(hd['video']['resolution'], '1080p')
                project = client.get('/api/v1/projects/' + project_id).raise_for_status().json()['project']
                edit = '/api/v1/actions/update_project'
                landscape = client.post(edit, json=dict(projectId=project_id, updatedAt=project['updatedAt'],
                                                        aspectRatio='16:9')).raise_for_status().json()['project']
                stale = client.post('/api/v1/jobs', json=dict(request, planToken=preview['token'], requestId=uid()))
                self.assertEqual(stale.status_code, 409)
                client.post(edit, json=dict(projectId=project_id, updatedAt=landscape['updatedAt'], aspectRatio='9:16')).raise_for_status()
                preview = client.post('/api/v1/jobs/plan', json=request).raise_for_status().json()
                queued = client.post('/api/v1/jobs', json=dict(request, planToken=preview['token'], requestId=uid()))
                queued.raise_for_status()
                job = app.state.store.job(queued.json()['ids'][0])['value']
                self.assertEqual((job['spec']['model'], job['spec']['inputMode']), ('viduq3-turbo', 'frames'))
                self.assertEqual((job['request']['aspectRatio'], job['request']['resolution']), ('9:16', '720p'))

    def test_saved_image_default_is_used_for_frames_and_looks(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=False, manual_only=False))
            with TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                app.state.vault.save('owner', {'openaiKey': 'fixture', 'imageModel': 'fixture-custom-image'})
                snapshot = client.get('/api/workspace').json()
                snapshot['workspace']['prefs']['imageModel'] = 'gpt-image-2'
                client.put('/api/workspace', json=snapshot).raise_for_status()

                model = 'gpt-image-2.5-sunburst'
                client.put('/api/providers/settings', json={'assistantEffort': 'high'}).raise_for_status()
                saved = client.put('/api/providers/settings', json={'imageModel': model})
                saved.raise_for_status()
                settings = client.get('/api/providers/settings').json()
                self.assertEqual(settings['defaults']['imageModel'], model)
                self.assertEqual(settings['assistant']['effort'], 'high')
                self.assertEqual(client.get('/api/v1/models').json()['defaults']['imageModel'], model)
                self.assertIn('fixture-custom-image', [entry['id'] for entry in settings['catalog']['image']])
                prefs = client.get('/api/workspace').json()['workspace']['prefs']
                self.assertEqual(prefs['imageModel'], model)

                created = client.post('/api/v1/projects', json={
                    'name': 'Проверка модели', 'scenes': [{'name': 'Вход', 'script': 'Алёна подходит к столу.'}],
                }).json()
                for operation, fields in (
                    ('single', dict(sceneIds=[created['scenes'][0]['id']])),
                    ('look', dict(objectKind='Персонаж', objectName='Алёна', lookName='Основной образ',
                                  description='Женщина в зелёной футболке')),
                ):
                    with self.subTest(operation=operation):
                        received = client.post('/api/submit', json=dict(
                            kind='image', operation=operation, projectId=created['projectId'], requestId=uid(), **fields,
                        ))
                        received.raise_for_status()
                        job_id, = received.json()['ids']
                        self.assertEqual(app.state.store.job(job_id)['value']['request']['model'], model)

    def test_preflight_resolves_image_defaults_and_preserves_video_duration(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=False, manual_only=False))
            with TestClient(app) as client:
                client.post('/api/session', json={})
                client.put('/api/providers/settings', json={'openaiKey': 'image-fixture', 'viduKey': 'video-fixture'})
                dialogue = {'status': 'ready', 'language': 'ru', 'cues': [
                    {'start': 2.4, 'end': 13.7, 'text': 'Длинная реплика.'},
                    {'start': 14.3, 'end': 17.2, 'text': 'Вторая реплика.'},
                ]}
                created = client.post('/api/v1/projects', json={'name': 'Проверка', 'workMode': 'photo-prompt', 'aspectRatio': '9:16', 'scenes': [
                    {'name': 'Разговор', 'seconds': 18, 'script': 'Сцена за столом.', 'dialogue': dialogue},
                    {'name': 'Перебивка', 'seconds': 3, 'script': 'Река.'},
                    {'name': 'Реплики без тайминга', 'seconds': 19, 'script': 'Лида рассказывает о поездке.'},
                ]}).json()
                project = created['projectId']
                long, short, untimed = created['scenes']
                base = {'projectId': project, 'operation': 'batch'}
                image_plan = client.post('/api/plan', json=base | {'kind': 'image'}).json()
                self.assertEqual(image_plan['count'], 6)
                for scene in (long, short):
                    result = client.post('/api/v1/actions/set_keyframe', json={
                        'projectId': project, 'sceneId': scene['id'], 'revision': scene['revision'],
                        'slot': 'first', 'image': '/media/s1-a.webp'})
                    self.assertEqual(result.status_code, 200, result.text)
                video = base | {'kind': 'video', 'model': 'viduq3-turbo', 'resolution': '540p'}
                preview = client.post('/api/plan', json=video).json()
                long_row, short_row, untimed_row = preview['rows']
                self.assertEqual((long_row['sceneSeconds'], long_row['maxSeconds'], long_row['cutAt']), (18, 16, 14))
                self.assertEqual(untimed_row['sceneId'], untimed['id'])
                self.assertIsNone(untimed_row['cutAt'])
                self.assertEqual(preview['count'], 1)
                self.assertEqual((short_row['quote']['amount'], short_row['quote']['unit']), (24, 'credits'))
                submit = client.post('/api/submit', json=video | {'planToken': preview['token'], 'requestId': uid()})
                self.assertEqual(submit.status_code, 200, submit.text)
                jobs = client.get('/api/v1/jobs', params={'projectId': project}).json()['jobs']
                self.assertEqual([job['sceneId'] for job in jobs], [short['id']])
                scene = client.get('/api/v1/projects/' + project).json()['project']['scenes'][0]
                self.assertEqual(scene['seconds'], 18)
                self.assertEqual([cue['text'] for cue in scene['dialogue']['cues']], ['Длинная реплика.', 'Вторая реплика.'])

    def test_remote_token_scope_idempotent_write_and_revocation(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=False))
            with TestClient(app) as studio, TestClient(app) as remote:
                self.assertEqual(remote.get('/api/v1/projects').status_code, 401)
                self.assertEqual(studio.post('/api/session', json={}).status_code, 200)
                credential = studio.post('/api/production-tokens', json={'name': 'Рабочий агент'}).json()
                self.assertNotIn(credential['token'], studio.get('/api/production-tokens').text)
                remote.headers['Authorization'] = 'Bearer ' + credential['token']
                for path in ('/api/assistant/turns', '/api/providers/settings', '/api/production-tokens', '/api/workspace'):
                    self.assertEqual(remote.get(path).status_code, 401)
                self.assertIn('ProductionToken', remote.get('/openapi.json').json()['components']['securitySchemes'])
                payload = dict(name='Первый выпуск', scenes=[dict(name='План', script='— Привет!')])
                headers = {'Idempotency-Key': uid()}
                created = remote.post('/api/v1/projects', json=payload, headers=headers)
                self.assertEqual(created.status_code, 201, created.text)
                self.assertEqual(remote.post('/api/v1/projects', json=payload, headers=headers).json(), created.json())
                self.assertEqual(remote.post('/api/v1/projects', json=payload | {'name': 'Второй выпуск'}, headers=headers).status_code, 409)
                project = created.json()['projectId']
                self.assertEqual(studio.get('/api/workspace').json()['workspace']['projects'][0]['id'], project)
                self.assertEqual(remote.get('/api/v1/projects/' + project).json()['project']['scenes'][0]['script'], '— Привет!')
                still = app.state.store.config.root / 'public/media/s1-a.webp'
                with still.open('rb') as stream:
                    upload = remote.post('/api/v1/media', params={'project': project}, files={'file': ('Кадр.webp', stream, 'image/webp')})
                self.assertEqual(upload.status_code, 200, upload.text)
                asset = upload.json()['media']['assetId']
                listed = remote.get('/api/v1/media', params={'projectId': project}).json()['media']
                self.assertEqual(listed[0]['reference'], 'srv:' + asset)
                self.assertEqual(remote.get('/api/v1/media/' + asset).headers['Content-Type'], 'image/webp')
                self.assertEqual(studio.delete('/api/production-tokens/' + credential['id']).status_code, 200)
                self.assertEqual(remote.get('/api/v1/projects').status_code, 401)

    def test_split_and_trim_preserve_ranges_mixer_and_optimistic_revision(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=False))
            with TestClient(app) as client:
                client.post('/api/session', json={})
                created = client.post('/api/v1/projects', json={
                    'name': 'Монтаж', 'scenes': [{'name': 'Вступление', 'seconds': 8}]}).json()
                project, scene = created['projectId'], created['scenes'][0]['id']
                snapshot = client.get('/api/v1/workspace').json()
                clip = dict(url='/media/s1-a.mp4', poster='/media/s1-a.webp', duration=8, start=2)
                s = snapshot['workspace']['projects'][0]['scenes'][0]
                s.update(source=clip, takes=[dict(clip, id='take-1', model='fixture', duration=6, version=1),
                                             dict(clip, id='take-2', model='fixture', start=1, duration=4, version=2)],
                         takeId='take-1', takeLocked=True, previewTakeId='take-2', transitionEnd=dict(type='fadewhite', frames=12))
                s['mix']['music'].update(url='/media/station.wav', offset=1)
                s['dialogue'] = dict(status='ready', language='ru', edited=True, cues=[dict(
                    start=2, end=6, kind='speech', speaker='on', text='Добрый вечер.')])
                saved = client.put('/api/v1/workspace', json=snapshot)
                self.assertEqual(saved.status_code, 200, saved.text)
                body = dict(projectId=project, sceneId=scene, revision=1, at=4)
                cut = client.post('/api/v1/actions/split_scene', json=body)
                self.assertEqual(cut.status_code, 200, cut.text)
                self.assertEqual(client.post('/api/v1/actions/split_scene', json=body).status_code, 409)
                left, right = client.get('/api/v1/projects/' + project).json()['project']['scenes']
                self.assertEqual((left['source']['start'], right['source']['start']), (2, 6))
                self.assertEqual((right['takes'][0]['start'], right['takes'][0]['duration'], right['takeId']), (5, 3, 'take-1'))
                self.assertEqual((right['mix']['music']['offset'], right['dialogue']['cues'][0]['kind']), (4, 'uncertain'))
                self.assertEqual(right['dialogue']['cues'][0]['text'], 'Добрый вечер.')
                edit = dict(projectId=project, sceneId=right['id'], revision=right['revision'], start=1, end=3)
                trimmed = client.post('/api/v1/actions/trim_scene', json=edit)
                self.assertEqual(trimmed.status_code, 200, trimmed.text)
                right = client.get('/api/v1/projects/' + project).json()['project']['scenes'][1]
                self.assertEqual((right['source']['start'], right['seconds'], right['takeId']), (7, 2, 'take-1'))
                self.assertEqual(right['source']['url'], clip['url'])
                self.assertEqual(right['source']['duration'], 2)
                self.assertEqual([(take['id'], take['start'], take['duration']) for take in right['takes']],
                                 [('take-1', 5.75, 1.5), ('take-2', 3.5, 1)])
                self.assertEqual([take['url'] for take in right['takes']], [clip['url'], clip['url']])
                self.assertEqual((right['takeLocked'], right['previewTakeId']), (True, 'take-2'))
                self.assertEqual(right['transitionIn']['type'], 'cut')
                self.assertEqual(right['transitionEnd'], dict(type='fadewhite', frames=12))
                self.assertEqual(right['mix']['music']['offset'], 4.75)
                self.assertEqual(right['revision'], edit['revision'] + 1)
                self.assertEqual(client.post('/api/v1/actions/trim_scene', json=edit).status_code, 409)

    def test_script_upload_preserves_original_documents_and_rejects_invalid_word(self):
        from server.assistant_files import read_document

        line = 'Вечером Анна возвращается к реке.'
        encoded = line.encode('cp1251')
        docx = io.BytesIO()
        with ZipFile(docx, 'w') as archive:
            archive.writestr('word/document.xml', f'''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
                <w:body><w:p><w:r><w:t>Сцена первая</w:t></w:r></w:p>
                <w:tbl><w:tr><w:tc><w:p><w:r><w:t>{line}</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body>
                </w:document>''')
        samples = {
            'Сценарий.txt': (encoded, line),
            'Сценарий.md': (('# Сцена\n' + line).encode('utf-16'), '# Сцена\n' + line),
            'Сценарий.rtf': (b'{\\rtf1\\ansi\\ansicpg1251 ' + encoded + b'}', line),
            'Сценарий.docx': (docx.getvalue(), 'Сцена первая\n' + line),
        }
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=False, manual_only=False))
            with TestClient(app) as client:
                client.post('/api/session', json={})
                for name, (content, expected) in samples.items():
                    with self.subTest(name=name):
                        response = client.post('/api/media', files={'file': (name, content, 'application/octet-stream')})
                        self.assertEqual(response.status_code, 200, response.text)
                        value = response.json()
                        self.assertEqual(value['characters'], len(expected))
                        self.assertEqual(read_document(app.state.media.path('owner', value['media'])), expected)
                        part = client.post('/api/v1/actions/read_document', json=dict(asset=value['reference'], limit=5)).json()
                        rest = client.post('/api/v1/actions/read_document', json=dict(asset=value['reference'],
                                           offset=part['nextOffset'])).json()
                        self.assertEqual(part['text'] + rest['text'], expected)
                        fetched = client.get('/api/media/' + value['media']['assetId'])
                        self.assertEqual(fetched.content, content)
                        self.assertTrue(fetched.headers['Content-Disposition'].startswith('attachment'))
                invalid = client.post('/api/media', files={'file': ('Сценарий.doc', b'not a Word file', 'application/msword')})
                self.assertEqual(invalid.status_code, 400, invalid.text)


    def test_external_audio_catalog_tracks_enabled_assignments(self):
        from server.model_catalog import ACE_PROVIDER, ACE_STEP

        with tempfile.TemporaryDirectory() as folder, TestClient(create_app(Config(data=Path(folder), worker=False))) as client:
            client.post('/api/session', json={}).raise_for_status()
            query = dict(kind='audio', configuredOnly=True)
            catalog_url = '/api/v1/models'
            empty = client.get(catalog_url, params=query).raise_for_status().json()
            self.assertNotIn('filmMusicModel', empty['defaults'])
            self.assertFalse(empty['rolesReady']['film-music'])
            self.assertEqual(empty['voiceSampleModels'], [])

            client.put('/api/providers/settings', json=dict(falKey='fixture', runwareKey='fixture')).raise_for_status()
            settings_url = '/api/studio/settings'
            revision = client.get(settings_url).json()['revision']
            client.put(settings_url + '/providers/' + ACE_PROVIDER, json=dict(revision=revision, adapter='runpod',
                       label='Runpod ACE', baseUrl='https://api.runpod.ai/v2/fixture-music', key='fixture')).raise_for_status()
            external = client.get(catalog_url, params=query).raise_for_status().json()
            studio = client.get('/api/providers').raise_for_status().json()
            self.assertEqual(external, client.post('/api/v1/actions/list_models', json=query).raise_for_status().json())
            self.assertEqual(set(external['catalog']), {'audio'})
            self.assertTrue(all(m['configured'] for m in external['catalog']['audio']))
            for key in ('speechModel', 'effectsModel', 'musicModel', 'filmMusicModel', 'voiceReferenceModel',
                        'voiceDesignModel', 'voicePresetModel'):
                self.assertEqual(external['defaults'][key], studio['defaults'][key])
            self.assertEqual(external['defaults']['filmMusicModel'], ACE_STEP)
            self.assertEqual(external['rolesReady'], studio['rolesReady'])
            self.assertEqual(external['voiceSampleModels'], studio['voiceSampleModels'])
            self.assertEqual({model['sampleMode'] for model in external['voiceSampleModels']}, {'preset', 'design'})
            revision = client.get(settings_url).json()['revision']
            client.patch(settings_url + '/models/' + ACE_STEP, json=dict(revision=revision, enabled=False)).raise_for_status()
            changed = client.get(catalog_url, params=query).raise_for_status().json()
            self.assertEqual(changed['defaults']['filmMusicModel'], external['defaults']['musicModel'])
            self.assertNotIn(ACE_STEP, {model['id'] for model in changed['catalog']['audio']})

    def test_espeech_audition_can_be_removed_from_the_folder_history(self):
        from server.voice_catalog import RUNPOD_ESPEECH_MODEL, RUNPOD_ESPEECH_PROVIDER
        from server.voice_samples import generate_voice_sample
        from server.voiceover import spoken_words_match
        from server.worker import Context, Worker

        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=False, manual_only=False))
            store, media, vault = app.state.store, app.state.media, app.state.vault
            with TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                settings_url = '/api/studio/settings'
                revision = client.get(settings_url).raise_for_status().json()['revision']
                endpoint = 'https://api.runpod.ai/v2/fixture-espeech'
                client.put(f'{settings_url}/providers/{RUNPOD_ESPEECH_PROVIDER}', json=dict(
                    revision=revision, adapter='runpod', label='E-Speech', baseUrl=endpoint, key='fixture')).raise_for_status()
                folder_id = client.post('/api/v1/folders', json={'name': 'Мини-сериал'}).raise_for_status().json()['folder']['id']
                project = client.post('/api/v1/projects', json=dict(
                    name='Первая серия', folderId=folder_id, scenes=[dict(name='План', seconds=5)])).raise_for_status().json()
                project_id = project['projectId']
                wave = (media.config.root / 'public' / 'media' / 'station.wav').read_bytes()
                recording = client.post('/api/v1/media', files={'file': ('recording.wav', wave, 'audio/wav')}).raise_for_status().json()['reference']
                actor = client.post('/api/v1/actions/save_visual', json=dict(
                    projectId=project_id, kind='Персонаж', name='Нина', voice=dict(language='ru',
                        sample=dict(url=recording, name='Закреплённая запись', text='Постучи.')))).raise_for_status().json()['visual']

                text = 'Постучи\u0301.'
                request = dict(projectId=project_id, visualId=actor['id'], kind='voice-sample',
                               model=RUNPOD_ESPEECH_MODEL, targetLanguage='ru', text=text)
                with patch('server.routes.scene_audio_length', return_value=lambda _: 15.01):
                    invalid = client.post('/api/v1/jobs/plan', json=request)
                    self.assertEqual(invalid.status_code, 400, invalid.text)
                    self.assertIn('от 1 до 15 секунд', invalid.json()['detail'])
                plan = client.post('/api/v1/jobs/plan', json=request).raise_for_status().json()
                self.assertEqual(plan['count'], 1, plan['rows'])
                receipt = client.post('/api/v1/jobs', json=dict(request, planToken=plan['token'], requestId=uid())).raise_for_status().json()
                job_id, = receipt['ids']
                row = store.claim('espeech', lane='voice')
                engine = Providers(store, media, vault)
                context = Context(Worker(store, media, engine, vault), row)

                def respond(method, url, **options):
                    self.assertEqual((method, url), ('POST', endpoint + '/run'))
                    payload = options['json']['input']
                    self.assertEqual((payload['text'], payload['reference_text']), (text, 'Постучи.'))
                    self.assertTrue(base64.b64decode(payload['reference_audio_base64']).startswith(b'RIFF'))
                    return httpx.Response(200, json=dict(id='fixture-audition', status='COMPLETED', output=dict(
                        audio_base64=base64.b64encode(wave).decode(), output_format='wav')))

                with patch.object(engine, 'request', side_effect=respond):
                    store.finish(job_id, 'espeech', generate_voice_sample(row, context, engine))
                self.assertTrue(spoken_words_match('Постуч+и.', 'Постучи.', 'ru'))
                job_path = f'/api/v1/jobs/{job_id}'
                job = client.get(job_path).raise_for_status().json()
                self.assertEqual(job['voiceSampleTarget']['source'], 'reference')
                trial_url = job['output']

                def folder_actor():
                    workspace = client.get('/api/workspace').raise_for_status().json()['workspace']
                    return workspace['projectFolders'][0]['content']['visuals'][0]

                self.assertEqual([trial['id'] for trial in folder_actor()['voiceTrials']], [job_id])
                delete_url = '/api/v1/actions/delete_voice_sample'
                target = dict(projectId=project_id, visualId=actor['id'], trialId=job_id)
                self.assertEqual(client.post(delete_url, json=dict(target, previous=recording)).status_code, 409)
                client.post(delete_url, json=dict(target, previous=trial_url)).raise_for_status()
                job = client.get(job_path).raise_for_status().json()
                self.assertTrue(job['audioVersionDeletedAt'])
                self.assertIsNone(job.get('output'))
                for _ in range(2):
                    remaining = folder_actor()
                    self.assertFalse(remaining.get('voiceTrials'))
                    self.assertEqual(remaining['voice']['sample']['url'], recording)
                client.get('/api/v1/media/' + trial_url.removeprefix('srv:')).raise_for_status()

    def test_public_plan_examples_match_named_actions_and_queue_contract(self):
        from server.production_api import ActionCatalog, GenerationPlan, JobPage, JobReceipt, ModelCatalog, PublicJob

        with tempfile.TemporaryDirectory() as folder, TestClient(create_app(Config(data=Path(folder), worker=False))) as client:
            client.post('/api/session', json={}).raise_for_status()
            client.put('/api/providers/settings', json=dict(falKey='fixture', runwareKey='fixture')).raise_for_status()
            prefix = '/api/v1'
            for connection in ('runpod', 'runpod-flux3', 'runpod-qwen3-voicedesign', 'runpod-espeech', 'runpod-ace-step'):
                revision = client.get('/api/studio/settings').raise_for_status().json()['revision']
                client.put('/api/studio/settings/providers/' + connection, json=dict(revision=revision, adapter='runpod',
                           label=connection, baseUrl='https://api.runpod.ai/v2/' + connection, key='fixture')).raise_for_status()
            created = client.post(prefix + '/projects', json=dict(name='Фильм', scenes=[dict(name='Утро', seconds=6,
                script='Нина говорит: «Я здесь».', dialogue=dict(language='ru', cues=[
                    dict(start=0, end=1, text='Я здесь.', character='Нина')]))])).raise_for_status().json()
            project_id, scene_id = created['projectId'], created['scenes'][0]['id']
            track = upload_test_mp3(client, folder)['reference']
            actor = client.post(prefix + '/actions/save_visual', json=dict(projectId=project_id, name='Нина',
                kind='Персонаж', voice=dict(language='ru', preset='Russian_BrightHeroine',
                sample=dict(url=track, name='Реплика', text='Я здесь.')))).raise_for_status().json()['visual']
            client.post(prefix + '/actions/set_keyframe', json=dict(projectId=project_id, sceneId=scene_id,
                        revision=created['scenes'][0]['revision'], slot='first', image='/media/s1-a.webp', chosen=True)).raise_for_status()
            snapshot = client.get('/api/workspace').raise_for_status().json()
            scene = next(p for p in snapshot['workspace']['projects'] if p['id'] == project_id)['scenes'][0]
            scene['mix']['voice']['url'] = track
            scene['voiceover'] = dict(track=track, target='ru', seconds=4, lines=[dict(text='Я здесь.', original='Я здесь.',
                character=actor['id'], start=0, end=1, duration=1, language='ru', voice='Russian_BrightHeroine', emotion='neutral', url=track)])
            saved = client.put('/api/workspace', json=snapshot)
            self.assertEqual(saved.status_code, 200, saved.text)
            client.headers['Authorization'] = 'Bearer ' + client.post('/api/production-tokens',
                json={'name': 'Проверка примеров'}).raise_for_status().json()['token']
            client.cookies.clear()

            spec = client.get('/openapi.json').raise_for_status().json()
            for path, method, code, schema in [('/actions', 'get', '200', ActionCatalog), ('/models', 'get', '200', ModelCatalog),
                    ('/jobs/plan', 'post', '200', GenerationPlan), ('/jobs', 'post', '202', JobReceipt),
                    ('/jobs', 'get', '200', JobPage), ('/jobs/{job_id}', 'get', '200', PublicJob)]:
                response = spec['paths'][prefix + path][method]['responses'][code]['content']['application/json']
                self.assertEqual(response['schema']['$ref'], '#/components/schemas/' + schema.__name__)
            actions = ActionCatalog.model_validate(client.get(prefix + '/actions').raise_for_status().json())
            models_route = spec['paths'][prefix + '/models']['get']
            query_fields = {field['name']: field for field in models_route['parameters']}
            model_action = next(action for action in actions.actions if action.name == 'list_models')
            for name, field in model_action.parameters['properties'].items():
                self.assertEqual(query_fields[name]['description'], field['description'])
            for path, method in (('/api/studio/settings', 'get'), ('/api/studio/settings/assignments', 'put')):
                schema = spec['paths'][path][method]['responses']['200']['content']['application/json']['schema']
                self.assertEqual(schema['$ref'], '#/components/schemas/StudioSettingsView')
            plan_action = next(action for action in actions.actions if action.name == 'plan_generation')
            for field in ('continuityMotion', 'speechSource', 'effectsModel', 'musicModel', 'effectSteps', 'voicePitch', 'bpm'):
                parameter = {key: value for key, value in plan_action.parameters['properties'][field].items() if value is not None}
                self.assertEqual(parameter, spec['components']['schemas']['JobInput']['properties'][field])
            catalog = ModelCatalog.model_validate(client.get(prefix + '/models').raise_for_status().json())
            expected = {'frame': (None, None), 'video': (None, None), 'batchPrompts': (None, None),
                        'mounted': ('voice', 'voice'), 'dialogue': ('voice', 'voice'),
                        'effects': ('ambience', 'effects'), 'voiceSample': ('voice-sample', None), 'voicePreset': ('voice-sample', None),
                        'voiceReference': ('voice-sample', None), 'storyMusic': ('music', 'effects'),
                        'filmMusic': ('film-music', 'music')}
            examples = spec['paths'][prefix + '/jobs/plan']['post']['requestBody']['content']['application/json']['examples']
            self.assertEqual(set(examples), set(expected))
            requests = {}
            for key, example in examples.items():
                with self.subTest(example=key):
                    ids = {'project-id': project_id, 'scene-id': scene_id, 'character-id': actor['id']}
                    body = {field: ids.get(value, value) for field, value in example['value'].items()}
                    result = client.post(prefix + '/jobs/plan', json=body).raise_for_status().json()
                    self.assertEqual(client.post(prefix + '/actions/plan_generation', json=body).raise_for_status().json(), result)
                    plan = GenerationPlan.model_validate(result)
                    self.assertEqual(plan.count, 1, result['rows'])
                    row, = plan.rows
                    self.assertEqual((row.stage, row.audioLane), expected[key])
                    self.assertTrue(row.modelId)
                    self.assertEqual(row.provider, 'runware' if key == 'effects' else 'runpod')
                    self.assertTrue(row.providerId)
                    if key in ('frame', 'video', 'batchPrompts'):
                        self.assertTrue(row.promptPreview)
                    if key == 'video':
                        self.assertEqual((plan.video.modelId, plan.video.inputMode, row.speechDelivery),
                                         (catalog.defaults.videoModel, 'reference', 'reference'))
                    if key == 'frame':
                        self.assertEqual(row.modelId, catalog.defaults.imageModel)
                    if key == 'voicePreset':
                        self.assertEqual(row.modelId, catalog.defaults.voicePresetModel)
                    if key == 'voiceReference':
                        self.assertEqual(row.modelId, catalog.defaults.russianVoiceReferenceModel)
                    if key == 'voiceSample':
                        self.assertEqual(row.modelId, catalog.defaults.voiceDesignModel)
                    if key == 'storyMusic':
                        self.assertEqual(row.modelId, body['musicModel'])
                        self.assertTrue(next(item for item in catalog.catalog['audio'] if item.id == row.modelId).storyMusic)
                    if key == 'filmMusic':
                        self.assertEqual(row.modelId, catalog.defaults.filmMusicModel)
                    requests[key] = dict(body, planToken=plan.token, requestId=uid())

            body = requests['filmMusic']
            submitted = client.post(prefix + '/jobs', json=body)
            self.assertEqual(submitted.status_code, 202, submitted.text)
            receipt = JobReceipt.model_validate(submitted.json())
            self.assertEqual(client.post(prefix + '/jobs', json=body).raise_for_status().json(), submitted.json())
            job_id, = receipt.ids
            job = PublicJob.model_validate(client.get(prefix + '/jobs/' + job_id).raise_for_status().json())
            page = JobPage.model_validate(client.get(prefix + '/jobs', params=dict(projectId=project_id)).raise_for_status().json())
            self.assertEqual(page.jobs, [job])
            self.assertEqual((job.audioLane, job.status), ('music', 'queued'))

    def test_route_timing_job_fields_are_optional_and_described_in_openapi(self):
        from server.production_api import PublicJob

        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=False))
            with TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                job = dict(id=uid(), kind='video', status='done')
                store = app.state.store
                with store.transaction() as db:
                    db.execute('INSERT INTO jobs(id,owner,state,document,created) VALUES(?,?,?,?,?)',
                               (job['id'], 'owner', job['status'], json.dumps(job), 1))

                url = '/api/v1/jobs/' + job['id']
                timings = dict(rawMedia='srv:' + uid(), providerDurationMs=5000,
                               routeTiming=[dict(source=1.5, before=1.25, after=1.5)],
                               routeScaleTiming=[dict(start=2., end=3., points=[dict(at=2.75, fromTime=2.5)],
                                                      errorBefore=.21, fitError=.07)])
                self.assertTrue(timings.keys().isdisjoint(client.get(url).raise_for_status().json()))
                store.patch_job(job['id'], timings)
                saved = client.get(url).raise_for_status().json()
                self.assertEqual(PublicJob.model_validate(saved).model_dump(include=set(timings)), timings)
                self.assertEqual(client.get('/api/v1/jobs').raise_for_status().json()['jobs'], [saved])

                schemas = client.get('/openapi.json').raise_for_status().json()['components']['schemas']
                properties = schemas['PublicJob']['properties']
                self.assertLessEqual(timings.keys(), properties.keys())
                for field, schema in (('routeTiming', 'RouteTurnTiming'), ('routeScaleTiming', 'RouteScaleTiming')):
                    self.assertIn(dict(type='array', items={'$ref': '#/components/schemas/' + schema}),
                                  properties[field]['anyOf'])

    def test_versioned_audio_contract_for_external_agent(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=False, manual_only=False))
            with TestClient(app) as studio, TestClient(app) as agent:
                studio.post('/api/session', json={}).raise_for_status()
                studio.put('/api/providers/settings', json={'falKey': 'fixture', 'runwareKey': 'fixture-runware'}).raise_for_status()
                agent.headers['Authorization'] = 'Bearer ' + studio.post(
                    '/api/production-tokens', json={'name': 'Проверка звука'}).json()['token']
                prefix = '/api/v1'
                paths = agent.get('/openapi.json').json()['paths']
                for path, groups in [
                    ('/projects/{project_id}/audio', {'', 'voice', 'effects', 'model', 'music'}),
                    ('/projects/{project_id}/scenes/{scene_id}/audio', {'', 'voice', 'effects', 'model', 'music', 'scene'}),
                ]:
                    endpoint = paths[prefix + path]['get']
                    self.assertEqual(set(endpoint['responses']['200']['content']), {'audio/mp4'})
                    group = next(p for p in endpoint['parameters'] if p['name'] == 'group')
                    self.assertEqual(set(group['schema']['enum']), groups)

                created = agent.post(prefix + '/projects', json={'name': 'Фильм', 'scenes': [
                    {'name': 'На пристани', 'seconds': 5, 'script': 'Sound: a steady river and the boat engine.'},
                    {'name': 'У борта', 'seconds': 4, 'script': 'Лида — Подожди меня.',
                     'dialogue': {'language': 'ru', 'cues': [{'start': .5, 'end': 2.5, 'text': 'Подожди меня.'}]}},
                ]})
                self.assertEqual(created.status_code, 201, created.text)
                project = created.json()['project']
                self.assertTrue(project['autoSoundtrack'])
                self.assertEqual(project['workMode'], 'photo-audio-prompt')
                self.assertEqual(agent.get(prefix + '/jobs', params={'projectId': project['id']}).json()['jobs'], [])
                common = dict(kind='voiceover', operation='batch', projectId=project['id'])
                for flags, lanes in [
                    ({'speech': True, 'ambience': False, 'music': False}, {'voice'}),
                    ({'speech': False, 'ambience': True, 'music': True}, {'effects'}),
                    ({}, {'voice', 'effects'}),
                ]:
                    preview = agent.post(prefix + '/jobs/plan', json=common | flags)
                    preview.raise_for_status()
                    plan = preview.json()
                    self.assertEqual(plan['count'], len(lanes))
                    self.assertEqual({r['audioLane'] for r in plan['rows'] if not r['reason']}, lanes)

                submitted = agent.post(prefix + '/jobs', json=common | dict(planToken=plan['token'], requestId=uid()))
                self.assertEqual(submitted.status_code, 202, submitted.text)
                jobs = agent.get(prefix + '/jobs', params={'projectId': project['id']}).json()['jobs']
                self.assertEqual({(j['kind'], j['audioLane']) for j in jobs}, {('voiceover', 'voice'), ('audio', 'effects')})
                self.assertEqual(set(submitted.json()['ids']), {j['id'] for j in jobs})
                self.assertTrue(all(j['timelineScenes'] for j in jobs))
                voice_id = next(j['id'] for j in jobs if j['audioLane'] == 'voice')
                speech = app.state.store.job(voice_id)['value']['inferenceProfiles']['speech']
                self.assertEqual((speech['providerId'], speech['nativeId']), ('runware', RUNWARE_SPEECH_MODEL))
                played = agent.get(prefix + '/projects/' + project['id'] + '/audio', params={'group': 'effects'})
                self.assertEqual(played.status_code, 200, played.text)
                self.assertEqual(played.headers['content-type'], 'audio/mp4')


    def test_agent_can_create_a_project_with_an_uploaded_mp3(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=False, manual_only=False))
            with TestClient(app) as studio, TestClient(app) as agent:
                studio.post('/api/session', json={}).raise_for_status()
                studio.put('/api/providers/settings', json={'falKey': 'fixture'}).raise_for_status()
                agent.headers['Authorization'] = 'Bearer ' + studio.post(
                    '/api/production-tokens', json={'name': 'Проверка музыки'}).raise_for_status().json()['token']
                uploaded = upload_test_mp3(agent, folder)
                picture = io.BytesIO()
                Image.new('RGB', (4, 4), 'navy').save(picture, format='PNG')
                image = agent.post('/api/v1/media', files={'file': ('Кадр.png', picture.getvalue(), 'image/png')}).raise_for_status().json()
                draft = dict(name='Фильм с музыкой', scenes=[dict(name='Терраса', seconds=4,
                    script='Sound: the assigned music continues, with wind behind it.')])
                invalid = agent.post('/api/v1/projects', json=draft | {'musicBed': {'url': image['reference']}})
                self.assertEqual(invalid.status_code, 422, invalid.text)
                self.assertEqual(agent.get('/api/v1/projects').json()['projects'], [])

                created = agent.post('/api/v1/projects', json=draft | {'musicBed': {'url': uploaded['reference'], 'duration': 90}})
                self.assertEqual(created.status_code, 201, created.text)
                project = created.json()['project']
                bed = project['musicBed']
                self.assertEqual(bed, dict(url=uploaded['reference'], duration=uploaded['durationMs'] / 1000,
                                         name='Музыка.mp3', gain=.35, fadeIn=.4, fadeOut=.6))
                self.assertEqual(project['workMode'], 'photo-audio-prompt')
                self.assertEqual(agent.get('/api/v1/jobs', params={'projectId': project['id']}).json()['jobs'], [])
                body = dict(projectId=project['id'], kind='voiceover', operation='batch')
                before = agent.post('/api/v1/jobs/plan', json=body).raise_for_status().json()
                self.assertEqual({row['stage'] for row in before['rows'] if not row['reason']}, {'ambience'})

                edit = dict(projectId=project['id'], updatedAt=project['updatedAt'])
                rejected = agent.post('/api/v1/actions/update_project', json=edit | {'musicBed': {'url': image['reference']}})
                self.assertEqual(rejected.status_code, 422, rejected.text)
                detached = agent.post('/api/v1/actions/update_project', json=edit | {'musicBed': None}).raise_for_status().json()
                self.assertNotIn('musicBed', detached['project'])
                after = agent.post('/api/v1/jobs/plan', json=body).raise_for_status().json()
                self.assertEqual({row['stage'] for row in after['rows'] if not row['reason']}, {'ambience', 'music'})


class AssistantTest(unittest.TestCase):
    def until(self, client, predicate, *, dialog_id=None):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            params = {'dialogId': dialog_id} if dialog_id else None
            turns = client.get('/api/assistant/turns', params=params).json()['turns']
            if turns and predicate(turns[-1]):
                return turns[-1]
            time.sleep(.10)
        self.fail('Assistant did not reach the expected state.')

    def test_project_wizard_reuses_folder_variants_and_recordings(self):
        import array
        import wave

        from server.voiceover import speech_inputs

        with tempfile.TemporaryDirectory() as path:
            folder = Path(path)
            app = create_app(Config(data=folder, worker=True, manual_only=False))
            store = app.state.store
            claim = store.claim

            def respond(_, method, url, **kwargs):
                self.assertEqual(url, 'https://api.openai.com/v1/responses')
                inputs = kwargs['json']['input']
                results = [json.loads(item['output']) for item in inputs if item.get('type') == 'function_call_output']
                if not results:
                    return enqueue_calls(('list_folder_library', {'folderId': folder_id}))
                if len(results) == 1:
                    library = results[0]
                    actor, = library['visuals']
                    self.assertEqual(actor['name'], 'Милана')
                    self.assertEqual(actor['looks'][0]['uses'][0]['scene'], 'Сегодня')
                    self.assertEqual(actor['looks'][1]['context'], '2055 год, поздний возраст')
                    self.assertIn(library['sounds'][0]['id'], {ambience_id})
                    episode = dict(folderId=folder_id, name='Серия 2', intent=dict(story='Возвращение через тридцать лет'), scenes=[
                        dict(name='Сегодня', seconds=4, script='Милана входит.',
                             direction=dict(costumes={'milana': 'Льняная рубашка'}),
                             bindings=[dict(assetKey='milana', lookKey='now')],
                             soundBindings=[dict(soundKey='cafe', at=.75)]),
                        dict(name='В будущем', seconds=4, script='Милана: «Я вернулась».',
                             dialogue=dict(language='ru', cues=[dict(start=.5, end=2, character='milana', text='Я вернулась')]),
                             bindings=[dict(assetKey='milana', lookKey='future')],
                             soundBindings=[dict(soundKey='door')]),
                    ], assets=[dict(key='milana', name='Милана', kind='Персонаж', assetId=actor['id'], looks=[
                        dict(key='now', lookId=actor['looks'][0]['id']), dict(key='future', lookId=actor['looks'][1]['id'])])],
                        sounds=[dict(key='cafe', soundId=ambience_id),
                                dict(key='door', name='Старая дверь', role='effect', description='One wooden door creak.',
                                     context='Дом Миланы в 2055 году')])
                    return enqueue_calls(('stage_project_wizard', {'projects': [episode]}))
                self.assertNotIn('error', results[-1], results)
                return answer('Серия подготовлена.')

            with (
                patch.object(store, 'claim', side_effect=lambda lease, **opts: claim(lease, **opts) if opts.get('assistant') else None),
                patch.object(Providers, 'request', respond),
                TestClient(app) as client,
            ):
                client.post('/api/session', json={}).raise_for_status()
                client.put('/api/providers/settings', json={'openaiKey': 'fixture', 'falKey': 'fixture'}).raise_for_status()
                folder_id = client.post('/api/v1/folders', json={'name': 'Приключения Софи'}).raise_for_status().json()['folder']['id']
                first = client.post('/api/v1/projects', json=dict(folderId=folder_id, name='Серия 1',
                                    scenes=[dict(name='Сегодня', seconds=4)])).raise_for_status().json()
                first_id = first['projectId']
                image = io.BytesIO()
                Image.new('RGB', (30, 30), '#a3bacc').save(image, 'PNG')
                photo = client.post('/api/media', files={'file': ('Милана.png', image.getvalue(), 'image/png')}).raise_for_status().json()['reference']
                young = client.post('/api/v1/actions/save_visual', json=dict(projectId=first_id, kind='Персонаж',
                    name='Милана', lookName='Молодая', image=photo, lookContext='Современная линия',
                    voice=dict(language='ru', preset='Russian_BrightHeroine'))).raise_for_status().json()['visual']
                older = client.post('/api/v1/actions/save_visual', json=dict(projectId=first_id, visualId=young['id'],
                    lookName='Пенсионерка', image=photo, lookContext='2055 год, поздний возраст',
                    lookVoice=dict(language='ru', preset='Russian_AmbitiousWoman'))).raise_for_status().json()['visual']
                scene, = first['scenes']
                client.post('/api/v1/actions/bind_visual', json=dict(projectId=first_id, sceneId=scene['id'],
                    revision=scene['revision'], visualId=young['id'], lookId=young['looks'][0]['id'])).raise_for_status()
                audio = folder / 'terrace.wav'
                ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=280:duration=2', audio])
                recording = client.post('/api/media', files={'file': ('Терраса.wav', audio.read_bytes(), 'audio/wav')}).raise_for_status().json()['reference']
                snapshot = client.get('/api/workspace').raise_for_status().json()
                ambience_id = uid()
                snapshot['workspace']['projectFolders'][0]['content']['sounds'].append(
                    dict(id=ambience_id, name='Терраса', role='ambience', url=recording))
                client.put('/api/workspace', json=snapshot).raise_for_status()

                turn = client.post('/api/assistant/turns', json=dict(requestId=uid(),
                    projectWizard=dict(script='Милана сегодня и в будущем.', folderId=folder_id))).raise_for_status().json()
                result = self.until(client, lambda item: item['status'] in ('done', 'error'), dialog_id=turn['dialogId'])
                self.assertEqual(result['status'], 'done', result)
                second_id = result['projects'][0]['id']
                second = client.get(f'/api/v1/projects/{second_id}').raise_for_status().json()['project']
                milana, = second['visuals']
                self.assertEqual([s['bindings'][milana['id']] for s in second['scenes']],
                                 [look['id'] for look in older['looks']])
                scene, future = second['scenes']
                self.assertEqual(second['intent']['story'], 'Возвращение через тридцать лет')
                self.assertEqual(scene['direction']['costumes'], {milana['id']: 'Льняная рубашка'})
                self.assertEqual(scene['folderSounds'][0]['url'], recording)
                self.assertEqual(speech_inputs(second, future)['actors'][0]['voice']['preset'], 'Russian_AmbitiousWoman')
                job, = result['jobIds']
                self.assertEqual(store.job(job)['value']['folderSoundTarget']['soundId'], future['soundBindings'][0]['soundId'])
                from server.studio import ref
                queued = claim('folder-sound-test')
                self.assertEqual(queued['id'], job)
                store.finish(job, queued['lease'], {'sound': {'media': ref(recording), 'durationMs': 2000}})
                future = client.get(f'/api/v1/projects/{second_id}').raise_for_status().json()['project']['scenes'][1]
                self.assertEqual(future['folderSounds'][0]['url'], recording)
                sound = client.post('/api/v1/jobs/plan', json=dict(kind='audio', operation='folder-sound', projectId=second_id,
                                    soundId=future['soundBindings'][0]['soundId']))
                self.assertEqual((sound.status_code, sound.json()['detail']), (409, 'Запись уже есть в библиотеке папки.'))
                retry = client.post(f'/api/project-wizard/{second_id}/prepare', json={'requestId': uid()}).raise_for_status().json()
                self.assertEqual(retry['ids'], [])
                with store.connect() as db:
                    saved = json.loads(db.execute("SELECT document FROM workspaces WHERE owner='owner'").fetchone()[0])
                self.assertTrue(all('looks' not in v for p in saved['projects'] for v in p['visuals']))
                self.assertEqual(len(saved['projectFolders'][0]['content']['visuals']), 1)
                self.assertNotIn('folderSounds', saved['projects'][1]['scenes'][0])

                preview = app.state.media.preview_audio('owner', second, scene, 'result', None, lane='effects')
                wav = folder / 'preview.wav'
                ffmpeg(['-i', preview, '-ar', 8000, '-ac', 1, wav])
                with wave.open(str(wav)) as clip:
                    start = array.array('h', clip.readframes(3000))
                    clip.setpos(8000)
                    middle = array.array('h', clip.readframes(3000))
                self.assertLess(max(map(abs, start)), 25)
                self.assertGreater(max(map(abs, middle)), 200)
                library_snapshot = client.get('/api/workspace').raise_for_status().json()
                library = next(f for f in library_snapshot['workspace']['projectFolders'] if f['id'] == folder_id)
                new_sound = dict(id=uid(), name='Ветер', role='ambience', description='Ветер в ветвях', seconds=3)
                library['content']['sounds'].append(new_sound)
                client.put('/api/workspace', json=library_snapshot).raise_for_status()
                ready = client.post('/api/v1/jobs/plan', json=dict(projectId=first_id, kind='audio', operation='folder-sound',
                                    soundId=new_sound['id'])).raise_for_status().json()
                self.assertEqual(ready['count'], 1)
                variant = dict(projectId=first_id, visualId=older['id'], lookId=older['looks'][1]['id'])
                inherited = client.post('/api/v1/actions/save_visual', json=dict(variant, lookVoice=None)).raise_for_status().json()['visual']
                self.assertNotIn('voice', inherited['looks'][1])
                self.assertEqual(inherited['voice']['preset'], 'Russian_BrightHeroine')

    def test_assistant_uses_the_view_and_card_from_the_latest_message(self):
        waiting, release = Event(), Event()
        turns_path = '/api/assistant/turns'

        def respond(_, method, url, **kwargs):
            items = kwargs['json']['input']
            results = [json.loads(item['output']) for item in items if item.get('type') == 'function_call_output']
            if any(result.get('visual') for result in results):
                return answer('Описание ракурса обновлено.')
            source = next(item['content'] for item in reversed(items) if item.get('role') == 'user')
            context = json.loads(source.partition('\n\n')[0].removeprefix('Studio context: '))
            self.assertEqual(context['currentProjectId'], project_id)
            current = context['viewContext']
            if current == first_view:
                waiting.set()
                if not release.wait(5):
                    raise RuntimeError('The follow-up was not received.')
            else:
                self.assertEqual(current, second_view)
                self.assertTrue(any(result.get('interruptedByUser') for result in results))
            card = current['card']
            return enqueue_calls(('save_visual', dict(projectId=project_id, visualId=card['visualId'], lookId=card['id'],
                                                       description='Уточнённое описание.')))

        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=True, manual_only=False))
            with patch.object(Providers, 'request', respond), TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                client.put('/api/providers/settings', json={'openaiKey': 'fixture'}).raise_for_status()
                project_id = client.post('/api/v1/projects', json={'name': 'Сцена у вокзала'}).raise_for_status().json()['projectId']
                cards = []
                for name in ('Лида', 'София'):
                    actor = client.post('/api/v1/actions/save_visual', json=dict(projectId=project_id, kind='Персонаж',
                        name=name, lookName='Вечерний образ', image='/media/s1-a.webp', description='Исходное описание.')).raise_for_status().json()['visual']
                    cards.append(dict(kind='look', id=actor['looks'][0]['id'], visualId=actor['id'], title=f'{name} · Вечерний образ'))
                page = dict(kind='wizard', title='Мастер контента')
                first_view, second_view = [dict(page=page, card=card) for card in cards]
                body = dict(requestId=uid(), projectId=project_id, viewContext=first_view, message='Уточни описание этого ракурса.')
                accepted = client.post(turns_path, json=body).raise_for_status().json()
                try:
                    self.assertTrue(waiting.wait(4))
                    self.assertEqual(accepted['viewContext'], first_view)
                    self.assertEqual(client.post(turns_path, json=body | {'viewContext': second_view}).status_code, 409)
                    wrong_parent = dict(page=page, card=cards[1] | {'visualId': cards[0]['visualId']})
                    self.assertEqual(client.post(turns_path, json=body | {'requestId': uid(), 'viewContext': wrong_parent}).status_code, 409)
                    continuation = dict(body, requestId=uid(), dialogId=accepted['dialogId'], viewContext=second_view,
                                        message='Уточни описание выбранного сейчас ракурса.')
                    amended = client.post(turns_path, json=continuation).raise_for_status().json()
                    self.assertEqual(amended['followups'][0]['viewContext'], second_view)
                finally:
                    release.set()
                finished = self.until(client, lambda item: item['status'] in ('done', 'error'), dialog_id=accepted['dialogId'])
                self.assertEqual(finished['status'], 'done', finished)
                saved = client.post('/api/v1/actions/get_project', json={'projectId': project_id}).raise_for_status().json()['project']
                self.assertEqual([actor['looks'][0]['description'] for actor in saved['visuals']],
                                 ['Исходное описание.', 'Уточнённое описание.'])

    def test_assistant_creates_portrait_project_and_sends_selected_video_contract(self):
        from server.providers import RUNWARE
        from server.worker import Context, Worker

        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=True, manual_only=False))
            store, media, vault = app.state.store, app.state.media, app.state.vault
            claim = store.claim
            model = 'bytedance:seedance@2.0-fast-refs'
            video_plan = dict(workMode='photo-audio-prompt', modelId=model, inputMode='reference',
                              aspectRatio='9:16', resolution='480p')
            draft = dict(name='Вертикальный выпуск', aspectRatio='9:16', resolution='480p', videoModel=model,
                         autoSoundtrack=False, scenes=[dict(name='У пристани', script='Лида оглядывается.', seconds=5,
                             dialogue=dict(language='ru', cues=[dict(start=.5, end=2, text='Подожди.')]))])
            recording = Path(folder) / 'voice.wav'
            ffmpeg(['-f', 'lavfi', '-i', 'sine=duration=3:sample_rate=48000', recording])
            speech = None
            sent = []

            def claim_assistant(lease, **options):
                return claim(lease, **options) if options.get('assistant') else None

            def respond(_, method, url, **options):
                self.assertEqual(method, 'POST')
                if url == RUNWARE:
                    item, = options['json']
                    if item['taskType'] == 'mediaStorage':
                        self.assertTrue(item['media'].startswith('data:audio/wav;base64,'))
                        return httpx.Response(200, json={'data': [dict(taskUUID=item['taskUUID'], mediaUUID='voice-upload')]})
                    self.assertEqual(item['taskType'], 'videoInference')
                    sent.append(item)
                    return httpx.Response(200, json={'data': [dict(taskUUID=item['taskUUID'])]})
                self.assertEqual(url, 'https://api.openai.com/v1/responses')
                payload = options['json']
                outputs = [json.loads(item['output']) for item in payload['input'] if item.get('type') == 'function_call_output']
                match len(outputs):
                    case 0:
                        self.assertIn('Set aspectRatio to 9:16 in create_project', payload['instructions'])
                        tool = next(tool for tool in payload['tools'] if tool['name'] == 'create_project')
                        self.assertIn('vertical', tool['parameters']['properties']['aspectRatio']['description'])
                        return enqueue_calls(('list_models', dict(kind='video', configuredOnly=True)))
                    case 1:
                        selected = next(item for item in outputs[-1]['catalog']['video'] if item['id'] == model)
                        self.assertIn(video_plan['workMode'], selected['workModes'])
                        self.assertIn('480p', selected['resolutions'])
                        return enqueue_calls(('create_project', draft))
                    case 2:
                        created = outputs[-1]
                        self.assertEqual((created['project']['aspectRatio'], created['project']['videoModel']), ('9:16', model))
                        scene, = created['scenes']
                        return enqueue_calls(('set_keyframe', dict(projectId=created['projectId'], sceneId=scene['id'],
                            revision=scene['revision'], slot='first', image='/media/s1-a.webp', chosen=True)))
                    case 3:
                        scene, = outputs[-1]['scenes']
                        return enqueue_calls(('update_scene', dict(projectId=outputs[-1]['projectId'], sceneId=scene['id'],
                            revision=scene['revision'], mix={'voice': {'url': speech}})))
                    case 4:
                        scene, = outputs[-1]['scenes']
                        return enqueue_calls(('plan_generation', dict(projectId=outputs[-1]['projectId'], sceneId=scene['id'],
                            kind='video', alternatives=False)))
                    case 5:
                        self.assertEqual(outputs[-1]['video'], video_plan)
                        self.assertEqual(outputs[-1]['count'], 1, outputs[-1])
                        plan = next(item for item in reversed(payload['input']) if item.get('name') == 'plan_generation')
                        return enqueue_calls(('submit_jobs', json.loads(plan['arguments']) | {'planToken': outputs[-1]['token']}))
                    case 6:
                        self.assertEqual(len(outputs[-1]['ids']), 1)
                        return answer('Вертикальный выпуск создан, видеозадание в очереди.')
                raise AssertionError('Unexpected assistant request')

            with patch.object(store, 'claim', side_effect=claim_assistant), \
                 patch.object(Providers, 'request', respond), TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                vault.save('owner', {'openaiKey': 'fixture-chat', 'runwareKey': 'fixture-video'})
                uploaded = client.post('/api/v1/media', files={'file': ('Речь.wav', recording.read_bytes(), 'audio/wav')})
                speech = uploaded.raise_for_status().json()['reference']
                client.post('/api/assistant/turns', json={'message': 'Создай проект 9:16 с Seedance 2.0 Fast в 480p. '
                    'Возьми готовую речь из библиотеки и поставь видеозадание.', 'requestId': uid()}).raise_for_status()
                turn = self.until(client, lambda row: row['status'] in ('done', 'error'))
                self.assertEqual(turn['status'], 'done', turn)
                job_id, = turn['jobIds']
                row = claim('portrait-fixture')
                self.assertEqual(row['id'], job_id)
                self.assertEqual(row['value']['request']['referenceAudio']['endMs'], 3000)
                provider = Providers(store, media, vault)
                context = Context(Worker(store, media, provider, vault), row)
                with patch.object(provider, 'poll', return_value={}):
                    provider.generate(row, context)
                body, = sent
                self.assertEqual((body['model'], body['width'], body['height'], body['duration']),
                                 ('bytedance:seedance@2.0-fast', 496, 864, 5))
                self.assertNotIn('resolution', body)
                self.assertEqual(set(body['inputs']), {'referenceImages', 'referenceAudios'})
                self.assertEqual(body['inputs']['referenceAudios'], ['voice-upload'])
                self.assertIn('Лида оглядывается.', body['positivePrompt'])
                uri, = body['inputs']['referenceImages']
                with Image.open(io.BytesIO(base64.b64decode(uri.partition(',')[2]))) as image:
                    self.assertEqual(image.width * 16, image.height * 9)

    def test_assistant_keeps_the_default_audio_mode_and_queues_the_missing_lane(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=True, manual_only=False))
            claim = app.state.store.claim
            scenes = [
                dict(name='Танец', script='Sound: live music runs across the cut.', seconds=5),
                dict(name='Реплика', script='Лида — Подожди. Sound: the same tune under the line.', seconds=4,
                     dialogue=dict(language='ru', cues=[dict(start=.4, end=2, text='Подожди.')])),
            ]
            draft = dict(name='Серия с двумя дорожками', scenes=scenes)
            interaction = []

            def claim_assistant(lease, **options):
                return claim(lease, **options) if options.get('assistant') else None

            def respond(_, method, url, **kwargs):
                self.assertEqual(url, 'https://api.openai.com/v1/responses')
                payload = kwargs['json']
                instructions = payload['instructions'].split('Current script-to-video model limits\n', 1)[1]
                defaults = json.loads(instructions)
                self.assertEqual((defaults['workMode'], defaults['inputMode']), ('photo-audio-prompt', 'reference'))
                outputs = [json.loads(item['output']) for item in payload['input'] if item.get('type') == 'function_call_output']
                interaction.append(payload)
                match len(interaction):
                    case 1:
                        return enqueue_calls(('create_project', draft | {'videoModel': 'viduq3-turbo'}))
                    case 2:
                        self.assertEqual(outputs[-1]['status'], 422)
                        return enqueue_calls(('create_project', draft))
                    case 3:
                        self.assertTrue(outputs[-1]['project']['autoSoundtrack'])
                        self.assertEqual(outputs[-1]['project']['workMode'], 'photo-audio-prompt')
                        return enqueue_calls(('submit_jobs', dict(kind='voiceover', operation='batch',
                            projectId=outputs[-1]['projectId'], speech=True, ambience=False, music=False)))
                    case 4:
                        self.assertEqual(outputs[-1]['count'], 1)
                        return answer('Сюжет разбит на сцены.')
                raise AssertionError('Unexpected assistant request')

            with patch.object(app.state.store, 'claim', side_effect=claim_assistant), \
                 patch.object(Providers, 'request', respond), TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                client.put('/api/providers/settings', json={'openaiKey': 'fixture-chat', 'falKey': 'fixture-fal'}).raise_for_status()
                client.post('/api/assistant/turns', json={'message': 'Разбей фильм на сцены и подготовь обе звуковые дорожки.',
                                                       'requestId': uid()}).raise_for_status()
                turn = self.until(client, lambda row: row['status'] in ('done', 'error'))
                self.assertEqual(turn['status'], 'done', turn)
                self.assertEqual(len(turn['projects']), 1)
                project_id = turn['projects'][0]['id']
                jobs = client.get('/api/v1/jobs', params={'projectId': project_id}).json()['jobs']
                self.assertEqual(len(jobs), 2)
                self.assertEqual({j['audioLane'] for j in jobs}, {'voice', 'effects'})
                self.assertEqual({j['id'] for j in jobs}, set(turn['jobIds']))
                effects = next(j for j in jobs if j['audioLane'] == 'effects')
                self.assertEqual(len(effects['timelineScenes']), 2)
                request = app.state.store.job(effects['id'])['value']['request']
                self.assertEqual({child['spec']['audioRole'] for child in request['children']}, {'ambience', 'music'})

    def test_assistant_creates_a_storyboard_with_film_music(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=True, manual_only=False))
            claim = app.state.store.claim

            def claim_assistant(lease, **options):
                return claim(lease, **options) if options.get('assistant') else None

            def respond(_, method, url, **kwargs):
                self.assertEqual(url, 'https://api.openai.com/v1/responses')
                payload = kwargs['json']
                outputs = [item for item in payload['input'] if item.get('type') == 'function_call_output']
                if not outputs:
                    message = next(item['content'] for item in payload['input'] if item.get('role') == 'user')
                    attachment = json.loads(message.split('\n\n', 1)[0].removeprefix('Studio context: '))['attachments'][0]
                    self.assertEqual(attachment['asset'], uploaded['reference'])
                    self.assertEqual(attachment['mime'], 'audio/mpeg')
                    tool = next(tool for tool in payload['tools'] if tool['name'] == 'create_project')
                    self.assertIn('musicBed', tool['parameters']['properties'])
                    return enqueue_calls(('create_project', dict(name='Фильм с фоновой музыкой',
                        musicBed={'url': attachment['asset']}, scenes=[
                            dict(name='Танец', script='Sound: the uploaded music and a breeze.', seconds=2),
                            dict(name='Фраза', script='Лида — Привет.', seconds=2,
                                 dialogue=dict(language='ru', cues=[dict(start=.2, end=1.2, text='Привет.',
                                                                         character='Лида', voiceGender='female')])),
                        ])))
                project = json.loads(outputs[-1]['output'])['project']
                self.assertEqual(project['musicBed']['url'], uploaded['reference'])
                self.assertTrue(project['autoSoundtrack'])
                return answer('Сцены сохранены. Музыка добавлена.')

            with patch.object(app.state.store, 'claim', side_effect=claim_assistant), \
                 patch.object(Providers, 'request', respond), TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                client.put('/api/providers/settings', json={
                    'openaiKey': 'fixture-chat', 'falKey': 'fixture-fal', 'runwareKey': 'fixture-runware',
                }).raise_for_status()
                uploaded = upload_test_mp3(client, folder)
                client.post('/api/assistant/turns', json=dict(requestId=uid(), message='Разбей сюжет и используй приложенный MP3 как музыку фильма.',
                    attachments=[{'assetId': uploaded['media']['assetId']}])).raise_for_status()
                turn = self.until(client, lambda row: row['status'] in ('done', 'error'))
                self.assertEqual(turn['status'], 'done', turn)
                self.assertEqual(len(turn['projects']), 1)
                project_id = turn['projects'][0]['id']
                project = client.get('/api/v1/projects/' + project_id).raise_for_status().json()['project']
                self.assertEqual(project['workMode'], 'photo-audio-prompt')
                self.assertEqual(project['musicBed']['url'], uploaded['reference'])
                self.assertEqual(project['scenes'][1]['dialogue']['cues'][0]['voiceGender'], 'female')
                jobs = client.get('/api/v1/jobs', params={'projectId': project_id}).json()['jobs']
                self.assertCountEqual([job['audioLane'] for job in jobs], ['voice', 'effects'])
                self.assertEqual(set(turn['jobIds']), {job['id'] for job in jobs})
                voice_id = next(job['id'] for job in jobs if job['audioLane'] == 'voice')
                voice_job = app.state.store.job(voice_id)['value']
                speech = voice_job['inferenceProfiles']['speech']
                self.assertEqual((voice_job['provider'], speech['providerId'], speech['nativeId']),
                                 ('runware', 'runware', RUNWARE_SPEECH_MODEL))
                self.assertEqual(voice_job['request']['children'][0]['request']['synthesis']['model'], RUNWARE_SPEECH_MODEL)
                effects_id = next(job['id'] for job in jobs if job['audioLane'] == 'effects')
                request = app.state.store.job(effects_id)['value']['request']
                self.assertEqual([child['spec']['audioRole'] for child in request['children']], ['ambience', 'ambience'])

    def test_prompt_templates_preserve_edits_and_reject_stale_writes(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Config(data=Path(folder), worker=False, manual_only=False)
            path = '/api/prompts/templates'
            with TestClient(create_app(config)) as client:
                self.assertEqual(client.get(path).status_code, 401)
                client.post('/api/session', json={}).raise_for_status()
                prompts = client.get('/api/prompts').raise_for_status().json()
                library = client.get(path).raise_for_status().json()
                continuation, cartoon, replacement = library['items']
                self.assertEqual(continuation['title'], 'Продолжение видео')
                self.assertIn('RunPod MiniMax H3', continuation['text'])
                self.assertTrue(continuation['text'].endswith('Цель дополнения ролика:'))
                self.assertEqual(cartoon['title'], 'Создание мультфильма')
                self.assertEqual(replacement['title'], 'Замена человека в видео')
                self.assertIn('MiniMax H3 через RunPod', replacement['text'])

                custom = dict(id=uid(), title=' Свой шаблон ', text=' Первая строка.\nВторая строка. ')
                change = dict(items=[dict(continuation, title='Новый финал'), cartoon, replacement, custom],
                              revision=library['revision'])
                saved = client.put(path, json=change).raise_for_status().json()
                self.assertEqual(saved['items'][0]['title'], 'Новый финал')
                self.assertEqual(saved['items'][-1], dict(id=custom['id'], title='Свой шаблон',
                                                          text='Первая строка.\nВторая строка.'))
                self.assertEqual(client.put(path, json=change).status_code, 409)
                self.assertEqual(client.put(path, json=dict(saved, items=[cartoon, cartoon])).status_code, 422)
                self.assertEqual(client.get(path).raise_for_status().json(), saved)
                self.assertEqual(client.get('/api/prompts').raise_for_status().json()['revision'], prompts['revision'])

                client.put(path, json=dict(saved, items=[])).raise_for_status()
            with TestClient(create_app(config)) as client:
                client.post('/api/session', json={}).raise_for_status()
                self.assertEqual(client.get(path).raise_for_status().json()['items'], [])

    def test_project_wizard_keeps_source_cast_and_location_angles(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=True, manual_only=False))
            claim = app.state.store.claim
            original = 'ЛИДА: Я уже здесь. На вокзале плачет щенок.'

            def respond(_, method, url, **kwargs):
                payload = kwargs['json']
                outputs = [item for item in payload['input'] if item.get('type') == 'function_call_output']
                if outputs:
                    result = json.loads(outputs[-1]['output'])
                    self.assertTrue(result.get('project', {}).get('wizard'), result)
                    self.assertEqual(len(result['preparation']['ids']), 4)
                    return answer('Мастер подготовлен.')
                self.assertIn('Промпт мастера для выбранной модели', payload['instructions'])
                self.assertNotIn('create_project', {tool['name'] for tool in payload['tools']})
                parts = [part for item in payload['input'] if item.get('role') == 'user' and isinstance(item.get('content'), list)
                         for part in item['content']]
                self.assertTrue(any(part.get('type') == 'input_image' for part in parts))
                self.assertTrue(any(original in part.get('text', '') for part in parts))
                plan = dict(name='Назначено моделью', scenes=[dict(name='Вокзал', seconds=3, script=original,
                    dialogue=dict(language='ru', cues=[dict(start=.2, end=1.7, character='lida', text='Я уже здесь.')]),
                    bindings=[dict(assetKey='lida', lookKey='main'), dict(assetKey='station', lookKey='reverse')])], assets=[
                    dict(key='lida', name='Лида', kind='Персонаж',
                         looks=[dict(key='main', name='У вокзала', description='A young woman in her twenties.', image=photo)],
                         voice=dict(language='ru', text='Я уже здесь.', description='Youthful woman, bright and clear.', gender='female', age='young')),
                    dict(key='station', name='Вокзал', kind='Фон', looks=[
                        dict(key='wide', name='Вход', description='View toward the station door and left window.'),
                        dict(key='reverse', name='Обратный ракурс', description='Reverse view facing the courtyard.')]),
                    dict(key='keys', name='Ключи', kind='Реквизит', looks=[dict(key='main', name='Крупно', description='Two keys on a ring.')]),
                ])
                return enqueue_calls(('stage_project_wizard', plan))

            with patch.object(app.state.store, 'claim', side_effect=lambda lease, **opts: claim(lease, **opts) if opts.get('assistant') else None), \
                 patch.object(Providers, 'request', respond), TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                client.put('/api/providers/settings', json={'openaiKey': 'fixture', 'falKey': 'fixture', 'assistantModel': 'gpt-6-luna'}).raise_for_status()
                prompts = client.get('/api/prompts').raise_for_status().json()
                edit = dict(task='project-wizard', model='gpt-6-luna', text='Промпт мастера для выбранной модели', revision=prompts['revision'])
                saved = client.put('/api/prompts', json=edit).raise_for_status().json()
                self.assertEqual(client.put('/api/prompts', json=edit).status_code, 409)
                options = client.put('/api/prompts', json=dict(task='look-location', text='КОНТРОЛЬНЫЙ ПРОМПТ ЛОКАЦИИ',
                                     revision=saved['revision'])).raise_for_status().json()
                image = io.BytesIO()
                Image.new('RGB', (24, 24), 'salmon').save(image, 'PNG')
                photo = client.post('/api/v1/media', files={'file': ('Лида.png', image.getvalue(), 'image/png')}).raise_for_status().json()['reference']
                script = client.post('/api/v1/media', files={'file': ('Сценарий.txt', original.encode(), 'text/plain')}).raise_for_status().json()['reference']
                turn = client.post('/api/assistant/turns', json=dict(requestId=uid(), projectWizard=dict(name='Авторское название', aspectRatio='9:16'),
                    attachments=[dict(assetId=url[4:]) for url in (photo, script)])).raise_for_status().json()
                result = self.until(client, lambda item: item['status'] in ('done', 'error'), dialog_id=turn['dialogId'])
                self.assertEqual(result['status'], 'done', result)
                project_id = result['projects'][0]['id']
                self.assertEqual(result['projects'][0]['wizardRunId'], turn['id'])
                workspace = app.state.store.workspace('owner')['workspace']
                project, = workspace['projects']
                self.assertEqual((project['name'], project['aspectRatio'], project['wizard']['script']), ('Авторское название', '9:16', original))
                self.assertEqual(project['wizard']['turnId'], turn['id'])
                lida, station, keys = project['visuals']
                self.assertEqual(lida['looks'][0]['image'], photo)
                self.assertNotIn('voice', lida)
                self.assertEqual(project['scenes'][0]['dialogue']['cues'][0]['character'], lida['id'])
                self.assertEqual(project['scenes'][0]['bindings'][station['id']], station['looks'][1]['id'])
                jobs = workspace['jobs']
                self.assertCountEqual([job['kind'] for job in jobs], ['image'] * 3 + ['voice-sample'])
                self.assertEqual(set(result['jobIds']), {job['id'] for job in jobs})
                self.assertTrue(all(job['wizardTurnId'] == turn['id'] for job in jobs))
                wide, reverse = [next(job for job in jobs if job.get('lookTarget', {}).get('replaceLookId') == look['id']) for look in station['looks']]
                self.assertEqual(reverse['referenceJob'], wide['id'])
                self.assertIn('КОНТРОЛЬНЫЙ ПРОМПТ ЛОКАЦИИ', reverse['request']['prompt'])
                retry = client.post('/api/project-wizard/' + project_id + '/prepare', json={'requestId': uid()}).raise_for_status().json()
                self.assertCountEqual(retry['ids'], result['jobIds'])
                self.assertEqual(retry['errors'], [])
                after = client.put('/api/prompts', json=dict(edit, text=None, revision=options['revision'])).raise_for_status().json()
                self.assertEqual(next(item for item in after['items'] if item['id'] == 'project-wizard')['overrides'], {})

    def test_project_wizard_stages_multiple_drafts_with_proposed_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=True, manual_only=False))
            store = app.state.store
            script = 'Два самостоятельных фильма: вертикальный «В городе» и горизонтальный «На море».'
            video_model = 'bytedance:seedance@2.0-fast-refs'

            def respond(_, method, url, **kwargs):
                payload = kwargs['json']
                outputs = [json.loads(item['output']) for item in payload['input'] if item.get('type') == 'function_call_output']
                if not outputs:
                    tool = next(tool for tool in payload['tools'] if tool['name'] == 'stage_project_wizard')
                    self.assertIn('projects', tool['parameters']['properties'])
                    return enqueue_calls(('list_projects', {}), ('list_models', dict(kind='video', configuredOnly=True)))
                if len(outputs) == 2:
                    self.assertIn(folder_id, [item['id'] for item in outputs[0]['folders']])
                    self.assertIn(video_model, [item['id'] for item in outputs[1]['catalog']['video']])
                    return enqueue_calls(('stage_project_wizard', dict(projects=[
                        dict(name='В городе', folderName='Город', aspectRatio='9:16', workMode='photo-audio-prompt',
                             videoModel=video_model, resolution='480p', scenes=[dict(name='Улица', seconds=4)]),
                        dict(name='На море', folderId=folder_id, workMode='photo-prompt',
                             scenes=[dict(name='Волны', seconds=4)]),
                    ])))
                self.assertEqual([item['name'] for item in outputs[-1]['projects']], ['В городе', 'На море'])
                return answer('Оба проекта готовы к утверждению.')

            with patch.object(Providers, 'request', respond), TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                client.put('/api/providers/settings', json={'openaiKey': 'fixture', 'runwareKey': 'fixture'}).raise_for_status()
                folder_id = client.post('/api/v1/actions/create_folder', json={'name': 'Море'}).raise_for_status().json()['folder']['id']
                turn = client.post('/api/assistant/turns', json=dict(requestId=uid(), projectWizard=dict(script=script))).raise_for_status().json()
                result = self.until(client, lambda item: item['status'] in ('done', 'error'), dialog_id=turn['dialogId'])
                self.assertEqual(result['status'], 'done', result)
                workspace = store.workspace('owner')['workspace']
                city, sea = workspace['projects']
                self.assertEqual([item['id'] for item in result['projects']], [city['id'], sea['id']])
                self.assertTrue(all(item['wizard'] for item in result['projects']))
                self.assertEqual((city['aspectRatio'], city['resolution'], city['workMode'], city['videoModel']),
                                 ('9:16', '480p', 'photo-audio-prompt', video_model))
                self.assertEqual((sea['aspectRatio'], sea['workMode'], sea['folderId']), ('16:9', 'photo-prompt', folder_id))
                self.assertEqual(next(item['name'] for item in workspace['projectFolders'] if item['id'] == city['folderId']), 'Город')
                self.assertEqual(city['wizard']['batchId'], sea['wizard']['batchId'])
                for project in (city, sea):
                    self.assertEqual(project['wizard']['script'], script)
                    self.assertFalse(project['autoSoundtrack'])
                    self.assertNotIn('approvedAt', project['wizard'])
                self.assertEqual(result['jobIds'], [])

    def test_project_wizard_reopens_after_timeout_and_stops_only_its_materials(self):
        from server import project_wizard

        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=True, manual_only=False))
            store = app.state.store
            claim = store.claim
            original_submit = project_wizard.submit_jobs
            waiting_for_queue, queue_allowed = Event(), Event()
            first_request = True

            def submit(*args, **options):
                waiting_for_queue.set()
                if not queue_allowed.wait(5):
                    raise RuntimeError('Fixture did not release the queue.')
                return original_submit(*args, **options)

            def respond(_, method, url, **options):
                nonlocal first_request
                self.assertTrue(options['json']['stream'])
                self.assertGreater(options['timeout'], 180)
                if first_request:
                    first_request = False
                    raise httpx.ReadTimeout('The read operation timed out')
                if any(item.get('type') == 'function_call_output' for item in options['json']['input']):
                    return answer('Черновик сохранён.')
                self.assertIn(original, str(options['json']['input']))
                asset = dict(key='station', kind='Фон', name='Вокзал',
                             looks=[dict(key='entrance', name='Вход', description='Entrance at dusk')])
                draft = dict(name='Вокзал', scenes=[dict(name='Перрон', seconds=4)], assets=[asset])
                return enqueue_calls(('stage_project_wizard', dict(projects=[draft])))

            with patch.object(store, 'claim', side_effect=lambda lease, **options: claim(lease, **options) if options.get('assistant') else None), \
                 patch.object(project_wizard, 'submit_jobs', submit), patch.object(Providers, 'request', respond), TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                client.put('/api/providers/settings', json={'openaiKey': 'fixture'}).raise_for_status()
                original = 'Лида ждёт поезд.'
                source = client.post('/api/media', files={'file': ('Сценарий.txt', original.encode(), 'text/plain')}).raise_for_status().json()['reference']
                turn = client.post('/api/assistant/turns', json=dict(requestId=uid(), projectWizard={},
                    attachments=[dict(assetId=source[4:])])).raise_for_status().json()
                path = '/api/project-wizard/runs/' + turn['id']
                self.until(client, lambda item: item['status'] == 'error', dialog_id=turn['dialogId'])
                failed = client.get('/api/project-wizard/runs/latest').raise_for_status().json()
                self.assertTrue(failed['retryable'])
                self.assertIn('Истекло время', failed['error'])
                self.assertEqual(failed['attachments'][0]['asset'], source)
                self.assertEqual(client.post(path + '/retry').raise_for_status().json()['id'], turn['id'])
                try:
                    self.assertTrue(waiting_for_queue.wait(4))
                    published = client.get(path).raise_for_status().json()
                    self.assertEqual((published['status'], published['wizardStage']), ('running', 'preparing'))
                    project, = published['projects']
                    self.assertEqual(store.workspace('owner')['workspace']['jobs'], [])
                finally:
                    queue_allowed.set()
                self.until(client, lambda item: item['status'] == 'done', dialog_id=turn['dialogId'])
                unrelated = client.post('/api/submit', json=dict(kind='image', operation='look', projectId=project['id'],
                    objectKind='Реквизит', objectName='Чемодан', lookName='Общий вид', description='Leather suitcase', requestId=uid())).raise_for_status().json()
                stopped = client.post(path + '/cancel').raise_for_status().json()
                self.assertTrue(stopped['wizardStoppedAt'])
                self.assertEqual(stopped['projects'], [project])
                jobs = store.workspace('owner')['workspace']['jobs']
                self.assertEqual([job['status'] for job in jobs if job.get('wizardTurnId') == turn['id']], ['cancelled'])
                self.assertEqual(store.job(unrelated['ids'][0])['state'], 'queued')
                self.assertEqual(client.post(path + '/retry').status_code, 409)

    def test_project_wizard_stream_returns_completed_response_and_can_interrupt_a_silent_connection(self):
        from server.providers import interruptible_response

        class Events(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'data: {"type":"response.created"}\r\n\r\n'
                yield b'data: {"type":"response.completed",\r\ndata: "response":{"status":"completed","output":[{"type":"function_call"}]}}\r\n\r\n'

        actual_client = httpx.AsyncClient
        events = []
        transport = httpx.MockTransport(lambda request: httpx.Response(200, headers={'Content-Type': 'text/event-stream'}, stream=Events()))
        with patch('server.providers.httpx.AsyncClient', side_effect=lambda **options: actual_client(transport=transport, **options)):
            reply = asyncio.run(interruptible_response('POST', 'https://example.test/responses', 10, lambda: None, events.append))
        self.assertEqual(reply.json()['output'], [{'type': 'function_call'}])
        self.assertEqual(events, [{'type': 'response.created'}])

        checks = 0
        async def silent(request):
            await asyncio.sleep(10)
            raise AssertionError('The connection should already be closed.')

        def stop():
            nonlocal checks
            checks += 1
            if checks > 1:
                raise InterruptedError('Остановлено')

        with patch('server.providers.httpx.AsyncClient', side_effect=lambda **options: actual_client(transport=httpx.MockTransport(silent), **options)):
            with self.assertRaises(InterruptedError):
                asyncio.run(interruptible_response('POST', 'https://example.test/responses', 10, stop, None))

    def test_assistant_dialogs_migrate_ungrouped_history(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Config(data=Path(folder), worker=False, manual_only=False)
            app = create_app(config)
            with TestClient(app) as client:
                client.post('/api/session', json={})
                client.put('/api/providers/settings', json={'openaiKey': 'fixture-chat'})
                payload = {'requestId': uid(), 'message': 'Сценарий из прежней переписки.'}
                original = client.post('/api/assistant/turns', json=payload).json()
            with app.state.store.transaction() as db:
                db.execute('DELETE FROM assistant_dialogs')
                db.execute("UPDATE jobs SET document=json_remove(document,'$.dialogId') WHERE id=?", (original['id'],))

            with TestClient(create_app(config)) as client:
                client.post('/api/session', json={})
                inbox = client.get('/api/assistant/turns').json()
                legacy = inbox['dialogId']
                self.assertEqual(inbox['dialogs'], [{'id': legacy, 'title': 'Предыдущий диалог'}])
                self.assertEqual(inbox['turns'], [original | {'dialogId': legacy}])
                self.assertEqual(client.post('/api/assistant/turns', json=payload).json()['id'], original['id'])
                fresh = {'requestId': uid()}
                for _ in range(2):
                    created = client.post('/api/assistant/dialogs', json=fresh)
                    self.assertEqual(created.status_code, 201, created.text)
                    self.assertEqual(created.json()['dialogId'], fresh['requestId'])
                    self.assertEqual(created.json()['turns'], [])
                    self.assertEqual(len(created.json()['dialogs']), 2)

    def test_assistant_dialogs_isolate_history_and_use_saved_model_and_effort(self):
        requests = []

        def responses(_, method, url, **kwargs):
            requests.append(kwargs['json'])
            return answer('Ответ помощника.')

        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=True, manual_only=False))
            with patch.object(Providers, 'request', responses), TestClient(app) as client:
                client.post('/api/session', json={})
                client.put('/api/providers/settings', json={'openaiKey': 'fixture-chat'})
                first = {'requestId': uid(), 'dialogId': None, 'message': 'Начало первого диалога.'}
                queued = client.post('/api/assistant/turns', json=first).json()
                original = queued['dialogId']
                self.until(client, lambda item: item['status'] == 'done', dialog_id=original)

                settings = client.put('/api/providers/settings', json={
                    'assistantModel': 'gpt-6-luna', 'assistantEffort': 'none'}).json()['assistant']
                self.assertEqual(settings['effort'], 'none')
                self.assertEqual([item['id'] for item in settings['models']['openai']],
                                 ['gpt-6.3-astra', 'gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6-luna'])
                second = client.post('/api/assistant/dialogs', json={'requestId': uid()}).json()['dialogId']
                self.assertNotEqual(second, original)
                self.assertEqual(client.post('/api/assistant/turns', json=first | {'dialogId': second}).status_code, 409)
                other = {'requestId': uid(), 'dialogId': second, 'message': 'Отдельная переписка.'}
                added = client.post('/api/assistant/turns', json=other).json()
                self.assertEqual((added['assistantModel'], added['assistantEffort']), ('gpt-6-luna', 'none'))
                self.until(client, lambda item: item['status'] == 'done', dialog_id=second)

                self.assertEqual(client.put('/api/providers/settings', json={
                    'assistantModel': 'gpt-6.2-astra', 'assistantEffort': 'none'}).status_code, 400)
                switched = client.put('/api/providers/settings', json={'assistantModel': 'gpt-6.2-astra'}).json()['assistant']
                self.assertEqual(switched['effort'], 'medium')
                client.put('/api/providers/settings', json={'assistantEffort': 'high'}).raise_for_status()
                self.assertEqual(client.get('/api/providers/settings').json()['assistant']['effort'], 'high')
                continuation = {'requestId': uid(), 'dialogId': original, 'message': 'Продолжение первого диалога.'}
                client.post('/api/assistant/turns', json=continuation).raise_for_status()
                self.until(client, lambda item: item['message'] == continuation['message'] and item['status'] == 'done',
                           dialog_id=original)
                self.assertEqual([body['model'] for body in requests], ['gpt-6.3-astra', 'gpt-6-luna', 'gpt-6.2-astra'])
                self.assertEqual([body['reasoning']['effort'] for body in requests], ['medium', 'none', 'high'])
                self.assertEqual(len(requests[1]['input']), 1)
                self.assertEqual(len(requests[2]['input']), 3)
                self.assertIn(first['message'], requests[2]['input'][0]['content'])

                path = '/api/assistant/dialogs/' + second
                for _ in range(2):
                    remaining = client.delete(path).json()
                    self.assertEqual(remaining['dialogId'], original)
                    self.assertEqual([turn['message'] for turn in remaining['turns']],
                                     [first['message'], continuation['message']])
                self.assertEqual(client.post('/api/assistant/turns', json=other).status_code, 404)
                self.assertEqual(client.post('/api/assistant/dialogs', json={'requestId': second}).status_code, 404)
                self.assertEqual(client.get('/api/assistant/turns', params={'dialogId': second}).json()['dialogs'],
                                 [{'id': original, 'title': first['message']}])

    def test_deleting_active_assistant_dialog_stops_pending_edits(self):
        waiting, release = Event(), Event()

        def responses(_, method, url, **kwargs):
            if 'Старое задание' in kwargs['json']['input'][-1]['content']:
                waiting.set()
                release.wait(5)
                return enqueue_calls(('create_folder', {'name': 'Удалённый запрос'}))
            return answer('Ответ в новом диалоге.')

        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=True, manual_only=False))
            with patch.object(Providers, 'request', responses), TestClient(app) as client:
                client.post('/api/session', json={})
                client.put('/api/providers/settings', json={'openaiKey': 'fixture-chat'})
                first = {'requestId': uid(), 'dialogId': None, 'message': 'Старое задание'}
                turn = client.post('/api/assistant/turns', json=first).json()
                try:
                    self.assertTrue(waiting.wait(3))
                    other = client.post('/api/assistant/dialogs', json={'requestId': uid()}).json()['dialogId']
                    queued = client.post('/api/assistant/turns', json={
                        'requestId': uid(), 'dialogId': other, 'message': 'Новое задание'}).json()
                    self.assertEqual(queued['status'], 'queued')
                    self.assertNotEqual(queued['id'], turn['id'])
                    client.delete('/api/assistant/dialogs/' + turn['dialogId']).raise_for_status()
                    self.assertEqual(client.post('/api/assistant/turns', json=first).status_code, 404)
                finally:
                    release.set()
                self.until(client, lambda item: item['status'] == 'done', dialog_id=other)
                self.assertEqual(client.get('/api/v1/folders').json()['folders'], [])

    def test_assistant_reviews_a_frame_only_after_receiving_visual_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=True, manual_only=False))
            calls = 0

            def responses(_, method, url, **kwargs):
                nonlocal calls
                calls += 1
                inputs = kwargs['json']['input']
                results = [json.loads(item['output']) for item in inputs if item.get('type') == 'function_call_output']
                if calls == 1:
                    return enqueue_calls(('review_frame', target), ('inspect_images', {'assets': [target['image']]}))
                if calls == 2:
                    self.assertTrue(kwargs['json']['stream'])
                    self.assertGreater(kwargs['timeout'], 180)
                    self.assertTrue(callable(kwargs['check']))
                    self.assertEqual(results[0]['status'], 409)
                    self.assertEqual(results[1]['images'], [{'asset': target['image'], 'available': True}])
                    parts = inputs[-1]['content']
                    self.assertIn(target['image'], [part.get('text') for part in parts])
                    images = [part for part in parts if part['type'] == 'input_image']
                    self.assertEqual(len(images), 1)
                    with Image.open(io.BytesIO(base64.b64decode(images[0]['image_url'].split(',', 1)[1]))) as opened:
                        self.assertGreater(opened.width, 100)
                    return enqueue_calls(('review_frame', target))
                self.assertNotIn('error', results[-1])
                return answer('Кадр просмотрен.')

            with patch.object(Providers, 'request', responses), TestClient(app) as client:
                client.post('/api/session', json={})
                client.put('/api/providers/settings', json={'openaiKey': 'fixture'})
                created = client.post('/api/v1/projects', json={'name': 'Проверка', 'scenes': [{'name': 'Вступление'}]}).json()
                project, scene = created['projectId'], created['scenes'][0]
                current = dict(projectId=project, sceneId=scene['id'], revision=scene['revision'], slot='first', image='/media/s1-a.webp')
                saved = client.post('/api/v1/actions/set_keyframe', json=current).json()
                target = current | {'revision': saved['scenes'][0]['revision']}
                client.post('/api/assistant/turns', json={'requestId': uid(), 'projectId': project, 'message': 'Посмотри начальный кадр.'})
                turn = self.until(client, lambda item: item['status'] in ('done', 'error'))
                self.assertEqual(turn['status'], 'done', turn)
                sheet = client.post('/api/v1/actions/get_contact_sheet', json={'projectId': project}).json()
                self.assertEqual(sheet['counts'], dict(total=2, ready=1, generated=0, reviewed=1))
                self.assertEqual(sheet['scenes'][0]['frames'][0]['review']['by'], 'assistant')

    def test_assistant_uses_selected_video_limit_when_saving_a_script_plan(self):
        cases = [
            ('viduq4-preview-audio', 16, (10, 9)),
            ('fal-ai/wan/v2.7/image-to-video-audio', 15, (8, 6, 4)),
        ]
        for model, limit, parts in cases:
            with self.subTest(model=model), tempfile.TemporaryDirectory() as folder:
                app = create_app(Config(data=Path(folder), worker=True, manual_only=False))
                text = 'Преврати сценарий в сцены. Лида входит, говорит и выходит.'
                lines = ['Я вернулась.', 'Пойдём на улицу.', 'До завтра.'][:len(parts)]
                scenes = [
                    dict(name=f'План {index}', script=line, seconds=seconds,
                         dialogue=dict(language='ru', cues=[dict(start=1, end=3, text=line)]))
                    for index, (seconds, line) in enumerate(zip(parts, lines), 1)
                ]
                long_scene = dict(name='Один длинный план', script=' '.join(lines), seconds=sum(parts))
                requests = []

                def respond(_, method, url, **kwargs):
                    payload = kwargs['json']
                    instructions = payload['instructions'].split('Current script-to-video model limits\n', 1)[1]
                    constraints = json.loads(instructions)
                    self.assertEqual((constraints['modelId'], constraints['maxSeconds']), (model, limit))
                    self.assertEqual(constraints['workMode'], 'photo-audio-prompt')
                    self.assertIn(text, payload['input'][0]['content'])
                    outputs = [json.loads(item['output']) for item in payload['input'] if item.get('type') == 'function_call_output']
                    requests.append(payload)
                    match len(requests):
                        case 1:
                            return enqueue_calls(('create_project', dict(name='Серия', scenes=[long_scene])))
                        case 2:
                            self.assertEqual(outputs[-1]['status'], 422)
                            self.assertEqual(outputs[-1]['error']['scenes'], [dict(name=long_scene['name'], seconds=sum(parts))])
                            return enqueue_calls(('create_project', dict(name='Серия', scenes=scenes)))
                        case 3:
                            created = outputs[-1]
                            self.assertEqual(created['project']['workMode'], 'photo-audio-prompt')
                            self.assertEqual([scene['seconds'] for scene in created['scenes']], list(parts))
                            first = created['scenes'][0]
                            return enqueue_calls(
                                ('add_scene', long_scene | dict(projectId=created['projectId'])),
                                ('update_scene', dict(projectId=created['projectId'], sceneId=first['id'],
                                                      revision=first['revision'], seconds=sum(parts))),
                            )
                        case 4:
                            self.assertEqual([item['status'] for item in outputs[-2:]], [422, 422])
                            return answer('Разбивка сохранена.')
                    raise AssertionError('Unexpected provider request')

                with patch.object(Providers, 'request', respond), TestClient(app) as client:
                    client.post('/api/session', json={})
                    configured = client.put('/api/providers/settings', json={'openaiKey': 'fixture-chat',
                                                                            'viduKey': 'fixture-vidu', 'falKey': 'fixture-fal'})
                    self.assertEqual(configured.status_code, 200, configured.text)
                    snapshot = client.get('/api/workspace').json()
                    snapshot['workspace']['prefs'].update(model=model, videoInput='frames')
                    pref = client.put('/api/workspace', json=snapshot)
                    self.assertEqual(pref.status_code, 200, pref.text)
                    queued = client.post('/api/assistant/turns', json={'message': text, 'requestId': uid()})
                    self.assertEqual(queued.status_code, 202, queued.text)
                    turn = self.until(client, lambda item: item['status'] in ('done', 'error'))
                    self.assertEqual(turn['status'], 'done', turn)
                    workspace = client.get('/api/workspace').json()['workspace']
                    self.assertEqual(len(workspace['projects']), 1)
                    self.assertEqual(workspace['projects'][0]['videoModel'], model)
                    saved = workspace['projects'][0]['scenes']
                    self.assertEqual([scene['seconds'] for scene in saved], list(parts))
                    self.assertEqual([scene['dialogue']['cues'][0]['text'] for scene in saved], lines)
                    self.assertEqual({job['kind'] for job in workspace['jobs']}, {'voiceover', 'audio'})
                    self.assertEqual(set(turn['jobIds']), {job['id'] for job in workspace['jobs']})
                    self.assertEqual(len(turn['jobIds']), 2)
                    self.assertTrue(all(job['timelineScenes'] for job in workspace['jobs']))

    def test_assistant_uses_project_storyboard_model_after_settings_change(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=True, manual_only=False))
            model = 'fal-ai/veo3.1/first-last-frame-to-video'
            requests = []
            shots = [
                dict(name='Встреча', script='Лида входит.', seconds=6, dialogue=dict(
                    language='ru', cues=[dict(start=1, end=3, text='Я вернулась.')])),
                dict(name='Разговор', script='Лида подходит к окну.', seconds=6, dialogue=dict(
                    language='ru', cues=[dict(start=1, end=3, text='Пойдём на улицу.')])),
            ]

            def respond(_, method, url, **kwargs):
                payload = kwargs['json']
                limits = json.loads(payload['instructions'].split('Current script-to-video model limits\n', 1)[1])
                self.assertEqual(limits['projectId'], project_id)
                self.assertEqual(limits['newProjectDefaults']['modelId'], 'bytedance:seedance@2.5-refs')
                self.assertEqual(limits['newProjectDefaults']['workMode'], 'photo-audio-prompt')
                self.assertEqual((limits['modelId'], limits['provider'], limits['maxSeconds'], limits['durations']),
                                 (model, 'fal', 8, [4, 6, 8]))
                outputs = [json.loads(item['output']) for item in payload['input'] if item.get('type') == 'function_call_output']
                requests.append(payload)
                if len(requests) == 1:
                    return enqueue_calls(('get_project', dict(projectId=project_id)))
                if len(requests) == 2:
                    self.assertEqual(outputs[-1]['scriptVideoLimits']['modelId'], model)
                    return enqueue_calls(
                        ('add_scene', dict(projectId=project_id, name='Длинный план', seconds=12)),
                        ('update_scene', dict(projectId=project_id, sceneId=first['id'],
                                              revision=first['revision'], seconds=12)),
                    )
                if len(requests) == 3:
                    self.assertEqual([item['status'] for item in outputs[-2:]], [422, 422])
                    self.assertTrue(all(item['error']['model']['modelId'] == model for item in outputs[-2:]))
                    return enqueue_calls(*(('add_scene', dict(shot, projectId=project_id)) for shot in shots))
                self.assertTrue(all('error' not in item for item in outputs[-2:]))
                return answer('Два последовательных плана сохранены.')

            with patch.object(Providers, 'request', respond), TestClient(app) as client:
                client.post('/api/session', json={})
                client.put('/api/providers/settings', json={'openaiKey': 'fixture-chat', 'falKey': 'fixture-fal',
                                                          'runwareKey': 'fixture-runware'})
                created = client.post('/api/v1/projects', json={
                    'name': 'Фильм по сценарию', 'videoModel': model, 'scenes': [{'name': 'Вступление'}],
                })
                self.assertEqual(created.status_code, 201, created.text)
                project_id = created.json()['projectId']
                first = created.json()['scenes'][0]
                snapshot = client.get('/api/workspace').json()
                snapshot['workspace']['prefs'].update(model='bytedance:seedance@2.5-refs', videoInput='reference')
                client.put('/api/workspace', json=snapshot).raise_for_status()
                client.post('/api/assistant/turns', json={
                    'requestId': uid(), 'projectId': project_id, 'message': 'Сделай раскадровку на 12 секунд.',
                }).raise_for_status()
                turn = self.until(client, lambda item: item['status'] in ('done', 'error'))
                self.assertEqual(turn['status'], 'done', turn)
                self.assertEqual(len(requests), 4)
                saved = client.get('/api/v1/projects/' + project_id).json()['project']
                self.assertEqual(saved['videoModel'], model)
                self.assertEqual([scene['seconds'] for scene in saved['scenes']], [6, 6, 6])
                self.assertEqual([scene['dialogue']['cues'][0]['text'] for scene in saved['scenes'][1:]],
                                 ['Я вернулась.', 'Пойдём на улицу.'])
                manual = client.post('/api/v1/actions/update_scene', json=dict(
                    projectId=project_id, sceneId=first['id'], revision=first['revision'], seconds=12))
                self.assertEqual(manual.status_code, 200, manual.text)
                self.assertEqual(manual.json()['scenes'][0]['seconds'], 12)

    def test_script_becomes_two_editable_episodes_with_shared_look_and_keyframes(self):
        provider_requests = []
        episodes = []
        script = 'Эпизод 1. Лида входит.\nЭпизод 2. Лида говорит: «Я вернулась».'
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=True, manual_only=False))
            still = app.state.store.config.root / 'public/media/s1-a.webp'
            scene_input = dict(name='Лида у двери', seconds=5, script='Лида говорит: «Я вернулась».',
                               firstPrompt='Wide shot of Lida at the door.', lastPrompt='Lida closes the door.')

            def responses(_, method, url, **kwargs):
                payload = kwargs['json']
                provider_requests.append(payload)
                self.assertEqual((method, url), ('POST', 'https://openrouter.ai/api/v1/responses'))
                self.assertEqual(payload['model'], 'openai/gpt-6.3-astra')
                self.assertFalse(payload['store'])
                self.assertIn(script, payload['input'][0]['content'])
                self.assertTrue(any(tool['name'] == 'bind_visual' for tool in payload['tools']))
                save_tool = next(tool for tool in payload['tools'] if tool['name'] == 'save_visual')
                self.assertNotIn('image', save_tool['parameters']['properties'])
                results = [json.loads(item['output']) for item in payload['input'] if item.get('type') == 'function_call_output']
                match len(provider_requests):
                    case 1:
                        return enqueue_calls(('create_folder', {'name': 'Сериал'}))
                    case 2:
                        folder_id = results[-1]['folder']['id']
                        return enqueue_calls(*[('create_project', dict(name=f'Серия {number}', folderId=folder_id,
                                                                       scenes=[scene_input])) for number in (1, 2)])
                    case 3:
                        episodes.extend(results[-2:])
                        visual = dict(projectId=episodes[0]['projectId'], name='Лида', kind='Персонаж')
                        return enqueue_calls(('save_visual', visual | dict(lookName='Кадр', image=source)),
                                             ('save_visual', visual))
                    case 4:
                        self.assertEqual(results[-2]['status'], 422)
                        return enqueue_calls(('submit_jobs', dict(projectId=episodes[0]['projectId'], kind='image', operation='look',
                            model='gpt-image-2', visualId=results[-1]['visual']['id'], lookName='Главный образ',
                            description='Woman in a blue coat.', reference=source)))
                    case 5:
                        self.assertEqual(results[-1]['count'], 1)
                        return enqueue_calls(('wait_for_jobs', {'jobIds': results[-1]['ids']}))
                    case 6:
                        visual, look_job = results[-3]['visual'], results[-1]['jobs'][0]
                        self.assertEqual(look_job['status'], 'done')
                        raw_image = dict(projectId=episodes[0]['projectId'], visualId=visual['id'], lookId=look_job['id'], image=source)
                        return enqueue_calls(('save_visual', raw_image), *[('bind_visual', dict(
                            projectId=episode['projectId'], sceneId=episode['scenes'][0]['id'], revision=1,
                            sourceProjectId=episodes[0]['projectId'], visualId=visual['id'], lookId=look_job['id']))
                            for episode in episodes])
                    case 7:
                        self.assertEqual(results[-3]['status'], 422)
                        return enqueue_calls(*[('submit_jobs', dict(projectId=episode['projectId'], kind='image', model='gpt-image-2',
                                                                   linkFirstFrame=True)) for episode in episodes])
                    case 8:
                        return enqueue_calls(('wait_for_jobs', {'jobIds': [*results[-2]['ids'], *results[-1]['ids']]}))
                    case 9:
                        self.assertTrue(all(job['status'] == 'done' for job in results[-1]['jobs']), results[-1])
                        return answer('Созданы два выпуска. Образ Лиды сохранён и привязан к сценам. Кадры готовы.')
                raise AssertionError('Unexpected provider request')

            def generate(providers, row, context):
                native = row['value']['request']
                if row['value'].get('lookTarget'):
                    self.assertEqual(native['images'], [dict(media=dict(assetId=source.removeprefix('srv:')))])
                    self.assertIn('exactly three side-by-side views', native['prompt'])
                    self.assertIn('pure white background', native['prompt'])
                else:
                    self.assertTrue(native['images'], 'Frame generation must include the shared look.')
                    self.assertNotIn(dict(media=dict(assetId=source.removeprefix('srv:'))), native['images'])
                path = providers.media.temporary('.webp')
                shutil.copyfile(still, path)
                return {'image': providers.media.save(row['owner'], path, 'Кадр.webp', 'image/webp', {'width': 720, 'height': 405})}

            with patch.object(Providers, 'request', responses), patch.object(Providers, 'generate', generate), TestClient(app) as client:
                client.post('/api/session', json={})
                setup = client.put('/api/providers/settings', json={'assistantProvider': 'openrouter', 'openrouterKey': 'fixture-chat',
                                                                   'openaiKey': 'fixture-image'}).json()
                self.assertEqual(setup['assistant']['model'], 'openai/gpt-6.3-astra')
                self.assertNotIn('fixture-chat', json.dumps(setup))
                uploaded = client.post('/api/media', files={'file': ('Лида.webp', still.read_bytes(), 'image/webp')})
                uploaded.raise_for_status()
                source = 'srv:' + uploaded.json()['media']['assetId']
                prompt = dict(message=script, requestId=uid())
                queued = client.post('/api/assistant/turns', json=prompt)
                self.assertEqual(queued.status_code, 202, queued.text)
                self.assertEqual(client.post('/api/assistant/turns', json=prompt).json()['id'], queued.json()['id'])
                turn = self.until(client, lambda item: item['status'] in ('done', 'error'))
                self.assertEqual(turn['status'], 'done', turn)
                self.assertEqual(len(turn['projects']), 2)
                self.assertEqual(len(turn['jobIds']), 5)
                self.assertEqual(turn['message'], script)
                self.assertIn('Кадры готовы', turn['answer'])
                workspace = client.get('/api/workspace').json()['workspace']
                self.assertEqual(len(workspace['jobs']), 5)
                first, second = workspace['projects']
                self.assertEqual(len(first['visuals']), 1)
                self.assertNotEqual(first['visuals'][0]['looks'][0]['image'], source)
                self.assertEqual(second['folderId'], first['folderId'])
                self.assertEqual(second['visuals'][0]['sharedFrom'], dict(projectId=first['id'], visualId=first['visuals'][0]['id']))
                for project in workspace['projects']:
                    s = project['scenes'][0]
                    self.assertEqual(s['script'], scene_input['script'])
                    self.assertEqual(s['bindings'][project['visuals'][0]['id']], first['visuals'][0]['looks'][0]['id'])
                    self.assertTrue(all(frame['chosen'] for frame in s['keys'].values()))
                self.assertEqual(client.get('/api/v1/jobs/' + turn['id']).status_code, 404)

    def test_cancelling_in_flight_reply_prevents_its_edits(self):
        waiting, release = Event(), Event()

        def responses(*args, **kwargs):
            waiting.set()
            release.wait(5)
            return enqueue_calls(('create_folder', {'name': 'Остановленный запрос'}))

        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=True, manual_only=False))
            with patch.object(Providers, 'request', responses), TestClient(app) as client:
                client.post('/api/session', json={})
                client.put('/api/providers/settings', json={'openaiKey': 'fixture-chat'})
                job = client.post('/api/assistant/turns', json={'requestId': uid(), 'message': 'Создай папку'}).json()['id']
                try:
                    self.assertTrue(waiting.wait(3))
                    cancelled = client.post(f'/api/assistant/turns/{job}/cancel').json()
                    self.assertEqual(cancelled['status'], 'cancelled')
                finally:
                    release.set()
                deadline = time.monotonic() + 3
                while app.state.store.job(job)['lease'] and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertIsNone(app.state.store.job(job)['lease'])
                self.assertEqual(client.get('/api/v1/folders').json()['folders'], [])

    def test_followup_opens_script_and_image_while_waiting_and_supersedes_pending_edit(self):
        waiting, release = Event(), Event()
        script = 'Анна поднимается на крышу. Вдалеке гудит теплоход.'
        followup = 'Используй новую версию сценария и референс.'
        request_count = 0

        def responses(_, method, url, **kwargs):
            nonlocal request_count
            request_count += 1
            inputs = kwargs['json']['input']
            results = [json.loads(item['output']) for item in inputs if item.get('type') == 'function_call_output']
            if request_count == 1:
                return enqueue_calls(('submit_jobs', dict(projectId=project['projectId'], kind='image',
                    model='gpt-image-2', operation='single', sceneIds=[project['scenes'][0]['id']], slot='first')))
            if request_count == 2:
                return enqueue_calls(('wait_for_jobs', dict(jobIds=results[0]['ids'])), ('create_folder', {'name': 'Прежний план'}))
            if request_count == 3:
                self.assertTrue(results[1]['interruptedByUser'], results)
                self.assertTrue(results[2]['interruptedByUser'], results)
                self.assertNotIn(script, inputs[0]['content'])
                content = inputs[-1]['content']
                self.assertIn(followup, content[0]['text'])
                self.assertTrue(any(script in part.get('text', '') for part in content))
                self.assertTrue(any('srv:' + reference['assetId'] in part.get('text', '') for part in content))
                visual = next(part for part in content if part['type'] == 'input_image')
                with Image.open(io.BytesIO(base64.b64decode(visual['image_url'].split(',', 1)[1]))) as decoded:
                    self.assertEqual(decoded.format, 'JPEG')
                return enqueue_calls(('create_folder', {'name': 'Новый план'}))
            return answer('Учёл новый сценарий и референс.')

        def generate(providers, row, context):
            waiting.set()
            while not release.is_set():
                context.sleep(.25)
            image = providers.media.temporary('.webp')
            shutil.copyfile(still, image)
            return {'image': providers.media.save(row['owner'], image, 'Кадр.webp', 'image/webp')}

        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=True, manual_only=False))
            still = app.state.store.config.root / 'public/media/s1-a.webp'
            with patch.object(Providers, 'request', responses), patch.object(Providers, 'generate', generate), TestClient(app) as client:
                client.post('/api/session', json={})
                client.put('/api/providers/settings', json={'openaiKey': 'fixture-chat'})
                project = client.post('/api/v1/projects', json={'name': 'Фильм', 'scenes': [{'name': 'Начало', 'script': 'Первый план.'}]}).json()
                document = client.post('/api/media', files={'file': ('Сценарий.txt', script.encode(), 'text/plain')}).json()['media']
                with still.open('rb') as stream:
                    reference = client.post('/api/media', files={'file': ('Локация.webp', stream, 'image/webp')}).json()['media']
                started = client.post('/api/assistant/turns', json={'message': 'Начинай работу.', 'requestId': uid()}).json()
                try:
                    self.assertTrue(waiting.wait(4))
                    self.until(client, lambda item: item.get('progress') == 'Ожидает результаты генерации')
                    payload = dict(message=followup, attachments=[document, reference], requestId=uid())
                    appended = client.post('/api/assistant/turns', json=payload)
                    self.assertEqual(appended.status_code, 202, appended.text)
                    self.assertEqual(appended.json()['id'], started['id'])
                    replay = client.post('/api/assistant/turns', json=payload).json()
                    self.assertEqual(len(replay['followups']), 1)
                    finished = self.until(client, lambda item: item['status'] in ('done', 'error'))
                    self.assertEqual(finished['status'], 'done', finished)
                    self.assertEqual(finished['handledFollowups'], 1)
                    self.assertTrue(any('Новый план' in step['text'] for step in finished['activity']))
                    self.assertEqual([folder['name'] for folder in client.get('/api/v1/folders').json()['folders']], ['Новый план'])
                    self.assertEqual(client.get('/api/v1/jobs/' + finished['jobIds'][0]).json()['status'], 'running')
                finally:
                    release.set()
