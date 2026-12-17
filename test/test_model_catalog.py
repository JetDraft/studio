"""Migration, isolated provider profiles and tool-call transport."""
import base64
import io
import json
import ssl
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from PIL import Image

from server.app import create_app
from server.config import Config
from server.media import ffmpeg
from server.model_catalog import ACE_STEP, default_assistant, fresh, migrate, text_id
from server.providers import Providers
from server.runpod_image import FLUX3
from server.store import Store, blocks_generation, uid
from server.video_models import RUNPOD_H3, RUNPOD_H3_REFERENCES, RUNPOD_LTX, RUNPOD_WAN, VIDEO_MODELS
from server.voice_catalog import (ELEVEN_SPEECH_MODEL, REFERENCE_SPEECH_MODEL, RUNPOD_CHATTERBOX_MODEL, RUNPOD_ESPEECH_MODEL,
                                  RUNPOD_MINIMAX_MODEL, RUNPOD_QWEN_MODEL,
                                  RUNWARE_SPEECH_MODEL, RUNWARE_VOICE_DESCRIPTION_REJECTION, VOICE_DESIGN_MODELS)
from server.worker import Context


BASE = '/api/studio/settings'


def png():
    output = io.BytesIO()
    Image.new('RGB', (20, 20), 'brown').save(output, 'PNG')
    return output.getvalue()


class CatalogTest(unittest.TestCase):
    def test_astra_profiles_upgrade_existing_catalog_once_and_keep_explicit_roles(self):
        original = fresh({})
        original['assignments']['assistant'] = text_id('openai', 'gpt-6.2-sol')
        original['defaults']['assistantEffort'] = 'high'
        for provider in ('openai', 'openrouter'):
            del original['models'][default_assistant(provider)]
        upgraded = migrate(original, {})
        self.assertEqual(upgraded['assignments'], original['assignments'])
        self.assertEqual(upgraded['defaults'], original['defaults'])
        self.assertEqual(len(upgraded['models']), len(original['models']) + 2)
        for provider, prefix in [('openai', ''), ('openrouter', 'openai/')]:
            model = upgraded['models'][default_assistant(provider)]
            self.assertEqual((model['nativeId'], model['label']), (prefix + 'gpt-6.3-astra', 'GPT-6.3 Astra'))
            self.assertEqual(model['params']['efforts'], ['auto', 'low', 'medium', 'high', 'xhigh', 'max'])
            self.assertTrue(model['params']['tools'] and model['params']['vision'])
        upgraded['models'][default_assistant()]['label'] = 'Мой помощник'
        upgraded['models'][default_assistant('openrouter')].update(deleted=True, enabled=False)
        self.assertIs(migrate(upgraded, {}), upgraded)
        self.assertEqual(upgraded['models'][default_assistant()]['label'], 'Мой помощник')
        self.assertTrue(upgraded['models'][default_assistant('openrouter')]['deleted'])

    def studio(self, client):
        return client.get(BASE).raise_for_status().json()

    def modify(self, client, method, route, body):
        return client.request(method, BASE + route, json=dict(body, revision=self.studio(client)['revision'])).raise_for_status().json()

    def test_runpod_defaults_follow_the_operation_and_allow_explicit_alternatives(self):
        with tempfile.TemporaryDirectory() as directory, TestClient(
                create_app(Config(data=Path(directory), worker=False))) as client:
            client.post('/api/session', json={}).raise_for_status()
            client.put('/api/providers/settings', json=dict(openaiKey='fixture', runwareKey='fixture')).raise_for_status()
            for provider in ('runpod', 'runpod-bf16', 'runpod-flux3', 'runpod-qwen3-voicedesign', 'runpod-ace-step', 'runpod-espeech'):
                self.modify(client, 'PUT', '/providers/' + provider, dict(adapter='runpod', label=provider,
                            baseUrl='https://api.runpod.ai/v2/' + provider, key='fixture'))
            media = dict(videoModel=RUNPOD_H3, imageModel=FLUX3, speechModel=RUNPOD_MINIMAX_MODEL,
                         voicePresetModel=RUNPOD_MINIMAX_MODEL, voiceDesignModel=RUNPOD_QWEN_MODEL,
                         russianVoiceReferenceModel=RUNPOD_ESPEECH_MODEL, filmMusicModel=ACE_STEP)
            for path in ('/api/providers', '/api/v1/models?configuredOnly=true'):
                defaults = client.get(path).raise_for_status().json()['defaults']
                self.assertEqual({key: defaults[key] for key in media}, media)
                self.assertNotEqual(defaults['effectsModel'], ACE_STEP)
            for mode, expected in (('photo-prompt', RUNPOD_H3), ('photo-audio-prompt', RUNPOD_H3), ('photo-audio', RUNPOD_LTX)):
                query = dict(kind='video', workMode=mode, configuredOnly=True)
                catalog = client.get('/api/v1/models', params=query).raise_for_status().json()
                self.assertEqual(client.post('/api/v1/actions/list_models', json=query).raise_for_status().json(), catalog)
                self.assertEqual(catalog['defaults']['videoModel'], expected)
                self.assertEqual((catalog['scriptVideoLimits']['workMode'], catalog['scriptVideoLimits']['modelId']), (mode, expected))
                self.assertTrue(all(mode in model['workModes'] for model in catalog['catalog']['video']))
                project = client.post('/api/v1/projects', json=dict(name=mode, workMode=mode,
                                      scenes=[dict(name='Шорох', seconds=6, script='Листья шуршат.')])).raise_for_status().json()['project']
                self.assertEqual(project['videoModel'], expected, mode)
                scoped = client.get('/api/v1/models', params=dict(projectId=project['id'], kind='video', configuredOnly=True)).json()
                self.assertEqual((scoped['defaults']['workMode'], scoped['defaults']['videoModel']), (mode, expected))
            for mode in ('photo-video-prompt', 'photo-audio-video-prompt'):
                query = dict(projectId=project['id'], kind='video', workMode=mode, configuredOnly=True)
                catalog = client.get('/api/v1/models', params=query).raise_for_status().json()
                self.assertEqual(client.post('/api/v1/actions/list_models', json=query).raise_for_status().json(), catalog)
                self.assertEqual((catalog['defaults']['workMode'], catalog['scriptVideoLimits']['modelId']), (mode, RUNPOD_H3))
            saved = client.get('/api/v1/projects/' + project['id']).json()['project']
            self.assertEqual((saved['videoModel'], saved['workMode']), (RUNPOD_LTX, 'photo-audio'))
            effect = client.post('/api/v1/jobs/plan', json=dict(kind='audio', projectId=project['id'],
                                 sceneId=saved['scenes'][0]['id'])).raise_for_status().json()
            self.assertEqual((effect['count'], effect['rows'][0]['modelId'], effect['rows'][0]['provider']), (1, 'mirelo:1@1', 'runware'))
            data = self.modify(client, 'PUT', '/assignments', dict(assignments={'voice-design': RUNPOD_QWEN_MODEL,
                               'speech': RUNWARE_SPEECH_MODEL, 'look-image': 'gpt-image-2'}))
            qwen = next(item for item in data['models'] if item['id'] == RUNPOD_QWEN_MODEL)
            self.assertTrue({'voice-design', 'speech'} <= set(qwen['assignmentRoles']))
            defaults = client.get('/api/v1/models').raise_for_status().json()['defaults']
            self.assertEqual((defaults['speechModel'], defaults['imageModel']), (RUNWARE_SPEECH_MODEL, 'gpt-image-2'))
            self.modify(client, 'PATCH', '/providers/runpod-qwen3-voicedesign', dict(enabled=False))
            self.assertEqual(client.get('/api/providers').json()['defaults']['voiceDesignModel'], VOICE_DESIGN_MODELS['runware'][0])
            self.modify(client, 'PATCH', '/providers/runware', dict(enabled=False))
            self.assertEqual(client.get('/api/v1/models', params=query).json()['defaults']['videoModel'], RUNPOD_H3)
            self.modify(client, 'PATCH', '/providers/runpod', dict(enabled=False))
            unavailable = client.get('/api/v1/models', params=query).raise_for_status().json()
            self.assertEqual(unavailable['catalog']['video'], [])
            self.assertNotIn('videoModel', unavailable['defaults'])
            self.assertIsNone(unavailable['scriptVideoLimits'])

    def test_disabled_provider_and_model_leave_every_generation_catalog(self):
        with tempfile.TemporaryDirectory() as directory, TestClient(
                app := create_app(Config(data=Path(directory), worker=False, manual_only=False))) as client:
            client.post('/api/session', json={}).raise_for_status()
            provider_path = '/providers/runpod'
            model_path = '/models/' + RUNPOD_H3
            provider = dict(adapter='runpod', label='Runpod', baseUrl='https://api.runpod.ai/v2/video', key='fixture')
            self.modify(client, 'PUT', provider_path, provider)
            self.modify(client, 'PUT', '/providers/runware', dict(adapter='runware', label='Runware', key='fallback'))
            self.modify(client, 'PUT', '/assignments', dict(assignments={'video-default': RUNPOD_H3}))
            project = client.post('/api/v1/projects', json=dict(name='План', workMode='photo-prompt', videoModel=RUNPOD_H3,
                scenes=[dict(name='Окно', seconds=5, script='Rain on glass.')])).raise_for_status().json()
            body = dict(kind='video', operation='batch', projectId=project['projectId'])

            for path, hidden in ((provider_path, {RUNPOD_H3, RUNPOD_H3_REFERENCES}), (model_path, {RUNPOD_H3})):
                before = self.studio(client)['revision']
                self.modify(client, 'PATCH', path, dict(enabled=False))
                stale = client.patch(BASE + path, json=dict(revision=before, enabled=True))
                self.assertEqual(stale.status_code, 409)
                for uri in ('/api/providers', '/api/v1/models'):
                    catalog = client.get(uri).raise_for_status().json()
                    self.assertFalse(hidden & {model['id'] for model in catalog['catalog']['video']}, uri)
                    self.assertNotIn(catalog['defaults'].get('videoModel'), hidden)
                self.assertEqual(client.post('/api/v1/jobs/plan', json=dict(body, model=RUNPOD_H3)).status_code, 400)
                fallback = client.post('/api/v1/jobs/plan', json=body).raise_for_status().json()
                self.assertNotIn(fallback['video']['modelId'], hidden)
                revision = self.studio(client)['revision']
                self.assertEqual(client.put(BASE + '/assignments', json=dict(
                    revision=revision, assignments={'video-default': RUNPOD_H3})).status_code, 422)
                self.modify(client, 'PATCH', path, dict(enabled=True))
                restored = client.get('/api/providers').raise_for_status().json()
                self.assertEqual(restored['defaults']['videoModel'], RUNPOD_H3)
                self.assertTrue(all(model['configured'] for model in restored['catalog']['video'] if model['id'] in hidden))
            self.assertEqual(app.state.vault.catalog('owner')['providers']['runpod']['key'], 'fixture')

    def test_speech_assignment_uses_latest_ready_model_for_the_scene(self):
        with tempfile.TemporaryDirectory() as directory, TestClient(
                create_app(Config(data=Path(directory), worker=False, manual_only=False))) as client:
            client.post('/api/session', json={}).raise_for_status()
            self.modify(client, 'PUT', '/providers/runware', dict(adapter='runware', label='Runware', key='fixture'))
            self.modify(client, 'PUT', '/providers/fal', dict(adapter='fal', label='fal.ai', key='fixture'))
            self.modify(client, 'PUT', '/providers/runpod-qwen3-voicedesign', dict(
                adapter='runpod', label='Qwen', key='fixture', baseUrl='https://api.runpod.ai/v2/voice'))
            self.modify(client, 'PUT', '/providers/runpod-chatterbox-turbo', dict(
                adapter='runpod', label='Chatterbox', key='fixture', baseUrl='https://api.runpod.ai/v2/chatterbox-turbo'))
            for identifier in (ELEVEN_SPEECH_MODEL, RUNPOD_CHATTERBOX_MODEL, RUNPOD_QWEN_MODEL):
                self.modify(client, 'PUT', '/assignments', dict(assignments={'speech': identifier}))
            project = client.post('/api/v1/projects', json=dict(name='Речь', scenes=[
                dict(name='План', seconds=5, script='Нина говорит: «Заходи!»'),
            ])).raise_for_status().json()
            job = dict(kind='voiceover', operation='batch', projectId=project['projectId'], speechFirst=True,
                       targetLanguage='original', ambience=False, music=False)
            plan_url = '/api/v1/jobs/plan'

            for path in ('/models/' + RUNPOD_QWEN_MODEL, '/providers/runpod-qwen3-voicedesign'):
                response = self.modify(client, 'PATCH', path, dict(enabled=False))
                self.assertEqual(response['assignments']['speech'], RUNPOD_QWEN_MODEL)
                self.assertEqual(response['effectiveAssignments']['speech'], RUNPOD_CHATTERBOX_MODEL)
                for uri in ('/api/providers', '/api/v1/models'):
                    self.assertEqual(client.get(uri).json()['defaults']['speechModel'], RUNPOD_CHATTERBOX_MODEL)
                preview = client.post(plan_url, json=job).raise_for_status().json()
                self.assertEqual((preview['count'], preview['rows'][0]['modelId']), (1, ELEVEN_SPEECH_MODEL))
                explicit = client.post(plan_url, json=dict(job, speechModel=RUNPOD_QWEN_MODEL)).raise_for_status().json()
                self.assertEqual((explicit['count'], explicit['rows'][0]['modelId']), (0, RUNPOD_QWEN_MODEL))
                restored = self.modify(client, 'PATCH', path, dict(enabled=True))
                self.assertEqual(restored['effectiveAssignments']['speech'], RUNPOD_QWEN_MODEL)

            self.modify(client, 'PUT', '/providers/runpod-qwen3-voicedesign', dict(
                adapter='runpod', label='Qwen', key='', baseUrl='https://api.runpod.ai/v2/voice'))
            self.assertEqual(self.studio(client)['effectiveAssignments']['speech'], RUNPOD_CHATTERBOX_MODEL)
            self.modify(client, 'PATCH', '/models/' + ELEVEN_SPEECH_MODEL, dict(enabled=False))
            preview = client.post(plan_url, json=job).raise_for_status().json()
            self.assertEqual((preview['count'], preview['rows'][0]['modelId']), (1, RUNWARE_SPEECH_MODEL))

    def test_speech_reference_uses_the_selected_voice_and_an_independent_assignment(self):
        with tempfile.TemporaryDirectory() as directory, TestClient(
                app := create_app(Config(data=Path(directory), worker=False, manual_only=False))) as client:
            client.post('/api/session', json={}).raise_for_status()
            self.modify(client, 'PUT', '/providers/runpod-qwen3-voicedesign', dict(
                adapter='runpod', label='Qwen', key='fixture', baseUrl='https://api.runpod.ai/v2/voice'))
            self.modify(client, 'PATCH', '/providers/fal', dict(enabled=False))
            created = client.post('/api/v1/projects', json=dict(name='Речь по образцу', scenes=[
                dict(name='План', seconds=5, script='Нина говорит: «Заходи!»'),
                dict(name='Без имени в реплике', seconds=5, script='She says quietly in Russian «Заходи!»'),
            ])).raise_for_status().json()
            project = created['project']
            voiced, unnamed = created['scenes']
            wav = io.BytesIO()
            with wave.open(wav, 'wb') as stream:
                stream.setparams((1, 2, 48000, 0, 'NONE', ''))
                stream.writeframes(b'\x80\x01' * 48000)
            sample = client.post('/api/v1/media', files={'file': ('voice.wav', wav.getvalue(), 'audio/wav')}
                                 ).raise_for_status().json()['reference']
            action = '/api/v1/actions/save_visual'
            image = client.post('/api/v1/media', files={'file': ('nina.png', png(), 'image/png')}
                                ).raise_for_status().json()['reference']
            voice = dict(language='ru', sample=dict(url=sample, name='Образец'))
            visual = client.post(action, json=dict(projectId=project['id'], name='Нина', kind='Персонаж', voice=voice,
                                                  image=image, lookName='Образ')
                                 ).raise_for_status().json()['visual']
            client.post('/api/v1/actions/bind_visual', json=dict(projectId=project['id'], sceneId=unnamed['id'],
                revision=unnamed['revision'], visualId=visual['id'], lookId=visual['looks'][0]['id'])).raise_for_status()
            job = dict(kind='voiceover', operation='batch', projectId=project['id'], speechFirst=True, targetLanguage='original',
                       speechModel=RUNPOD_QWEN_MODEL, ambience=False, music=False, sceneIds=[voiced['id']])
            plan_url = '/api/v1/jobs/plan'
            preview = client.post(plan_url, json=job).raise_for_status().json()
            self.assertEqual(preview['count'], 0)
            self.assertEqual(preview['rows'][0]['reason'], 'Подключите модель озвучки по образцу')
            preview = client.post(plan_url, json=dict(job, sceneIds=[unnamed['id']])).raise_for_status().json()
            self.assertEqual(preview['count'], 1)

            character = dict(projectId=project['id'], visualId=visual['id'])
            client.post(action, json=dict(character, voice=dict(voice, preset='Russian_BrightHeroine'))).raise_for_status()
            self.assertEqual(client.post(plan_url, json=job).raise_for_status().json()['count'], 1)
            client.post(action, json=dict(character, voice=voice)).raise_for_status()

            response = self.modify(client, 'POST', '/providers', dict(adapter='fal', label='Запасной fal', key='fixture'))
            provider = next(item['id'] for item in response['providers'] if item['label'] == 'Запасной fal')
            response = self.modify(client, 'POST', '/models', dict(providerId=provider, label='Запасная речь по образцу',
                kind='audio', templateId=REFERENCE_SPEECH_MODEL, nativeId=REFERENCE_SPEECH_MODEL))
            model = response['effectiveAssignments']['voice-reference']
            self.assertNotEqual(model, REFERENCE_SPEECH_MODEL)
            preview = client.post(plan_url, json=job).raise_for_status().json()
            self.assertEqual(preview['count'], 1)
            receipt = client.post('/api/v1/jobs', json=dict(job, planToken=preview['token'], requestId=uid())
                                  ).raise_for_status().json()
            profiles = app.state.store.job(receipt['ids'][0])['value']['inferenceProfiles']
            self.assertEqual((profiles['voice-reference']['id'], profiles['speech']['id']), (model, RUNPOD_QWEN_MODEL))

    def test_runpod_shared_balance_uses_only_enabled_connections(self):
        with tempfile.TemporaryDirectory() as directory, TestClient(
                create_app(Config(data=Path(directory), worker=False, manual_only=False))) as client:
            client.post('/api/session', json={}).raise_for_status()
            for identifier, key in (('runpod', 'video-key'), ('runpod-chatterbox-turbo', 'speech-key')):
                self.modify(client, 'PUT', '/providers/' + identifier, dict(adapter='runpod', label=identifier,
                    baseUrl='https://api.runpod.ai/v2/' + identifier, key=key))
            calls = []

            def request(_, method, url, *, headers, **kwargs):
                self.assertEqual((method, url), ('GET', 'https://api.runpod.io/v2/billing/balance'))
                calls.append(headers['Authorization'].removeprefix('Bearer '))
                if calls[-1] == 'video-key':
                    error = RuntimeError('403')
                    error.provider_status = 403
                    raise error
                return httpx.Response(200, json=dict(balanceAmount=9.43, billingMode='PREPAID'))

            with patch.object(Providers, 'request', request):
                for disabled, visible, expected in (
                    (None, 'runpod', ['video-key', 'speech-key']),
                    ('runpod', 'runpod-chatterbox-turbo', ['speech-key']),
                ):
                    if disabled:
                        self.modify(client, 'PATCH', '/providers/' + disabled, dict(enabled=False))
                    rows = client.get('/api/providers').raise_for_status().json()['balanceProviders']
                    balances = client.get('/api/balances').raise_for_status().json()['items']
                    for items in (rows, balances):
                        self.assertEqual([item['id'] for item in items
                                         if item['id'] in ('runpod', 'runpod-chatterbox-turbo')], [visible])
                    self.assertEqual(next(item['remaining'] for item in balances if item['id'] == visible), 9.43)
                    self.assertEqual(calls, expected)
                    calls.clear()
                self.modify(client, 'PATCH', '/providers/runpod-chatterbox-turbo', dict(enabled=False))
                rows = client.get('/api/balances').raise_for_status().json()['items']
                self.assertFalse(any(item['id'] in ('runpod', 'runpod-chatterbox-turbo') for item in rows))
                self.assertEqual(calls, [])

    def test_disabling_distinguishes_active_jobs_from_old_provider_errors(self):
        with tempfile.TemporaryDirectory() as directory, TestClient(
                app := create_app(Config(data=Path(directory), worker=False, manual_only=False))) as client:
            client.post('/api/session', json={}).raise_for_status()
            model = VOICE_DESIGN_MODELS['runware'][0]
            rejected = dict(id=uid(), kind='voice-sample', status='error', provider='runware', spec={'model': model},
                            submissionAttempted=True, submissionState='accepted', providerTaskId=uid(),
                            error='Провайдер ответил HTTP 400. ' + RUNWARE_VOICE_DESCRIPTION_REJECTION)
            unknown = dict(id=uid(), kind='image', status='error', provider='openai', spec={'model': 'gpt-image-2'},
                           submissionAttempted=True, submissionState='uncertain')
            with app.state.store.transaction() as db:
                for job in (rejected, unknown):
                    db.execute('INSERT INTO jobs(id,owner,state,document,created) VALUES(?,?,?,?,?)',
                               (job['id'], 'owner', job['status'], json.dumps(job), 1))

            for path in ('/providers/runware', '/models/' + model, '/providers/openai'):
                self.modify(client, 'PATCH', path, dict(enabled=False))
                self.modify(client, 'PATCH', path, dict(enabled=True))
            self.assertTrue(blocks_generation(app.state.store.job(unknown['id'])['value']))
            self.assertEqual(client.delete(BASE + '/providers/openai', params={
                'revision': self.studio(client)['revision']}).status_code, 409)

            for changes, warning in (
                (dict(status='queued'), 'Подключение используется в очереди.'),
                (dict(status='error', error='Временный обрыв связи.'), 'Подключение нужно для незавершённого запроса.'),
            ):
                job = rejected | changes
                with app.state.store.transaction() as db:
                    db.execute('UPDATE jobs SET state=?,document=? WHERE id=?',
                               (job['status'], json.dumps(job), job['id']))
                response = client.patch(BASE + '/providers/runware', json=dict(
                    revision=self.studio(client)['revision'], enabled=False))
                self.assertEqual(response.status_code, 409)
                self.assertIn(warning, response.json()['detail'])

    def test_disabled_host_model_is_hidden_from_runtime_capabilities(self):
        runtime = dict(analysisPython='python', splitterRoot='splitter', visionRuntime='vision', speechModel='whisper')
        with tempfile.TemporaryDirectory() as directory, TestClient(
                app := create_app(Config(data=Path(directory), runtime=runtime, worker=False, manual_only=False))) as client:
            client.post('/api/session', json={}).raise_for_status()
            self.modify(client, 'PATCH', '/models/local/faster-whisper', dict(enabled=False))
            for uri in ('/api/providers', '/api/v1/models'):
                flags = client.get(uri).raise_for_status().json()['analysis']
                self.assertEqual({key: flags[key] for key in ('configured', 'vision', 'speech')},
                                 dict(configured=True, vision=True, speech=False))
            self.assertNotIn('speechModel', app.state.media.runtime_for('owner'))
            self.modify(client, 'PATCH', '/providers/local', dict(enabled=False))
            self.assertFalse(self.studio(client)['hostAvailable']['splitter'])
            self.assertNotIn('local/animatic', {item['id'] for item in
                client.get('/api/v1/models').raise_for_status().json()['catalog']['video']})
            self.modify(client, 'PATCH', '/providers/local', dict(enabled=True))
            self.assertTrue(self.studio(client)['hostAvailable']['splitter'])
            self.assertFalse(self.studio(client)['hostAvailable']['transcription'])

    def test_runpod_flux3_assignment_generates_frames_and_reference_looks(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Config(data=Path(directory), worker=True, manual_only=False))
            endpoint = 'https://api.runpod.ai/v2/fixture-flux3'
            output = base64.b64encode(png()).decode('ascii')
            graphs = []

            def remote(_, method, address, **options):
                self.assertEqual(options['headers']['Authorization'], 'Bearer fixture-flux3')
                if method == 'POST':
                    self.assertEqual(address, endpoint + '/run')
                    payload = options['json']['input']
                    graph = payload['workflow']
                    graphs.append(graph)
                    self.assertEqual(graph['1']['inputs']['unet_name'], 'flux3-image-klein-int8-convrot.safetensors')
                    self.assertEqual(graph['7']['inputs']['steps'], 16)
                    if len(graphs) == 1:
                        self.assertEqual(payload['images'], [])
                        self.assertNotIn('11', graph)
                    else:
                        reference, = payload['images']
                        self.assertRegex(reference['name'], r'^flux3-reference-[a-f0-9-]{36}\.jpg$')
                        self.assertTrue(base64.b64decode(reference['image']).startswith(b'\xff\xd8'))
                        self.assertEqual(graph['21']['inputs']['image'], reference['name'])
                        self.assertEqual(graph['11']['inputs']['images.image0'], ['21', 0])
                        self.assertEqual(graph['7']['inputs']['positive'], ['11', 0])
                    return httpx.Response(200, json=dict(id=f'fixture-image-{len(graphs)}', status='IN_QUEUE'))
                remote_id = f'fixture-image-{len(graphs)}'
                self.assertEqual((method, address), ('GET', endpoint + '/status/' + remote_id))
                return httpx.Response(200, json=dict(id=remote_id, status='COMPLETED',
                    output=dict(images=[dict(filename='result.png', image=output)])))

            with patch.object(Providers, 'request', remote), TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                pending = next(model for model in self.studio(client)['models'] if model['id'] == FLUX3)
                self.assertFalse(pending['configured'])
                configured = self.modify(client, 'PUT', '/providers/runpod-flux3',
                    dict(adapter='runpod', label='Runpod · FLUX.3', baseUrl=endpoint, key='fixture-flux3'))
                active = next(model for model in configured['models'] if model['id'] == FLUX3)
                self.assertTrue(active['configured'])
                self.assertEqual((active['kind'], active['providerId']), ('image', 'runpod-flux3'))
                self.modify(client, 'PUT', '/assignments', {'assignments': {'look-image': FLUX3}})
                created = client.post('/api/v1/projects', json=dict(name='FLUX.3', aspectRatio='9:16',
                    scenes=[dict(name='У окна', script='Алёна смотрит в окно.')])).raise_for_status().json()
                project, scene = created['projectId'], created['scenes'][0]['id']
                reference = client.post('/api/v1/media', files={'file': ('look.png', png(), 'image/png')}).raise_for_status().json()['reference']

                def generate(operation, **fields):
                    body = dict(kind='image', operation=operation, projectId=project, **fields)
                    plan = client.post('/api/v1/jobs/plan', json=body).raise_for_status().json()
                    self.assertEqual(plan['count'], 1, plan)
                    job_id, = client.post('/api/v1/jobs', json=dict(body, planToken=plan['token'],
                                          requestId=uid())).raise_for_status().json()['ids']
                    deadline = time.monotonic() + 12
                    while time.monotonic() < deadline:
                        job = app.state.store.job(job_id)['value']
                        if job['status'] in ('done', 'error', 'stale'):
                            break
                        time.sleep(.05)
                    self.assertEqual(job['status'], 'done', job.get('error'))
                    self.assertEqual((job['request']['model'], job['submissionState']), (FLUX3, 'completed'))
                    return job['output']

                frame = generate('single', sceneIds=[scene], slot='first')
                look = generate('look', objectKind='Персонаж', objectName='Алёна', lookName='Основной образ', reference=reference)
                saved, shot = app.state.store.scene('owner', project, scene)
                self.assertEqual((shot['keys']['first']['image'], saved['visuals'][0]['looks'][0]['image']), (frame, look))
                latent = graphs[0]['6']['inputs']
                self.assertEqual((latent['width'], latent['height']), (720, 1280))
                self.assertEqual(len(graphs), 2)

    def test_runpod_bf16_uses_video_without_speech_and_ignores_muted_references(self):
        from server.runpod_bf16 import workflow

        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Config(data=Path(directory), worker=False, manual_only=False))
            with TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                endpoint = 'https://api.runpod.ai/v2/fixture-bf16'
                self.modify(client, 'PUT', '/providers/runpod-bf16', dict(adapter='runpod', label='Runpod · RTX PRO 6000',
                            baseUrl=endpoint, key='fixture'))
                data = client.get('/api/providers').raise_for_status().json()
                models = {model['id']: model for model in data['catalog']['video']}
                self.assertTrue(all(models[model]['configured'] for model in (RUNPOD_WAN, RUNPOD_LTX)))
                self.assertEqual(models[RUNPOD_LTX]['gpu']['usdPerHour'], 3.69)
                self.assertTrue(models[RUNPOD_LTX]['modelAudio']['default'])
                self.assertNotIn('modelAudio', models[RUNPOD_WAN])
                action = 'София бежит по коридору и кричит «За мной!». Камера отъезжает и поднимается во время реплики.'
                created = client.post('/api/v1/projects', json=dict(name='LTX', workMode='photo-audio-prompt',
                    videoModel=RUNPOD_LTX, aspectRatio='9:16', resolution='720p',
                    scenes=[dict(name='Реплика', seconds=4, script=action)])).raise_for_status().json()
                scene = created['scenes'][0]
                project_id = created['projectId']
                client.post('/api/v1/actions/set_keyframe', json=dict(projectId=project_id, sceneId=scene['id'],
                    revision=scene['revision'], slot='first', image='/media/s1-a.webp', chosen=True)).raise_for_status()
                store = app.state.store
                body = dict(kind='video', operation='single', projectId=project_id, sceneIds=[scene['id']], useAudioReference=True)

                def enqueue():
                    preview = client.post('/api/v1/jobs/plan', json=body).raise_for_status().json()
                    self.assertEqual(preview['count'], 1, preview)
                    job_id, = client.post('/api/v1/jobs', json=dict(body, planToken=preview['token'],
                                          requestId=uid())).raise_for_status().json()['ids']
                    return store.job(job_id)['value']

                silent = enqueue()
                self.assertNotIn('referenceAudio', silent['request'])
                sent = silent['request']['prompt']
                self.assertTrue(sent.startswith(action + '\n'))
                self.assertIn('Use the supplied image as the opening frame.', sent)
                self.assertNotIn('Keep the mouth', sent)
                client.post('/api/jobs/' + silent['id'] + '/cancel', json={}).raise_for_status()
                snapshot = client.get('/api/workspace').raise_for_status().json()
                project = snapshot['workspace']['projects'][0]
                project['scenes'][0]['mix']['voice'].update(url='/media/s1-a.mp4', gain=1, muted=False)
                project['audioMuted'] = {'voice': True}
                client.put('/api/workspace', json=snapshot).raise_for_status()
                muted = enqueue()
                self.assertNotIn('referenceAudio', muted['request'])
                for template, audio in ((RUNPOD_WAN, None), (RUNPOD_LTX, None), (RUNPOD_LTX, 'reference.wav')):
                    graph, size = workflow(template, muted['request'], ['opening.jpg'], audio, seed=42)
                    names = {entry['class_type'] for entry in graph.values()}
                    self.assertEqual(size, [720, 1280])
                    self.assertEqual('LoadAudio' in names, bool(audio))
                    self.assertTrue({'LoadImage', 'UNETLoader', 'SaveVideo'}.issubset(names))
                    if template == RUNPOD_LTX and not audio:
                        positive = next(entry['inputs']['text'] for entry in graph.values() if entry['class_type'] == 'CLIPTextEncode')
                        self.assertEqual(positive, sent)
                        self.assertIn('LTXVEmptyLatentAudio', names)

    def test_runpod_ltx_without_frames_builds_text_and_audio_workflows(self):
        from server.runpod_video import prepare

        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Config(data=Path(directory), worker=False, manual_only=False))
            store, vault = app.state.store, app.state.vault
            with TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                self.modify(client, 'PUT', '/providers/runpod-bf16', dict(adapter='runpod', label='Runpod · RTX PRO 6000',
                            baseUrl='https://api.runpod.ai/v2/fixture-bf16', key='fixture'))
                with store.transaction() as db:
                    settings = vault.catalog('owner', db)
                    params = settings['models'][RUNPOD_LTX]['params']
                    params.pop('audioReferenceWithoutFrames')
                    params['modes'].remove('text-to-video')
                    params['workModes'].remove('photo-audio')
                    params.pop('lastFrame')
                    params['maxImages'] = 1
                    params['maxSeconds'] = 8
                    vault.save_catalog('owner', settings, db)
                models = client.get('/api/providers').raise_for_status().json()['catalog']['video']
                ltx = next(model for model in models if model['id'] == RUNPOD_LTX)
                self.assertTrue(ltx['configured'] and ltx['audioReferenceWithoutFrames'])
                self.assertIn('text-to-video', ltx['modes'])
                self.assertIn('photo-audio', ltx['workModes'])
                self.assertEqual((ltx['maxImages'], ltx['visualRefs']), (2, 0))
                self.assertEqual(ltx['maxSeconds'], 8)

                created = client.post('/api/v1/projects', json=dict(name='LTX', workMode='photo-audio-prompt',
                    videoModel=RUNPOD_LTX, aspectRatio='9:16', resolution='720p',
                    scenes=[dict(name='Коридор', seconds=6, script='София бежит, камера отъезжает.')])).raise_for_status().json()
                project_id, scene_id = created['projectId'], created['scenes'][0]['id']
                snapshot = client.get('/api/workspace').raise_for_status().json()
                shot = snapshot['workspace']['projects'][0]['scenes'][0]
                shot['middleKeys'] = []
                shot['mix']['voice'].update(url='/media/s1-a.mp4', gain=1, muted=False)
                client.put('/api/workspace', json=snapshot).raise_for_status()

                body = dict(kind='video', operation='single', projectId=project_id, sceneIds=[scene_id], model=RUNPOD_LTX)
                preview = client.post('/api/v1/jobs/plan', json=dict(body, operation='batch',
                    useAudioReference=False)).raise_for_status().json()
                self.assertEqual(preview['count'], 1, preview)
                engine = Providers(store, app.state.media, vault)
                for use_audio, mode, sound in ((False, 'text-to-video', True), (False, 'text-to-video', False),
                                               (True, 'reference-to-video', False)):
                    request = dict(body, useAudioReference=use_audio, audio=sound)
                    preview = client.post('/api/v1/jobs/plan', json=request).raise_for_status().json()
                    self.assertEqual(preview['count'], 1, preview)
                    job_id, = client.post('/api/v1/jobs', json=dict(request, planToken=preview['token'],
                                          requestId=uid())).raise_for_status().json()['ids']
                    queued = store.job(job_id)
                    native = queued['value']['request']
                    self.assertEqual((native['mode'], native['images']), (mode, []))
                    self.assertEqual('referenceAudio' in native, use_audio)
                    self.assertEqual(native.get('audio'), None if use_audio else sound)
                    self.assertNotIn('Use the supplied image', native['prompt'])
                    context = Mock(spec=Context)
                    context.state.return_value = queued['value']
                    payload = prepare(engine, queued, context, native)['input']
                    names = {node['class_type'] for node in payload['workflow'].values()}
                    self.assertTrue({'EmptyLTXVLatentVideo', 'SamplerCustomAdvanced', 'SaveVideo'}.issubset(names))
                    self.assertTrue(names.isdisjoint(('LoadImage', 'LTXVImgToVideoInplace')))
                    self.assertEqual(('LoadAudio' in names, 'LTXVAudioVAEDecode' in names), (use_audio, sound))
                    self.assertEqual(len(payload['images']), int(use_audio))
                    client.post('/api/jobs/' + job_id + '/cancel', json={}).raise_for_status()

                snapshot = client.get('/api/workspace').raise_for_status().json()
                snapshot['workspace']['projects'][0]['workMode'] = 'photo-prompt'
                client.put('/api/workspace', json=snapshot).raise_for_status()
                preview = client.post('/api/v1/jobs/plan', json=body).raise_for_status().json()
                self.assertEqual(preview['count'], 1, preview)
                preview = client.post('/api/v1/jobs/plan', json=dict(body, model=RUNPOD_WAN)).raise_for_status().json()
                self.assertEqual(preview['count'], 0, preview)

    def test_runpod_bf16_keyframes_voice_and_appearance_through_the_queue(self):
        from server.runpod_video import prepare

        with tempfile.TemporaryDirectory() as directory, TestClient(
                app := create_app(Config(data=Path(directory), worker=False, manual_only=False))) as client:
            client.post('/api/session', json={}).raise_for_status()
            self.modify(client, 'PUT', '/providers/runpod-bf16', dict(adapter='runpod', label='Runpod',
                        baseUrl='https://api.runpod.ai/v2/test-bf16', key='fixture'))
            action = 'Камера отъезжает, пока Алекс говорит. Алекс берёт письмо со стола.'
            opening_direction = 'Стол и рука в одном кадре.'
            closing_direction = 'Письмо уже в руке Алекса, стол остаётся в кадре.'
            created = client.post('/api/v1/projects', json=dict(name='Кадры', workMode='photo-prompt', videoModel=RUNPOD_WAN,
                aspectRatio='9:16', resolution='480p', scenes=[dict(name='План', seconds=2.5, script=action,
                firstPrompt=opening_direction, lastPrompt=closing_direction)])).raise_for_status().json()
            pid, sid = created['projectId'], created['scenes'][0]['id']
            wav = io.BytesIO()
            with wave.open(wav, 'wb') as stream:
                stream.setparams((1, 2, 48000, 0, 'NONE', ''))
                stream.writeframes(b'\x80\x01' * 60000)
            voice = client.post('/api/v1/media', files={'file': ('voice.wav', wav.getvalue(), 'audio/wav')}).json()['reference']
            engine = Providers(app.state.store, app.state.media, app.state.vault)
            opening, closing = '/media/s1-a.webp', '/media/s2-a.webp'
            for model, work, first, last, use_voice, script, allowed in (
                (RUNPOD_WAN, 'photo-prompt', opening, '', True, action, True),
                (RUNPOD_WAN, 'photo-prompt', opening, closing, True, action, True),
                (RUNPOD_WAN, 'photo-prompt', '', closing, True, action, False),
                (RUNPOD_LTX, 'photo-audio-prompt', opening, '', True, action, True),
                (RUNPOD_LTX, 'photo-audio-prompt', '', '', True, action, True),
                (RUNPOD_LTX, 'photo-audio-prompt', opening, closing, True, action, True),
                (RUNPOD_LTX, 'photo-audio-prompt', '', closing, False, action, True),
                (RUNPOD_LTX, 'photo-audio-prompt', '', '', True, '', True),
                (RUNPOD_LTX, 'photo-audio', '', '', True, '', True),
                (RUNPOD_LTX, 'photo-audio', '', '', False, action, False),
            ):
                with self.subTest(model=model, work=work, first=first, last=last, voice=use_voice):
                    snap = client.get('/api/workspace').json()
                    project = snap['workspace']['projects'][0]
                    project.update(workMode=work, videoModel=model)
                    shot = project['scenes'][0]
                    shot.update(script=script, middleKeys=[], frameReferences=[
                        dict(label='Костюм', image='/media/s3-a.webp', target='scene'),
                        dict(label='Место', image='/media/s4-a.webp', target='first')])
                    shot['keys']['first'].update(image=first, chosen=bool(first))
                    shot['keys']['last'].update(image=last, chosen=bool(last))
                    for item in shot['keys'].values():
                        item.pop('appearance', None)
                    shot['mix']['voice'].update(url=voice, muted=False, gain=1)
                    client.put('/api/workspace', json=snap).raise_for_status()
                    body = dict(kind='video', operation='single', model=model, projectId=pid, sceneId=sid, useAudioReference=use_voice)
                    if allowed:
                        incomplete = client.post('/api/v1/jobs/plan', json=body).raise_for_status().json()
                        self.assertEqual(incomplete['count'], 0)
                        self.assertTrue(incomplete['rows'][0]['needsVisualKeyframe'])
                        snap = client.get('/api/workspace').json()
                        shot = snap['workspace']['projects'][0]['scenes'][0]
                        if first or last:
                            prepared = shot['keys']['first' if first else 'last']
                            prepared['appearance'] = dict(image=prepared['image'], refs=['/media/s3-a.webp'], style='model-default')
                        else:
                            # The audio-only cases have no keyframe to carry a scene reference.
                            shot['frameReferences'] = [r for r in shot['frameReferences'] if r['target'] != 'scene']
                        client.put('/api/workspace', json=snap).raise_for_status()
                    plan = client.post('/api/v1/jobs/plan', json=body).raise_for_status().json()
                    self.assertEqual(plan['count'], int(allowed), plan['rows'])
                    if not allowed:
                        continue
                    job_id, = client.post('/api/v1/jobs', json=dict(body, planToken=plan['token'], requestId=uid())).json()['ids']
                    row = app.state.store.job(job_id)
                    req = row['value']['request']
                    self.assertEqual([im['media']['publicPath'] for im in req['images']], [x[1:] for x in (first,last) if x])
                    self.assertFalse(req.get('visualReferences'))
                    audio = model == RUNPOD_LTX and use_voice
                    self.assertEqual(bool(req.get('referenceAudio')), audio)
                    self.assertEqual(req['durationMs'], 1250 if work == 'photo-audio' else 2500)
                    context = Mock(spec=Context)
                    context.state.return_value = row['value']
                    payload = prepare(engine, row, context, req)['input']
                    graph = payload['workflow']
                    def nodes(kind):
                        return [n['inputs'] for n in graph.values() if n['class_type'] == kind]
                    self.assertEqual(len(payload['images']), len(req['images']) + int(audio))
                    self.assertEqual(nodes('CLIPTextEncode')[0]['text'], req['prompt'])
                    prompt = req['prompt']
                    if work == 'photo-audio':
                        self.assertNotIn(opening_direction, prompt)
                        self.assertNotIn(closing_direction, prompt)
                    else:
                        first_direction = 'At the start of the shot: ' + opening_direction
                        last_direction = 'By the end of the shot: ' + closing_direction
                        self.assertLess(prompt.index(first_direction), prompt.index(last_direction))
                        if script:
                            self.assertTrue(prompt.startswith(action))
                        if audio:
                            self.assertLess(prompt.index(last_direction), prompt.index('supplied voice recording'))
                    self.assertEqual('supplied voice recording' in prompt, audio)
                    self.assertEqual(bool(nodes('LoadAudio')), audio)
                    if model == RUNPOD_WAN:
                        conditioning, = nodes('WanFirstLastFrameToVideo' if last else 'WanImageToVideo')
                        self.assertEqual((conditioning['width'], conditioning['height']), (480, 832))
                        sides = ('start_image', 'end_image') if last else ('start_image',)
                        self.assertEqual([graph[conditioning[side][0]]['inputs']['image'] for side in sides],
                                         [item['name'] for item in payload['images']])
                        self.assertEqual([(s['start_at_step'],s['end_at_step']) for s in nodes('KSamplerAdvanced')], [(0,11),(11,40)])
                    elif last:
                        guides = nodes('LTXVAddGuide')
                        self.assertEqual([g['frame_idx'] for g in guides], [0,59] if first else [59])
                        self.assertEqual(nodes('VAEDecodeTiled')[0]['samples'][1], 2)
                        self.assertEqual(nodes('ImageFromBatch')[0]['length'], 60)
                        self.assertEqual(bool(nodes('LTXVAudioVAEDecode')), not audio)
                    if audio:
                        self.assertNotIn('audio', nodes('CreateVideo')[0])
                        data = base64.b64decode(payload['images'][-1]['image'])
                        with wave.open(io.BytesIO(data)) as ref:
                            self.assertGreater(ref.getnframes(), 60000)
                            self.assertTrue(any(ref.readframes(60000)))
                            self.assertFalse(any(ref.readframes(ref.getnframes())))
                    client.post('/api/jobs/' + job_id + '/cancel', json={}).raise_for_status()

    def test_wan_screens_visible_action_and_ltx_preserves_spoken_words(self):
        from server.studio import bf16_prompt

        cue = dict(start=.3, end=1.6, kind='speech', speaker='on', character='pavel', text='Пошлите танцевать!')
        scene = dict(seconds=3, script='Павел — Пошлите танцевать! Павел отодвигает стул.\n'
                     'Павел: держится за спинку.\n'
                     'Камера отъезжает. На вывеске видно «Кафе».',
                     dialogue=dict(cues=[cue]), bindings={}, keys=dict(first=dict(chosen=True, prompt='Side view.')))
        project = dict(workMode='photo-prompt', visuals=[
            dict(id='local-pavel', name='Павел', kind='Персонаж', looks=[], sharedFrom=dict(visualId='pavel'))])
        def prompt(template, recording=None):
            return bf16_prompt(project, scene, template, '', 3, 2, False, None, recording)
        wan = prompt(RUNPOD_WAN)
        self.assertTrue(wan.startswith('Павел отодвигает стул.'))
        self.assertIn('Павел: держится за спинку.', wan)
        self.assertIn('Камера отъезжает. На вывеске видно «Кафе».', wan)
        self.assertIn('Side view.', wan)
        self.assertIn('Павел speaks from 0.30 to 1.60 seconds', wan)
        self.assertNotIn(cue['text'], wan)
        self.assertIn(cue['text'], prompt(RUNPOD_LTX))
        project['workMode'] = 'photo-audio'
        uploaded = prompt(RUNPOD_LTX, dict(lines=[]))
        self.assertNotIn(cue['text'], uploaded)
        self.assertIn('in time with the recording', uploaded)

    def test_runpod_stores_one_submission_and_imports_the_vertical_take_after_poll_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Config(data=Path(directory), worker=True, manual_only=False)
            app = create_app(config)
            endpoint = 'https://api.runpod.ai/v2/fixture-endpoint'
            clip = config.data / 'runpod.mp4'
            ffmpeg(['-f', 'lavfi', '-i', 'color=s=480x832:r=24', '-frames:v', 124, '-c:v', 'libx264', clip])
            output = base64.b64encode(clip.read_bytes()).decode('ascii')
            requests = []

            def remote(_, method, address, **options):
                self.assertEqual(options['headers']['Authorization'], 'Bearer fixture-runpod')
                requests.append((method, address))
                if method == 'POST':
                    self.assertEqual(address, endpoint + '/run')
                    self.assertTrue(options['headers']['X-Request-ID'])
                    payload = options['json']['input']
                    conditioning = payload['workflow']['6']['inputs']
                    self.assertEqual((conditioning['width'], conditioning['height'], conditioning['length']), (480, 832, 124))
                    self.assertIn('first_frame', conditioning)
                    self.assertTrue(payload['images'][0]['image'])
                    return httpx.Response(200, json=dict(id='fixture-job-u1', status='IN_QUEUE'))
                self.assertEqual(address, endpoint + '/status/fixture-job-u1')
                if len(requests) == 2:
                    raise httpx.ReadError('temporary disconnect')
                if len(requests) == 3:
                    raise ssl.SSLError(ssl.SSL_ERROR_SSL, '[SSL: TLSV1_ALERT_PROTOCOL_VERSION] tlsv1 alert protocol version')
                return httpx.Response(200, json=dict(id='fixture-job-u1', status='COMPLETED',
                    output=dict(images=[dict(filename='result.mp4', type='base64', data=output)])))

            with patch.object(Providers, 'request', remote), patch.object(Context, 'sleep', lambda context, _: context.check()), TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                provider = dict(adapter='runpod', label='Runpod', baseUrl=endpoint, key='fixture-runpod')
                rejected = client.put(BASE + '/providers/runpod', json=dict(provider, revision=self.studio(client)['revision'],
                                      baseUrl='https://elsewhere.example/v2/fixture-endpoint'))
                self.assertEqual(rejected.status_code, 422)
                data = self.modify(client, 'PUT', '/providers/runpod', provider)
                self.assertNotIn('fixture-runpod', json.dumps(data))
                self.assertTrue(next(model for model in data['models'] if model['id'] == RUNPOD_H3)['configured'])
                created = client.post('/api/v1/projects', json=dict(name='H3', workMode='photo-prompt', videoModel=RUNPOD_H3,
                    aspectRatio='9:16', resolution='480p', scenes=[dict(name='Окно', seconds=5, script='Rain on glass.')])).raise_for_status().json()
                scene = created['scenes'][0]
                client.post('/api/v1/actions/set_keyframe', json=dict(projectId=created['projectId'], sceneId=scene['id'],
                    revision=scene['revision'], slot='first', image='/media/s1-a.webp', chosen=True)).raise_for_status()
                body = dict(kind='video', operation='single', projectId=created['projectId'], sceneIds=[scene['id']])
                plan = client.post('/api/v1/jobs/plan', json=body).raise_for_status().json()
                self.assertIsNone(plan['rows'][0]['quote']['amount'])
                job_id, = client.post('/api/v1/jobs', json=dict(body, planToken=plan['token'], requestId=uid())).raise_for_status().json()['ids']
                deadline = time.monotonic() + 12
                while time.monotonic() < deadline:
                    job = client.get('/api/jobs/' + job_id).raise_for_status().json()
                    if job['status'] in ('done', 'error', 'stale'):
                        break
                    time.sleep(.1)
                self.assertEqual(job['status'], 'done', job.get('error'))
                self.assertEqual((job['providerTaskId'], job['submissionState']), ('fixture-job-u1', 'completed'))
                shot = app.state.store.scene('owner', created['projectId'], scene['id'])[1]
                self.assertEqual(shot['takes'][0]['duration'], 5)
                self.assertEqual([method for method, _ in requests], ['POST', 'GET', 'GET', 'GET'])

    def test_runpod_h3_photo_prompt_sends_cast_props_and_style_separately_from_timed_frames(self):
        from server.routes import plan
        from server.runpod_video import prepare
        from server.studio import apply_result

        with tempfile.TemporaryDirectory() as directory, TestClient(
                app := create_app(Config(data=Path(directory), worker=False))) as client:
            client.post('/api/session', json={}).raise_for_status()
            self.modify(client, 'PUT', '/providers/runpod', dict(adapter='runpod', label='Runpod',
                        baseUrl='https://api.runpod.ai/v2/test-h3', key='fixture'))
            vault = app.state.vault
            document = vault.catalog('owner')
            old = document['models'][RUNPOD_H3]['params']
            del old['visualRefs']
            del old['referenceFields']
            old['workModes'].remove('photo-audio-prompt')
            old['maxImages'] = 2
            document['models'][RUNPOD_H3]['label'] = 'MiniMax H3 · кадры'
            old['modes'].remove('reference-to-video')
            vault.save_catalog('owner', document)
            for url in ('/api/providers', '/api/v1/models'):
                entries = client.get(url).raise_for_status().json()['catalog']['video']
                h3, = [m for m in entries if m['id'] in (RUNPOD_H3, RUNPOD_H3_REFERENCES)]
                self.assertEqual((h3['id'], h3['label'], h3['aliases']), (RUNPOD_H3, 'MiniMax H3', [RUNPOD_H3_REFERENCES]))
                self.assertEqual((set(h3['workModes']), h3['selectionLimit'], h3['visualRefs']),
                                 ({'photo-prompt', 'photo-audio-prompt', 'photo-video-prompt', 'photo-audio-video-prompt'}, 8, 9))
            created = client.post('/api/v1/projects', json=dict(name='Вход', workMode='photo-prompt',
                videoModel=RUNPOD_H3, resolution='480p', aspectRatio='9:16', autoSoundtrack=False,
                scenes=[dict(name='Зал', seconds=12, script='Существо вбегает в дверь. Люди сразу разбегаются.')])).json()
            pid = created['projectId']
            project = client.get('/api/v1/projects/' + pid).json()['project']
            head, creature, prop, sample = [f'/media/s{i}-a.webp' for i in range(1, 5)]
            location = '/media/s1-b.webp'
            project.update(style='watercolor', customStyles=[dict(id='ink', name='Тушь', image=sample)],
                visuals=[dict(id=i, kind=k, name=n, looks=[dict(id=i, name='Основной образ', image=f)])
                         for i,k,n,f in [('animal','Персонаж','Чупокабра',creature),('bag','Реквизит','Сумка',prop),
                                         ('door','Фон','Вид со стороны двери',location)]])
            shot = project['scenes'][0]
            shot.update(style='ink', bindings={'animal':'animal', 'bag':'bag', 'door':'door'})
            shot['keys']['first'].update(image=head, chosen=True)
            shot['mix']['voice']['url'] = '/media/s1-a.mp4'
            settings = vault.read('owner')
            config = app.state.store.config
            providers = Providers(app.state.store, app.state.media, vault)
            workspace = dict(jobs=[], projects=[project])
            for operation in ('single', 'batch'):
                for model in (RUNPOD_H3, RUNPOD_H3_REFERENCES):
                    with self.subTest(operation=operation, model=model):
                        rows, jobs = plan(workspace, project, dict(kind='video', operation=operation, model=model),
                                          settings, config)
                        self.assertEqual(rows[0]['reason'], '')
                        self.assertEqual((rows[0]['keyframeCount'], rows[0]['visualReferenceCount'], rows[0]['visualStyle']), (1, 4, 'Тушь'))
                        request = jobs[0]['request']
                        self.assertEqual(request['workMode'], 'photo-prompt')
                        self.assertEqual(request['images'], [dict(at=0, media=dict(publicPath=head[1:]))])
                        self.assertEqual([i['media']['publicPath'] for i in request['visualReferences']],
                                         [i[1:] for i in (creature, prop, location, sample)])
                        self.assertFalse(request['useAudioReference'])
                        self.assertNotIn('referenceAudio', request)
                        self.assertIn('Background: Вид со стороны двери', request['prompt'])
                        self.assertIn('spatial layout', request['prompt'])
                        self.assertIn('<Subject 1> is Character: Чупокабра (Primary look) from <Picture 1>', request['prompt'])
                        self.assertIn('<Subject 4> for visual style only', request['prompt'])
                        self.assertIn('<Picture 5> gives the shot composition at 0s', request['prompt'])
                        self.assertIn(shot['script'], request['prompt'])
                        context = Mock(spec=Context)
                        context.state.return_value = jobs[0]
                        payload = prepare(providers, dict(id='test', owner='owner'), context, request)['input']
                        graph = payload['workflow']
                        self.assertEqual(graph['6']['class_type'], 'MiniMaxH3ReferenceToVideo')
                        self.assertEqual(graph['40']['inputs']['image'], ['20', 0])
                        self.assertEqual(graph['40']['inputs']['frame_idx'], 0)
                        inputs = graph['6']['inputs']
                        self.assertEqual([inputs[f'ref_images.ref_image_{i}'] for i in range(5)],
                                         [['21',0], ['22',0], ['23',0], ['24',0], ['20',0]])
                        self.assertEqual(inputs['vae'], ['3', 0])
                        self.assertEqual(len(payload['images']), 5)
            shot.update(bindings={}, style='model-default')
            args = dict(kind='video', operation='single', model=RUNPOD_H3)
            _, jobs = plan(workspace, project, args, settings, config)
            self.assertEqual(jobs[0]['request']['mode'], 'frames-to-video')
            self.assertFalse(jobs[0]['request'].get('visualReferences'))
            shot['bindings']['animal'] = 'animal'
            shot['keys']['first']['chosen'] = False
            for model in (RUNPOD_H3, RUNPOD_H3_REFERENCES):
                rows, jobs = plan(workspace, project, dict(args, model=model), settings, config)
                self.assertEqual((rows[0]['characterOpening'], jobs), ('missing', []))
                # Stylized productions can deliberately animate a character sheet directly.
                shot['style'] = 'ink'
                _, jobs = plan(workspace, project, dict(args, model=model), settings, config)
                self.assertEqual((jobs[0]['request']['mode'], jobs[0]['request']['images']), ('reference-to-video', []))
                shot['style'] = 'model-default'
            shot.update(bindings={}, middleKeys=[dict(id=uid(), at=4, image=head, prompt='Общий план.')])
            rows, jobs = plan(workspace, project, args, settings, config)
            self.assertEqual(rows[0]['keyframeCount'], 1)
            self.assertEqual(jobs[0]['request']['mode'], 'reference-to-video')
            self.assertEqual(jobs[0]['request']['images'], [dict(at=4, media=dict(publicPath=head[1:]))])
            self.assertEqual(jobs[0]['request']['visualReferences'], [])

            shot['middleKeys'][0].update(image='', chosen=False, references=[dict(image=location, label='Дверь')])
            shot['frameReferences'] = [dict(target='first', image=creature, label='Вход')]
            shot['keys']['last']['references'] = [dict(image=location, label='Дверь')]
            for mode in ('photo-prompt', 'photo-audio-prompt'):
                project['workMode'] = mode
                rows, jobs = plan(workspace, project, dict(args, useAudioReference=False), settings, config)
                self.assertEqual((rows[0]['reason'], rows[0]['keyframeCount'], rows[0]['visualReferenceCount']), ('', 0, 2))
                self.assertEqual(rows[0]['visualSubjects'], ['Вход', 'Дверь'])
                request = jobs[0]['request']
                self.assertEqual(request['images'], [])
                self.assertEqual([item['media']['publicPath'] for item in request['visualReferences']], [creature[1:], location[1:]])
                for cue in ('At 0s use <Subject 1>', 'At 4s use <Subject 2>', 'At 12s use <Subject 2>'):
                    self.assertIn(cue, request['prompt'])
            shot['middleKeys'][0]['references'].clear()
            started = jobs[0] | dict(id=uid(), status='done')
            apply_result(workspace, started, dict(take=dict(video=dict(publicPath='media/shot.mp4'),
                                                           poster=dict(publicPath='media/still.webp'), durationMs=12000)))
            self.assertEqual((started['status'], shot['takeId']), ('stale', ''))

    def test_runpod_h3_accepts_a_description_or_keyframe_independently(self):
        from server.runpod_video import prepare

        with tempfile.TemporaryDirectory() as directory, TestClient(
                app := create_app(Config(data=Path(directory), worker=False))) as client:
            client.post('/api/session', json={}).raise_for_status()
            self.modify(client, 'PUT', '/providers/runpod', dict(adapter='runpod', label='Runpod',
                        baseUrl='https://api.runpod.ai/v2/test-h3', key='fixture'))
            cases = [('Камера едет вперёд.', (), []), ('', ('first',), [0]),
                     ('', ('last',), [143]), ('', ('first', 'last'), [0, 143]), ('', (), [])]
            created = client.post('/api/v1/projects', json=dict(name='Входы H3', workMode='photo-audio-prompt',
                videoModel=RUNPOD_H3, resolution='768p', autoSoundtrack=False,
                scenes=[dict(name=f'План {i + 1}', seconds=6, script=script)
                        for i, (script, _, _) in enumerate(cases)])).raise_for_status().json()
            pid = created['projectId']
            snapshot = client.get('/api/workspace').raise_for_status().json()
            project = next(p for p in snapshot['workspace']['projects'] if p['id'] == pid)
            for shot, (_, slots, _) in zip(project['scenes'], cases):
                for side, image in [('first', '/media/s1-a.webp'), ('last', '/media/s1-b.webp')]:
                    shot['keys'][side].update(image=image, chosen=side in slots)
            client.put('/api/workspace', json=snapshot).raise_for_status()

            body = dict(kind='video', projectId=pid, alternatives=False)
            preview = client.post('/api/v1/jobs/plan', json=dict(body, operation='batch')).raise_for_status().json()
            self.assertEqual(preview['count'], 4)
            self.assertEqual(preview['rows'][-1]['reason'], 'Добавьте описание сцены, начальный или конечный кадр.')
            engine = Providers(app.state.store, app.state.media, app.state.vault)
            for shot, (script, slots, positions) in zip(project['scenes'], cases[:-1]):
                with self.subTest(slots=slots):
                    args = dict(body, operation='single', sceneId=shot['id'])
                    preview = client.post('/api/v1/jobs/plan', json=args).raise_for_status().json()
                    self.assertEqual(preview['count'], 1, preview['rows'])
                    job, = client.post('/api/v1/jobs', json=dict(args, planToken=preview['token'], requestId=uid())
                                       ).raise_for_status().json()['ids']
                    row = app.state.store.job(job)
                    context = Mock(spec=Context)
                    context.state.return_value = row['value']
                    request = row['value']['request']
                    payload = prepare(engine, row, context, request)['input']
                    self.assertEqual(len(payload.get('images', [])), len(slots))
                    graph = payload['workflow']
                    self.assertEqual([node['inputs']['frame_idx'] for node in graph.values()
                                      if node['class_type'] == 'MiniMaxH3AddGuide'], positions)
                    if script:
                        self.assertEqual(request['mode'], 'text-to-video')
                        self.assertIn(script, graph['6']['inputs']['prompt'])

    def test_runpod_h3_scene_photos_do_not_schedule_cuts_or_supply_dialogue(self):
        from server.runpod_video import workflow
        from server.studio import native_request, plan_spec

        with tempfile.TemporaryDirectory() as directory, TestClient(
                create_app(Config(data=Path(directory), worker=False))) as client:
            client.post('/api/session', json={}).raise_for_status()
            created = client.post('/api/v1/projects', json=dict(name='Один план', workMode='photo-prompt', resolution='768p',
                autoSoundtrack=False, scenes=[dict(name='Сцена', seconds=12, script='The food runs across the table.')])
            ).raise_for_status().json()
            project = client.get('/api/v1/projects/' + created['projectId']).json()['project']
            shot = project['scenes'][0]
            shot['keys']['first'].update(chosen=True, image='/media/opening.webp')
            looks = [dict(id=name, name=name, kind='Фон', looks=[dict(id=name, name='Основной образ', image=image)])
                     for name, image in [('х1', '/media/wide.webp'), ('х2', '/media/reverse.webp')]]
            project['visuals'] = looks
            for kind in ('Фон', 'Персонаж'):
                with self.subTest(kind=kind):
                    for i, asset in enumerate(looks):
                        asset['kind'] = kind
                        if kind == 'Персонаж':
                            asset['name'] = ['Чупокабра', 'Слава'][i]
                    if kind == 'Персонаж':
                        shot.update(seconds=10, script='A chupacabra runs in through the door. The men scream and run away.')
                    shot['bindings'] = {v['id']: v['looks'][0]['id'] for v in looks}
                    spec = plan_spec(project, shot, 'video', RUNPOD_H3)
                    request = native_request(project, shot, dict(spec, audio=True))
                    names = [item['media']['publicPath'] for item in request['images'] + request['visualReferences']]
                    graph, _ = workflow(request, names, seed=1)
                    conditioning = graph['6']['inputs']
                    guides = [node['inputs'] for node in graph.values() if node['class_type'] == 'MiniMaxH3AddGuide']
                    self.assertEqual([(g['image'], g['frame_idx']) for g in guides], [(['20', 0], 0)])
                    self.assertEqual([graph[conditioning[f'ref_images.ref_image_{i}'][0]]['inputs']['image'] for i in range(3)],
                                     ['media/wide.webp', 'media/reverse.webp', 'media/opening.webp'])
                    self.assertEqual(conditioning['vae'], ['3', 0])
                    retention = 'fully_preserved' if kind == 'Персонаж' else 'partially_preserved'
                    self.assertIn(f'<Subject 1> (appears in [Shot 1]): {retention}', request['prompt'])
                    self.assertIn('camera and spatial layout from <Picture 3>', request['prompt'])
                    self.assertIn('detailed_description: [Shot 1] On-screen action: ' + shot['script'], request['prompt'])
                    self.assertNotIn('<d>', request['prompt'])
                    self.assertIn('without spoken words', request['prompt'])
                    self.assertEqual('wordless vocal reactions' in request['prompt'], kind == 'Персонаж')
                    self.assertNotIn('ref_audios.ref_audio_0', conditioning)
                    self.assertIn('audio', graph['14']['inputs'])
                    muted, _ = workflow(dict(request, audio=False), names, seed=1)
                    self.assertNotIn('audio', muted['14']['inputs'])

                    historical = {k: v for k, v in request.items() if k != 'keyframePictures'}
                    old, _ = workflow(historical, names, seed=1)
                    self.assertNotIn('ref_images.ref_image_2', old['6']['inputs'])
                    self.assertIn('vae', old['6']['inputs'])

    def test_runpod_h3_anchors_selected_compositions_and_keeps_the_recorded_dialogue(self):
        from server.runpod_video import prepare

        with tempfile.TemporaryDirectory() as directory, TestClient(
                app := create_app(Config(data=Path(directory), worker=False, manual_only=False))) as client:
            client.post('/api/session', json={}).raise_for_status()
            self.modify(client, 'PUT', '/providers/runpod', dict(adapter='runpod', label='Runpod',
                        baseUrl='https://api.runpod.ai/v2/test-h3', key='fixture'))
            created = client.post('/api/v1/projects', json=dict(name='H3 с речью', workMode='photo-audio-prompt',
                videoModel=RUNPOD_H3_REFERENCES, aspectRatio='9:16', resolution='768p', autoSoundtrack=False,
                scenes=[dict(name='Погоня', seconds=6, script='Камера отъезжает. Лена кричит: «Илья, подожди!»',
                             firstPrompt='Начать на Илье.', lastPrompt='Общий план.')])).raise_for_status().json()
            pid, sid = created['projectId'], created['scenes'][0]['id']
            wav = io.BytesIO()
            with wave.open(wav, 'wb') as audio:
                audio.setparams((1, 2, 48000, 0, 'NONE', ''))
                audio.writeframes(b'\0\0' * 144000 + b'\x80\x01' * 144000)
            voice = client.post('/api/v1/media', files={'file': ('voice.wav', wav.getvalue(), 'audio/wav')}).raise_for_status().json()['reference']
            snapshot = client.get('/api/workspace').raise_for_status().json()
            shot = snapshot['workspace']['projects'][0]['scenes'][0]
            shot['keys']['first'].update(image='/media/s1-a.webp', chosen=True)
            shot['keys']['last'].update(image='/media/s1-b.webp', chosen=True)
            shot['middleKeys'] = [dict(at=3.25, id=uid(), image='/media/s2-a.webp', sketch='', prompt='Лицо Лены в кадре.')]
            shot['frameReferences'] = [dict(target='scene', label='Костюм', image='/media/s3-a.webp')]
            shot['mix']['voice'].update(url=voice)
            shot['voiceover'] = dict(track=voice, seconds=6, target='original', lines=[
                dict(text='Илья, подожди!', original='Илья, подожди!', character='Лена', language='ru',
                     voice='Russian_BrightHeroine', emotion='neutral', start=3.1, end=5.2, duration=2.1, url=voice),
                dict(text='Куда?', original='Куда?', character='Рассказчик', language='ru', offscreen=True,
                     voice='Russian_ReliableMan', emotion='neutral', start=5.3, end=6, duration=.7, url=voice)])
            client.put('/api/workspace', json=snapshot).raise_for_status()
            engine = Providers(app.state.store, app.state.media, app.state.vault)
            body = dict(kind='video', operation='single', projectId=pid, sceneId=sid, alternatives=False)
            too_short = client.post('/api/v1/jobs/plan', json=dict(body, seconds=5)).raise_for_status().json()
            self.assertEqual(too_short['count'], 0)
            self.assertIn('Озвучка длится 6 с', too_short['rows'][0]['reason'])

            def queued_graph(**options):
                args = dict(body, **options)
                plan = client.post('/api/v1/jobs/plan', json=args).raise_for_status().json()
                self.assertEqual(plan['count'], 1, plan['rows'])
                job_id, = client.post('/api/v1/jobs', json=dict(args, planToken=plan['token'], requestId=uid())).raise_for_status().json()['ids']
                row = app.state.store.job(job_id)
                context = Mock(spec=Context)
                context.state.return_value = row['value']
                request = row['value']['request']
                payload = prepare(engine, row, context, request)['input']
                client.post('/api/jobs/' + job_id + '/cancel', json={}).raise_for_status()
                return request, payload['workflow'], payload['images']

            request, graph, files = queued_graph(audio=True)
            self.assertEqual(request['model'], RUNPOD_H3)
            self.assertEqual([item['at'] for item in request['images']], [0, 3.25, 6])
            prompt = request['prompt']
            self.assertIn('visible speaker Лена (S1): says <d>[Russian] Илья, подожди!</d>', prompt)
            self.assertEqual(prompt.count('Илья, подожди!'), 1)
            self.assertIn('off-screen voice; no lip movement Рассказчик', prompt)
            self.assertIn('At 3.25s: Лицо Лены в кадре.', prompt)
            self.assertIn('<Audio 1> in fully_copy mode', prompt)
            self.assertNotIn('without spoken words', prompt)
            inputs = graph['6']['inputs']
            self.assertEqual([inputs[f'ref_images.ref_image_{i}'] for i in range(4)],
                             [['23', 0], ['20', 0], ['21', 0], ['22', 0]])
            self.assertEqual(inputs['vae'], ['3', 0])
            self.assertEqual(graph['40']['inputs']['vae'], ['3', 0])
            self.assertEqual([graph[key]['inputs']['frame_idx'] for key in ('40', '41', '42', '50')], [0, 78, 143, 0])
            self.assertEqual(graph['50']['inputs']['positive'], ['42', 0])
            self.assertEqual(graph['7']['inputs']['conditioning'], ['50', 0])
            self.assertEqual(graph['6']['inputs']['length'], 158)
            self.assertEqual((graph['6']['inputs']['width'], graph['6']['inputs']['height']), (768, 1344))
            self.assertNotIn('audio', graph['14']['inputs'])
            with wave.open(io.BytesIO(base64.b64decode(files[-1]['image']))) as recording:
                self.assertEqual(recording.getnframes(), 288000)
                self.assertFalse(any(recording.readframes(144000)))
                self.assertTrue(any(recording.readframes(144000)))

            snapshot = client.get('/api/workspace').raise_for_status().json()
            shot = snapshot['workspace']['projects'][0]['scenes'][0]
            shot['keys']['first']['chosen'] = False
            shot['middleKeys'] = []
            client.put('/api/workspace', json=snapshot).raise_for_status()
            request, graph, _ = queued_graph(model=RUNPOD_H3_REFERENCES, useAudioReference=False)
            self.assertEqual([item['at'] for item in request['images']], [6])
            self.assertEqual(graph['40']['inputs']['frame_idx'], 143)
            self.assertIn('<Picture 2> gives the shot composition at 6s', request['prompt'])
            self.assertNotIn('Establish the camera and spatial layout from', request['prompt'])
            self.assertFalse(any(node['class_type'] == 'LoadAudio' for node in graph.values()))
            self.assertIn('audio', graph['14']['inputs'])

            snapshot = client.get('/api/workspace').raise_for_status().json()
            shot = snapshot['workspace']['projects'][0]['scenes'][0]
            shot.pop('voiceover')
            shot['mix']['voice']['offset'] = 5.25
            client.put('/api/workspace', json=snapshot).raise_for_status()
            request, graph, files = queued_graph()
            self.assertEqual(request['minSpeechMs'], 750)
            self.assertNotIn('without spoken words', request['prompt'])
            self.assertEqual(graph['50']['inputs']['frame_idx'], 0)
            with wave.open(io.BytesIO(base64.b64decode(files[-1]['image']))) as recording:
                self.assertEqual(recording.getnframes(), 288000)
                self.assertTrue(any(recording.readframes(36000)))
                self.assertFalse(any(recording.readframes(252000)))

    def test_runpod_h3_video_edit_keeps_source_timing_and_separates_the_portrait(self):
        from server.routes import plan
        from server.runpod_video import prepare

        with tempfile.TemporaryDirectory() as directory, TestClient(
                app := create_app(Config(data=Path(directory), worker=False))) as client:
            client.post('/api/session', json={}).raise_for_status()
            self.modify(client, 'PUT', '/providers/runpod', dict(adapter='runpod', label='Runpod',
                        baseUrl='https://api.runpod.ai/v2/test-h3', key='fixture'))
            created = client.post('/api/v1/projects', json=dict(name='Дуэт', workMode='photo-video-prompt',
                videoModel=RUNPOD_H3, resolution='480p', aspectRatio='9:16', style='model-default',
                scenes=[dict(name='Певцы', seconds=10.46, script='Replace only the singer on the left.')])).raise_for_status().json()
            project = client.get('/api/v1/projects/' + created['projectId']).json()['project']
            shot = project['scenes'][0]
            shot['source'] = dict(url='/media/input.mp4', poster='', start=10.5, duration=10.46)
            shot['frameReferences'] = [dict(target='scene', label='Replacement identity', image='/media/portrait.webp')]
            args = dict(kind='video', operation='single', model=RUNPOD_H3, sceneIds=[shot['id']], seconds=12)
            settings, config = app.state.vault.read('owner'), app.state.store.config
            rows, jobs = plan(dict(jobs=[]), project, args, settings, config, audio_length=lambda _: 20.96)
            self.assertEqual((rows[0]['reason'], rows[0]['seconds'], rows[0]['keyframeCount']), ('', 10.46, 0))
            request = jobs[0]['request']
            self.assertEqual(request['durationMs'], 10460)
            self.assertEqual(request['referenceVideo'], dict(video={'publicPath': 'media/input.mp4'}, startMs=10500, endMs=20960))
            self.assertTrue(request['referenceVideoAudio'])
            self.assertFalse(request['audio'])
            self.assertIn('[video editing + reference generation + audio reuse]', request['prompt'])
            self.assertIn('Replace only the singer on the left.', request['prompt'])
            self.assertNotIn('without spoken words', request['prompt'])

            clip = Path(directory) / 'prepared.mp4'
            clip.write_bytes(b'prepared video')
            media = Mock(clip=Mock(return_value=clip), picture=Mock(return_value=png()))
            context = Mock()
            context.state.return_value = {}
            payload = prepare(Mock(media=media), dict(id='job', owner='owner'), context, request)['input']
            media.clip.assert_called_once_with('owner', request['referenceVideo'], '480p', aspect_ratio='9:16',
                                               silent=False, check=context.check)
            graph = payload['workflow']
            self.assertEqual(graph['16']['inputs']['file'], 'job-reference.mp4')
            self.assertEqual(graph['6']['inputs']['ref_videos.ref_video_0'], ['17', 0])
            self.assertEqual(graph['6']['inputs']['ref_video_audios.ref_video_audio_0'], ['17', 1])
            self.assertIn('ref_images.ref_image_0', graph['6']['inputs'])
            self.assertNotIn('audio', graph['14']['inputs'])
            self.assertEqual(base64.b64decode(payload['images'][-1]['image']), b'prepared video')
            self.assertFalse(clip.exists())

    def test_runpod_h3_sends_full_sets_of_timed_frames_and_references_alongside_speech(self):
        from server.routes import plan
        from server.runpod_video import workflow

        with tempfile.TemporaryDirectory() as directory, TestClient(
                app := create_app(Config(data=Path(directory), worker=False))) as client:
            client.post('/api/session', json={}).raise_for_status()
            self.modify(client, 'PUT', '/providers/runpod', dict(adapter='runpod', label='Runpod',
                        baseUrl='https://api.runpod.ai/v2/test-h3', key='fixture'))
            created = client.post('/api/v1/projects', json=dict(name='Зал', workMode='photo-audio-prompt',
                videoModel=RUNPOD_H3, autoSoundtrack=False, scenes=[dict(name='План', seconds=12, script='The camera pans.')])).raise_for_status().json()
            project = client.get('/api/v1/projects/' + created['projectId']).json()['project']
            shot = project['scenes'][0]
            shot['keys']['first'].update(chosen=True, image='/media/head.webp')
            shot['keys']['last'].update(chosen=True, image='/media/tail.webp')
            shot['middleKeys'] = [dict(id=uid(), at=t, image=f'/media/key-{t}.webp') for t in range(1, 7)]
            shot['frameReferences'] = [dict(target='scene', label=str(i), image=f'/media/look-{i}.webp') for i in range(9)]
            shot['mix']['voice']['url'] = '/media/speech.wav'
            args = dict(kind='video', operation='batch', model=RUNPOD_H3)
            workspace = dict(jobs=[], projects=[project])
            settings, config = app.state.vault.read('owner'), app.state.store.config
            rows, jobs = plan(workspace, project, args, settings, config, audio_length=lambda _: 5)
            self.assertEqual((rows[0]['reason'], rows[0]['keyframeCount'], rows[0]['visualReferenceCount']), ('', 8, 9))
            request = jobs[0]['request']
            self.assertEqual(request['referenceAudio']['audio']['publicPath'], 'media/speech.wav')
            images = [item['media']['publicPath'] for item in request['images'] + request['visualReferences']]
            graph, _ = workflow(request, images, 'speech.wav')
            inputs = graph['6']['inputs']
            self.assertNotIn('keyframePictures', request)
            self.assertEqual([graph[inputs[f'ref_images.ref_image_{i}'][0]]['inputs']['image'] for i in range(9)],
                             [f'media/look-{i}.webp' for i in range(9)])
            guides = [node['inputs'] for node in graph.values() if node['class_type'] == 'MiniMaxH3AddGuide' and 'image' in node['inputs']]
            self.assertEqual([guide['frame_idx'] for guide in guides], [0, 24, 48, 72, 96, 120, 144, 287])
            self.assertEqual([graph[guide['image'][0]]['inputs']['image'] for guide in guides], images[:8])
            self.assertEqual(graph[inputs['ref_audios.ref_audio_0'][0]]['inputs']['audio'], 'speech.wav')
            shot['frameReferences'][4]['image'] = shot['keys']['first']['image']
            _, jobs = plan(workspace, project, args, settings, config, audio_length=lambda _: 5)
            request = jobs[0]['request']
            self.assertEqual(request['keyframePictures'], [dict(guide=0, picture=5)])
            graph, _ = workflow(request, [item['media']['publicPath'] for item in request['images'] + request['visualReferences']], 'speech.wav')
            inputs = graph['6']['inputs']
            self.assertEqual(sum(key.startswith('ref_images.') for key in inputs), 9)
            self.assertEqual(graph[inputs['ref_images.ref_image_4'][0]]['inputs']['image'], 'media/head.webp')
            self.assertIn('spatial layout from <Picture 5>', request['prompt'])
            shot['frameReferences'].append(dict(target='scene', label='Extra', image='/media/extra.webp'))
            rows, jobs = plan(workspace, project, args, settings, config, audio_length=lambda _: 5)
            self.assertFalse(jobs)
            self.assertIn('до 9', rows[0]['reason'])

    def test_model_catalog_migrates_encrypted_settings_without_changing_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Config(data=Path(directory), worker=False, manual_only=False)
            before = Store(config)
            secret = Fernet.generate_key()
            (config.data / 'vault.key').write_bytes(secret)
            old = dict(openaiKey='legacy-secret-image', openrouterKey='legacy-secret-agent',
                       openaiBase='https://image.fixture/v1', assistantProvider='openrouter',
                       assistantModel='openai/gpt-6.2-astra', assistantEffort='high',
                       imageModel='previous-image-v2', customImageModels=['previous-image-v1'],
                       promptOverrides={'assistant': {'openai/gpt-6.2-astra': 'Existing instructions'}})
            with before.transaction() as db:
                db.execute('INSERT INTO vault VALUES(?,?)', ('owner', Fernet(secret).encrypt(json.dumps(old).encode())))
            app = create_app(config)
            with TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                response = client.get(BASE).raise_for_status()
                self.assertNotIn('legacy-secret', response.text)
                catalogue = response.json()
                ids = {m['id'] for m in catalogue['models']}
                self.assertTrue({model['id'] for model in VIDEO_MODELS}.issubset(ids))
                self.assertTrue({'previous-image-v2', 'previous-image-v1'}.issubset(ids))
                self.assertEqual(catalogue['assignments']['look-image'], 'previous-image-v2')
                self.assertEqual(catalogue['defaults']['assistantEffort'], 'high')
                provider = next(item for item in catalogue['providers'] if item['id'] == 'openai')
                self.assertEqual((provider['baseUrl'], provider['imageBaseUrl']), ('https://api.openai.com/v1', 'https://image.fixture/v1'))
                current = client.get('/api/providers/settings').raise_for_status().json()
                self.assertEqual(current['assistant']['model'], 'openai/gpt-6.2-astra')
                prompt = next(item for item in client.get('/api/prompts').json()['items'] if item['id'] == 'assistant')
                self.assertEqual(prompt['overrides'], old['promptOverrides']['assistant'])
                self.assertEqual(app.state.vault.read('owner')['openaiKey'], old['openaiKey'])
            with before.connect() as db:
                document = json.loads(Fernet(secret).decrypt(db.execute('SELECT encrypted FROM vault WHERE owner=?', ('owner',)).fetchone()[0]))
                self.assertEqual(document['version'], 1)
                self.assertNotIn('openrouterKey', document)
                self.assertEqual(document['providers']['openrouter']['key'], old['openrouterKey'])
            self.assertEqual(create_app(config).state.vault.catalog('owner')['revision'], catalogue['revision'])

    def test_model_catalog_copy_executes_with_the_selected_connection_and_preserves_queue(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Config(data=Path(directory), worker=False, manual_only=False))
            with TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                client.put('/api/providers/settings', json={'openaiKey': 'first-connection'}).raise_for_status()
                data = self.modify(client, 'POST', '/providers', dict(adapter='openai', label='Второе подключение',
                                   baseUrl='https://fixture.example/v1', key='second-connection'))
                provider = next(item for item in data['providers'] if item['label'] == 'Второе подключение')
                data = self.modify(client, 'POST', '/models', dict(kind='image', sourceId='gpt-image-2',
                    label='GPT Image 2 · Студия', nativeId='gpt-image-2', providerId=provider['id'], params={'quality': 'low'}))
                model = next(item for item in data['models'] if item['providerId'] == provider['id'])
                self.assertNotEqual(model['id'], 'gpt-image-2')
                project = client.post('/api/v1/projects', json={'name': 'План', 'scenes': [{'name': 'Кадр', 'script': 'Room'}]}).raise_for_status().json()
                request = dict(kind='image', operation='single', model=model['id'], projectId=project['projectId'],
                               sceneIds=[project['scenes'][0]['id']], slot='first', requestId=uid())
                job_id, = client.post('/api/submit', json=request).raise_for_status().json()['ids']
                saved = app.state.store.job(job_id)['value']
                self.assertEqual(saved['modelProfile']['nativeId'], 'gpt-image-2')
                self.assertEqual(saved['modelProfile']['providerId'], provider['id'])
                self.assertEqual(saved['request']['quality'], 'low')
                provider_path = BASE + '/providers/' + provider['id']
                self.assertEqual(client.delete(provider_path, params={'revision': data['revision']}).status_code, 409)
                self.assertEqual(client.delete(BASE + '/models/' + model['id'], params={'revision': data['revision']-1}).status_code, 409)
                row = app.state.store.job(job_id)
                from server.media import Media
                from server.worker import Context
                context = Context(type('WorkerStub', (), {'store': app.state.store})(), row)
                context.patch = lambda _: None
                providers = Providers(app.state.store, Media(app.state.store), app.state.vault)
                with patch.object(providers, 'paid', side_effect=RuntimeError('captured')) as send:
                    with self.assertRaisesRegex(RuntimeError, 'captured'):
                        providers.generate(row, context)
                self.assertEqual(send.call_args.args[-1], 'https://fixture.example/v1/images/generations')
                self.assertEqual(send.call_args.kwargs['headers']['Authorization'], 'Bearer second-connection')
                self.assertEqual(send.call_args.kwargs['json']['model'], 'gpt-image-2')
                self.assertEqual(app.state.vault.read('owner')['openaiKey'], 'first-connection')

    def test_model_catalog_can_run_tools_with_claude_and_a_keyless_local_chat(self):
        for adapter, url in (('anthropic', 'https://api.anthropic.com/v1'), ('openai-chat', 'http://127.0.0.1:11434/v1')):
            with self.subTest(adapter=adapter), tempfile.TemporaryDirectory() as directory:
                app = create_app(Config(data=Path(directory), worker=True, manual_only=False))
                seen = []

                def respond(_, method, address, **options):
                    payload, headers = options['json'], options['headers']
                    seen.append(payload)
                    if adapter == 'anthropic':
                        self.assertEqual(address, url + '/messages')
                        self.assertEqual(headers['x-api-key'], 'isolated-key')
                        self.assertEqual(headers['anthropic-version'], '2023-06-01')
                        if len(seen) == 1:
                            self.assertTrue(any(part['type'] == 'image' for part in payload['messages'][-1]['content']))
                            return httpx.Response(200, json={'stop_reason': 'tool_use', 'content': [
                                dict(type='tool_use', id='toolu_fixture', name='create_folder', input={'name': 'Проверка каталога'})]})
                        parts = payload['messages'][-1]['content']
                        self.assertEqual(parts[0]['tool_use_id'], 'toolu_fixture')
                        self.assertIn('Проверка каталога', parts[0]['content'])
                        return httpx.Response(200, json={'stop_reason': 'end_turn', 'content': [dict(type='text', text='Готово')]})
                    self.assertEqual(address, url + '/chat/completions')
                    self.assertNotIn('Authorization', headers)
                    if len(seen) == 1:
                        self.assertTrue(any(part['type'] == 'image_url' for part in payload['messages'][-1]['content']))
                        return httpx.Response(200, json={'choices': [dict(finish_reason='tool_calls', message={
                            'role': 'assistant', 'content': None, 'tool_calls': [dict(id='call_fixture', type='function',
                                function=dict(name='create_folder', arguments=json.dumps({'name': 'Проверка каталога'})))]})]})
                    self.assertEqual(payload['messages'][-1]['tool_call_id'], 'call_fixture')
                    self.assertIn('Проверка каталога', payload['messages'][-1]['content'])
                    return httpx.Response(200, json={'choices': [dict(finish_reason='stop', message={'role': 'assistant', 'content': 'Готово'})]})

                with patch.object(Providers, 'request', respond), TestClient(app) as client:
                    client.post('/api/session', json={}).raise_for_status()
                    existing = next((item for item in self.studio(client)['providers'] if item['adapter'] == adapter), None)
                    data = self.modify(client, 'PUT' if existing else 'POST', '/providers' + ('/' + existing['id'] if existing else ''),
                        dict(adapter=adapter, label='Проверка API', baseUrl=url, key='isolated-key' if existing else None))
                    provider = next(item for item in data['providers'] if item['label'] == 'Проверка API')
                    data = self.modify(client, 'POST', '/models', dict(kind='text', providerId=provider['id'],
                        nativeId='fixture-model', label='Проверочная модель', params={'tools': True, 'vision': True, 'maxTokens': 4000}))
                    model = next(item for item in data['models'] if item['providerId'] == provider['id'])
                    self.modify(client, 'PUT', '/assignments', {'assignments': {'assistant': model['id']}})
                    prompt_editor = client.get('/api/prompts').raise_for_status().json()
                    instructions = next(item for item in prompt_editor['items'] if item['id'] == 'assistant')
                    self.assertIn(model['id'], instructions['models'])
                    media = client.post('/api/media', files={'file': ('photo.png', png(), 'image/png')}).raise_for_status().json()['media']
                    queued = client.post('/api/assistant/turns', json=dict(requestId=uid(), dialogId=None,
                        message='Создай папку «Проверка каталога».', attachments=[media])).raise_for_status().json()
                    for _ in range(150):
                        turn, = client.get('/api/assistant/turns', params={'dialogId': queued['dialogId']}).json()['turns']
                        if turn['status'] in ('done', 'error'):
                            break
                        time.sleep(.03)
                    self.assertEqual(turn['status'], 'done', turn)
                    self.assertEqual(turn['assistantProviderLabel'], 'Проверка API')
                    self.assertEqual(turn['answer'], 'Готово')
                    self.assertEqual(len(seen), 2)
                    self.assertEqual(app.state.store.workspace('owner')['workspace']['projectFolders'][0]['name'], 'Проверка каталога')

    def test_model_catalog_video_copy_controls_planning_under_its_own_id(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Config(data=Path(directory), worker=False, manual_only=False))
            with TestClient(app) as client:
                client.post('/api/session', json={}).raise_for_status()
                data = self.modify(client, 'POST', '/providers', dict(adapter='vidu', label='Другой аккаунт Vidu', key='fixture'))
                provider = next(item for item in data['providers'] if item['label'] == 'Другой аккаунт Vidu')
                data = self.modify(client, 'POST', '/models', dict(kind='video', sourceId='viduq3-turbo', label='Короткий профиль',
                    nativeId='viduq3-turbo', providerId=provider['id'], params={'maxSeconds': 3}))
                model = next(item for item in data['models'] if item['providerId'] == provider['id'])
                project = client.post('/api/v1/projects', json={'name': 'Видео', 'workMode': 'photo-prompt',
                    'videoModel': model['id'], 'scenes': [{'name': 'План', 'script': 'Room', 'seconds': 2}]}).raise_for_status().json()
                self.assertEqual(project['project']['videoModel'], model['id'])
                ref = client.post('/api/v1/media', files={'file': ('look.png', png(), 'image/png')}).raise_for_status().json()['reference']
                scene = project['scenes'][0]
                client.post('/api/v1/actions/set_keyframe', json={'projectId': project['projectId'], 'sceneId': scene['id'],
                    'revision': scene['revision'], 'slot': 'first', 'image': ref}).raise_for_status()
                body = dict(kind='video', operation='single', projectId=project['projectId'], sceneIds=[scene['id']])
                plan = client.post('/api/plan', json=body).raise_for_status().json()
                self.assertEqual((plan['count'], plan['video']['modelId']), (1, model['id']))
                receipt = client.post('/api/submit', json=dict(body, planToken=plan['token'], requestId=uid())).raise_for_status().json()
                queued = app.state.store.job(receipt['ids'][0])['value']['modelProfile']
                self.assertEqual((queued['templateId'], queued['params']['maxSeconds'], queued['providerId']),
                                 ('viduq3-turbo', 3, provider['id']))
