"""Isolated native API checks. Provider responses are fixtures and never leave this process."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from server.app import create_app
from server.config import Config
from server.pipeline import scene
from server.store import uid


class ManualModeTest(unittest.TestCase):
    def test_manual_installation_accepts_artwork_and_only_dispatches_exports(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=False, manual_only=True))
            with TestClient(app) as api:
                self.assertTrue(api.get('/api/health').json()['manualOnly'])
                self.assertEqual(api.get('/api/system').status_code, 401)
                self.assertEqual(api.get('/api/providers/settings').status_code, 401)
                self.assertTrue(api.post('/api/session', json={}).json()['manualOnly'])
                report = api.get('/api/system').json()
                self.assertEqual(report['version'], api.get('/api/health').json()['version'])
                self.assertEqual(report['integrity'], 'ok')
                self.assertFalse(report['worker'])
                self.assertGreater(report['disk']['total'], 0)
                self.assertLessEqual(report['disk']['available'], report['disk']['total'])
                self.assertGreater(report['checkedAt'], 0)
                self.assertEqual(api.get('/api/workspace').json()['workspace']['projects'], [])
                for kind in ('analyze','transcribe','image','video','audio'):
                    with self.subTest(kind=kind):
                        self.assertEqual(api.post('/api/submit', json={'kind': kind, 'requestId': uid()}).status_code, 403)
                for route in ('plan','quote'):
                    self.assertEqual(api.post('/api/'+route, json={}).status_code, 403)
                self.assertEqual(api.put('/api/providers', json={}).status_code, 403)
                setup = api.get('/api/providers/settings')
                self.assertEqual(setup.status_code, 200)
                self.assertFalse(setup.json()['connections']['vidu'])
                self.assertTrue(any(model['id'] == 'viduq3-turbo' for model in setup.json()['catalog']['video']))
                fixture_key = 'fixture-provider-key'
                saved = api.put('/api/providers/settings', json={'viduKey': fixture_key, 'imageModel': 'fixture-image'})
                self.assertEqual(saved.status_code, 200)
                self.assertTrue(saved.json()['connections']['vidu'])
                self.assertNotIn(fixture_key, saved.text)
                self.assertEqual(api.get('/api/providers/settings').json()['defaults']['imageModel'], 'fixture-image')
                self.assertEqual(app.state.vault.read('owner')['viduKey'], fixture_key)
                self.assertEqual(api.get('/api/balances').status_code, 403)
                providers = api.get('/api/providers').json()
                self.assertFalse(any(providers['catalog'].values()))
                self.assertFalse(providers['analysis']['speech'])
                material = app.state.store.config.root / 'public/media'
                video = (material / 's1-a.mp4').read_bytes()
                for name, mime in [('film.mp4','application/octet-stream'), ('sound.m4a','audio/mp4')]:
                    self.assertEqual(api.post('/api/media', files={'file':(name, video, mime)}).status_code, 403)
                for name, mime in [('s1-a.webp','image/webp'), ('station.wav','audio/wav')]:
                    self.assertEqual(api.post('/api/media', files={'file':(name, (material/name).read_bytes(), mime)}).status_code, 200)
                store = app.state.store
                with store.transaction() as db:
                    for kind, status in [('image','queued'), ('transcribe','error'), ('export','queued')]:
                        job = dict(id=uid(),kind=kind,status=status)
                        db.execute('INSERT INTO jobs(id,owner,state,document,created) VALUES(?,?,?,?,?)',
                                   (job['id'],'owner',status,json.dumps(job),1))
                        if kind == 'transcribe':
                            blocked = job['id']
                self.assertEqual(api.post(f'/api/jobs/{blocked}/resume', json={}).status_code, 403)
                self.assertIsNone(store.claim('image-worker', images=True))
                self.assertIsNone(store.claim('general-worker', lane='general'))
                self.assertEqual(store.claim('export-worker', lane='export')['value']['kind'], 'export')
                self.assertIsNone(store.claim('any-worker'))

    def test_manual_video_import_dispatches_only_new_ffmpeg_imports(self):
        from server.pipeline import analyze
        from server.worker import Context, Worker

        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Config(data=Path(folder), worker=False, manual_only=True, manual_video_import=True))
            with TestClient(app) as api:
                self.assertTrue(api.get('/api/health').json()['videoImport'])
                session = api.post('/api/session', json={}).json()
                self.assertTrue(session['manualOnly'] and session['videoImport'])
                store = app.state.store
                old = dict(id=uid(), kind='analyze', status='queued')
                with store.transaction() as db:
                    db.execute('INSERT INTO jobs(id,owner,state,document,created) VALUES(?,?,?,?,?)',
                               (old['id'], 'owner', old['status'], json.dumps(old), 1))
                self.assertIsNone(store.claim('import-worker'))

                sources = []
                for name in ('s2-a.mp4', 's1-a.mp4'):
                    with (store.config.root / 'public/media' / name).open('rb') as video:
                        upload = api.post('/api/media', files={'file': (name, video, 'video/mp4')})
                    self.assertEqual(upload.status_code, 200, upload.text)
                    sources.append(dict(source='srv:' + upload.json()['media']['assetId'], name=name))
                project_id = uid()
                body = dict(kind='analyze', requestId=uid(), projectId=project_id, sources=sources, split=False,
                            newProject=dict(id=project_id, name='Ручной монтаж', mode='edit'))
                for options in (dict(split=True), dict(transcribe=True), dict(describe=True), dict(kind='video'),
                                dict(newProject=dict(body['newProject'], mode='adapt'))):
                    self.assertEqual(api.post('/api/submit', json=body | options).status_code, 403)
                self.assertEqual(api.post('/api/jobs/' + old['id'] + '/resume', json={}).status_code, 403)
                response = api.post('/api/submit', json=body)
                self.assertEqual(response.status_code, 200, response.text)
                job_id = response.json()['ids'][0]
                self.assertEqual(api.post('/api/jobs/' + job_id + '/cancel', json={}).status_code, 200)
                self.assertEqual(api.post('/api/jobs/' + job_id + '/resume', json={}).status_code, 200)
                row = store.claim('import-worker')
                self.assertEqual(row['id'], job_id)
                self.assertTrue(row['value']['manualImport'])
                self.assertFalse(row['value']['request']['transcribe'])
                self.assertFalse(row['value']['request']['describe'])
                context = Context(Worker(store, app.state.media, None, app.state.vault), row)
                store.finish(job_id, 'import-worker', analyze(row, context, app.state.media))
                project = api.get('/api/workspace').json()['workspace']['projects'][0]
                self.assertEqual([s['name'] for s in project['scenes']], [item['name'] for item in sources])
                self.assertEqual(store.job(old['id'])['state'], 'queued')
                self.assertIsNone(store.claim('import-worker'))


class StudioTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app(Config(data=Path(self.temp.name), worker=False))
        self.api = TestClient(self.app)
        self.store, self.media = self.app.state.store, self.app.state.media
        self.assertEqual(self.api.post('/api/session', json={}).status_code, 200)
        self.app.state.vault.save('owner', {'openaiKey':'fixture','viduKey':'fixture','imageModel':'gpt-image-2'})
        material = self.app.state.media.config.root / 'public' / 'media'
        self.still = '/' + next(material.glob('*.webp')).relative_to(material.parent).as_posix()
        frames = [dict(at=0,image=self.still), dict(at=2.9,image=self.still)]
        self.scenes = [scene(str(i),i*3,3,'/media/s1-a.mp4',frames,'A film still') for i in range(2)]
        self.project=dict(id=uid(),mode='adapt',name='Test',style='',resolution='540p',scenes=self.scenes,visuals=[],customStyles=[])
        self.modify(lambda w: w.update(projects=[self.project], active=self.project['id']))

    def tearDown(self):
        self.api.close()
        self.temp.cleanup()

    def modify(self, fn):
        snapshot=self.api.get('/api/workspace').json()
        fn(snapshot['workspace'])
        response=self.api.put('/api/workspace',json=snapshot)
        self.assertEqual(response.status_code,200,response.text)

    def batch(self, kind):
        return dict(kind=kind,projectId=self.project['id'],model='gpt-image-2' if kind=='image' else 'viduq3-turbo',operation='batch')
    def plan(self, body):
        response=self.api.post('/api/plan',json=body)
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def submit(self, body):
        response=self.api.post('/api/submit',json=body)
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def image(self):
        path=self.media.temporary('.jpg')
        from PIL import Image
        Image.new('RGB',(16,16),'#a7b9f0').save(path)
        return self.media.save('owner',path,'Test.jpg','image/jpeg')

    def test_revoice_mounted_lines_uses_current_reference_and_preserves_uploaded_version(self):
        from copy import deepcopy
        from server.providers import Providers
        from server.studio import ref
        from server.voice_catalog import RUNWARE_REFERENCE_MODEL
        from server.voiceover import plan_lines, reference_speech_body, voice_inputs_match
        from server.worker import Context, Worker

        actor, look = uid(), uid()
        project_id, scene_id = self.project['id'], self.scenes[0]['id']
        track = '/media/station.wav'
        reference_file = self.media.temporary('.wav')
        reference_file.write_bytes(self.media.path('owner', ref(track)).read_bytes())
        from server.media import inspect
        reference = 'srv:' + self.media.save('owner', reference_file, 'Новый голос.wav', 'audio/wav', inspect(reference_file))['assetId']
        line = dict(text='Текст из монтажа', original='Другая редакция', character=actor, start=.25, end=1.4,
                    duration=1.15, language='ru', voice='Russian_BrightHeroine', emotion='neutral', url=track)
        def prepare(w):
            project = w['projects'][0]
            project['visuals'] = [dict(id=actor, name='Нина', kind='Персонаж',
                looks=[dict(id=look, name='Новый образ', image=self.still, voice=dict(language='ru',
                    sample=dict(url=reference, name='Новый голос', text='Пробная запись')))])]
            shot = project['scenes'][0]
            shot.update(bindings={actor: look}, script='Нина говорит «Текст сценария».',
                        dialogue=dict(status='ready', edited=True, language='ru', cues=[dict(kind='speech', text='Текст из реплик',
                                      character=actor, start=0, end=1, language='ru', speaker='off')]),
                        voiceover=dict(track=track, target='ru', seconds=3, lines=[line]))
            shot['mix']['voice'].update(url=track, offset=.1)
        self.modify(prepare)
        vault = self.app.state.vault
        vault.save('owner', {'runwareKey': 'fixture', 'falKey': 'fixture'})
        revision = self.api.get('/api/studio/settings').json()['revision']
        self.api.put('/api/studio/settings/assignments', json=dict(revision=revision,
                     assignments={'voice-reference': RUNWARE_REFERENCE_MODEL})).raise_for_status()
        body = dict(kind='voiceover', operation='batch', projectId=project_id, sceneIds=[scene_id], speech=True,
                    speechFirst=True, ambience=False, music=False, replaceVoice=True, targetLanguage='original')
        self.assertEqual(self.plan(dict(body, speechSource='dialogue'))['count'], 1)
        mounted = dict(body, speechSource='mounted')
        receipt = self.submit(dict(mounted, planToken=self.plan(mounted)['token'], requestId=uid()))
        row = self.store.claim('mounted')
        self.assertEqual(row['id'], receipt['ids'][0])
        job, project = row['value'], self.store.scene('owner', project_id, scene_id)[0]
        shot = project['scenes'][0]
        inputs = job['request']['inputs']
        self.assertEqual(inputs['dialogue']['cues'][0]['text'], line['text'])
        self.assertEqual(inputs['actors'][0]['voice'], project['visuals'][0]['looks'][0]['voice'])
        self.assertEqual(job['inferenceProfiles']['voice-reference']['templateId'], RUNWARE_REFERENCE_MODEL)
        self.assertTrue(voice_inputs_match(project, shot, job))
        recast = deepcopy(project)
        recast['visuals'][0]['looks'][0]['voice']['sample']['url'] = '/media/other.wav'
        self.assertFalse(voice_inputs_match(recast, shot, job))
        engine = Providers(self.store, self.media, vault)
        context = Context(Worker(self.store, self.media, engine, vault), row)
        lines = plan_lines(row, context, engine, inputs, 'original', 3, soundtrack=True)
        self.assertEqual([item['text'] for item in lines], [line['text']])
        with patch.object(engine, 'runware_upload', return_value='fixture-audio-id') as upload:
            native = reference_speech_body(engine, row, context, context.state(), lines[0], inputs['actors'][0]['voice'])
        self.assertEqual(upload.call_count, 1)
        self.assertEqual((native['inputs']['audio'], native['speech']['text'], native['settings']['transcript']),
                         ('fixture-audio-id', line['text'], 'Пробная запись'))
        copy = self.media.temporary('.wav')
        copy.write_bytes(self.media.path('owner', ref(track)).read_bytes())
        new_track = 'srv:' + self.media.save('owner', copy, 'Дубль.wav', 'audio/wav', inspect(copy))['assetId']
        self.store.finish(row['id'], 'mounted', dict(track=new_track, voiceover=dict(target='ru', seconds=3, lines=[line])))
        project, shot = self.store.scene('owner', project_id, scene_id)
        self.assertEqual(shot['mix']['voice']['url'], new_track)
        archive = next(j for j in self.store.workspace('owner')['workspace']['jobs'] if j.get('output') == track)
        action = f'/api/projects/{project_id}/scenes/{scene_id}/audio-version'
        restored = self.api.post(action, json=dict(jobId=archive['id'], previous=new_track, revision=shot['revision']))
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(restored.json()['scene']['mix']['voice']['offset'], .1)

    def test_mounted_upload_recognition_and_deleting_the_only_version(self):
        from server.studio import ref
        from server.voiceover import mounted_speech_inputs, plan_lines
        from unittest.mock import Mock

        project_id, scene_id = self.project['id'], self.scenes[0]['id']
        track, speaker = '/media/station.wav', uid()
        def prepare(w):
            p = w['projects'][0]
            p['visuals'] = [dict(id=speaker, name='Нина', kind='Персонаж', looks=[])]
            s = p['scenes'][0]
            s['script'] = 'Нина говорит «Слова сценария».'
            s['mix']['voice'].update(url=track, offset=.4)
        self.modify(prepare)
        project, shot = self.store.scene('owner', project_id, scene_id)
        data = mounted_speech_inputs(project, shot)
        engine, context = Mock(media=self.media, store=self.store), Mock()
        context.state.return_value = {}
        fixture = dict(status='ready', phrases=[dict(kind='speech', start=.6, end=1.4, language='ru',
                      words=[dict(text='Звукозапись', start=.6, end=1.4, confidence=.99)])])
        row = dict(owner='owner', value=dict(projectId=project_id, sceneId=scene_id, request={}))
        with patch('server.voiceover.transcript', return_value=fixture) as recognition:
            result = plan_lines(row, context, engine, data, 'original', 3, soundtrack=True)
        self.assertEqual(recognition.call_args.args[2], ref(track))
        self.assertEqual((result[0]['text'], result[0]['character']), ('Звукозапись', speaker))
        # Creating speech from the script can also replace an untracked upload.
        from server.studio import apply_result
        from server.voiceover import voice_job
        from server.voice_catalog import RUNWARE_SPEECH_MODEL
        copy = self.store.workspace('owner')['workspace']
        film = copy['projects'][0]
        fresh = voice_job(film, film['scenes'][0], 'original', soundtrack=True,
                          synthesis=dict(model=RUNWARE_SPEECH_MODEL, speed=1, pause=0, emotion=''))
        fresh.update(id=uid(), status='done', time=10)
        archived = apply_result(copy, fresh, dict(track='srv:' + uid(), voiceover=dict(seconds=3, lines=[])))
        self.assertEqual((archived['output'], archived['audioOffset']), (track, .4))
        delete = '/api/v1/actions/delete_audio_version'
        body = dict(projectId=project_id, sceneId=scene_id, revision=shot['revision'], role='voice', previous=track)
        self.assertEqual(self.api.post(delete, json=dict(body, previous='/media/older.wav')).status_code, 409)
        removed = self.api.post(delete, json=body)
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertEqual(self.store.scene('owner', project_id, scene_id)[1]['mix']['voice']['url'], '')

    def test_film_music_runpod_from_plan_to_scene_mix(self):
        import base64
        import httpx
        from copy import deepcopy
        from server import film_music
        from server.media import ffmpeg
        from server.model_catalog import ACE_PROVIDER, ACE_STEP
        from server.providers import Providers
        from server.worker import Context, Worker

        vault = self.app.state.vault
        endpoint = 'https://api.runpod.ai/v2/fixture-music'
        revision = self.api.get('/api/studio/settings').json()['revision']
        self.api.put('/api/studio/settings/providers/' + ACE_PROVIDER, json=dict(revision=revision,
                     adapter='runpod', label='Runpod ACE', baseUrl=endpoint, key='fixture')).raise_for_status()
        fader = dict(gain=.15, fadeIn=.3, fadeOut=.4, muted=False)
        self.modify(lambda w: w['projects'][0]['scenes'][1].update(audioLanes=dict(music=fader)))
        body = dict(kind='audio', operation='film-music', description='Мягкое фортепиано', bpm=82, projectId=self.project['id'])
        plan = self.api.post('/api/v1/jobs/plan', json=body).raise_for_status().json()
        self.assertEqual((plan['count'], plan['rows'][0]['modelId'], plan['rows'][0]['audioLane']), (1, ACE_STEP, 'music'))
        receipt = self.api.post('/api/v1/jobs', json=dict(body, planToken=plan['token'], requestId=uid())).raise_for_status().json()
        self.assertEqual(self.api.post('/api/v1/jobs/plan', json=body).status_code, 409)
        row = self.store.claim('music')
        self.assertEqual(row['id'], receipt['ids'][0])
        engine = Providers(self.store, self.media, vault)
        context = Context(Worker(self.store, self.media, engine, vault), row)
        fixture = self.media.temporary('.mp3')
        ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=350:duration=10', fixture])
        reply = dict(id='music-fixture', status='COMPLETED', output=dict(files=[
            dict(kind='audio', filename='score.mp3', data=base64.b64encode(fixture.read_bytes()).decode())]))
        with patch.object(engine, 'paid', return_value=dict(id='music-fixture')) as submit, patch.object(
                engine, 'request', return_value=httpx.Response(200, json=reply)) as poll:
            result = engine.generate(row, context)
        self.assertEqual(submit.call_args.args[3], endpoint + '/run')
        graph = submit.call_args.kwargs['json']['input']['workflow']
        self.assertEqual((graph['4']['inputs']['bpm'], graph['4']['inputs']['duration'], graph['10']['class_type']),
                         (82, 10, 'SaveAudioMP3'))
        self.assertEqual(poll.call_args.args[1], endpoint + '/status/music-fixture')
        self.store.finish(row['id'], 'music', result)
        project = self.store.workspace('owner')['workspace']['projects'][0]
        self.assertEqual((project['musicBed']['duration'], project['musicBed']['gain']), (6, .35))
        self.assertEqual(project['scenes'][1]['audioLanes']['music'], fader)
        self.assertEqual(self.api.get('/api/v1/projects/' + project['id'] + '/audio?group=music').status_code, 200)
        altered = deepcopy(project)
        altered.pop('musicBed')
        altered['scenes'][1]['seconds'] += 1
        stale = deepcopy(row['value'])
        film_music.apply(altered, stale, result)
        self.assertEqual(stale['status'], 'stale')
        self.assertNotIn('musicBed', altered)

    def claim_audio(self, body):
        from server.providers import Providers
        from server.worker import Context, Worker

        body = dict(body, projectId=self.project['id'])
        plan = self.api.post('/api/v1/jobs/plan', json=body).raise_for_status().json()
        self.assertEqual(plan['count'], 1, plan['rows'])
        receipt = self.api.post('/api/v1/jobs', json=dict(body, requestId=uid(), planToken=plan['token'])).raise_for_status().json()
        row = self.store.claim('audio-fixture')
        self.assertEqual([row['id']], receipt['ids'])
        vault = self.app.state.vault
        engine = Providers(self.store, self.media, vault)
        return plan, row, engine, Context(Worker(self.store, self.media, engine, vault), row)

    def enable_score_fixture(self):
        from server.model_catalog import ACE_PROVIDER
        revision = self.api.get('/api/studio/settings').json()['revision']
        self.api.put('/api/studio/settings/providers/' + ACE_PROVIDER, json=dict(revision=revision,
                     adapter='runpod', label='Runpod ACE', baseUrl='https://api.runpod.ai/v2/fixture-music',
                     key='fixture')).raise_for_status()

    def audio_fixture(self, frequency, seconds):
        from server.media import ffmpeg
        path = self.media.temporary('.mp3')
        source = f'sine=frequency={frequency}' if frequency else 'anullsrc=r=48000'
        ffmpeg(['-f', 'lavfi', '-i', source, '-t', seconds, '-ar', 48000, '-ac', 2, path])
        return path

    def test_audio_story_explicit_ace_and_mirelo_checkpoint_and_price(self):
        import base64
        import httpx
        from server.model_catalog import ACE_STEP, MIRELO_MODEL
        from server.providers import MUSIC_MODEL
        from server.timeline_audio import generate_timeline_audio

        self.app.state.vault.save('owner', dict(runwareKey='fixture', falKey='fixture'))
        self.enable_score_fixture()
        settings = self.api.get('/api/providers').json()
        self.assertEqual(settings['defaults']['musicModel'], MUSIC_MODEL)
        self.assertTrue(next(m for m in settings['catalog']['audio'] if m['id'] == ACE_STEP)['storyMusic'])
        body = dict(kind='voiceover', operation='batch', speech=False, ambience=True, music=True,
                    musicModel=ACE_STEP, effectsModel=MIRELO_MODEL, bpm=118, effectSteps=13, replaceMusic=True)
        plan, row, engine, context = self.claim_audio(body)
        self.assertEqual({item['modelId'] for item in plan['rows']}, {MIRELO_MODEL, ACE_STEP})
        self.assertEqual({item['audioLane'] for item in plan['rows']}, {'effects'})
        spots = [dict(index=0, focus='music', music='Swing piano', ambience='River breeze'),
                 dict(index=1, focus='music', music='=', ambience='=')]
        mp3 = base64.b64encode(self.audio_fixture(550, 10).read_bytes()).decode()
        posted = []
        def transport(method, url, **kwargs):
            if method == 'POST':
                payload = kwargs['json']
                posted.append(payload)
                if isinstance(payload, list):
                    return httpx.Response(200, json=dict(data=[dict(taskUUID=payload[0]['taskUUID'],
                          audioURL='https://fixture.invalid/wind', cost=.0015)]))
                self.assertEqual(url, 'https://api.runpod.ai/v2/fixture-music/run')
                return httpx.Response(200, json=dict(id='cue-a', status='IN_QUEUE'))
            self.assertTrue(url.endswith('/status/cue-a'))
            return httpx.Response(200, json=dict(id='cue-a', status='COMPLETED',
                    output=dict(files=[dict(kind='audio', filename='score.mp3', data=mp3)])))
        with patch('server.sound_design.director_call', return_value={'output': json.dumps(dict(shots=spots))}), \
             patch.object(engine, 'request', side_effect=transport), \
             patch.object(self.media, 'download', return_value=self.audio_fixture(330, 6)):
            result = generate_timeline_audio(row, context, engine)
            # Re-enter after a worker restart. Neither the spotting nor paid recordings run twice.
            generate_timeline_audio(row, context, engine)
        self.assertEqual(len(posted), 2)
        self.assertEqual((posted[0][0]['steps'], posted[0][0]['duration']), (13, 6))
        audio = posted[1]['input']['workflow']['4']['inputs']
        self.assertEqual((audio['duration'], audio['bpm']), (10, 118))
        self.assertIn('Swing piano', audio['tags'])
        self.store.finish(row['id'], row['lease'], result)
        project = self.store.workspace('owner')['workspace']['projects'][0]
        self.assertNotIn('musicBed', project)
        for scene in project['scenes']:
            for role in ('music', 'ambience'):
                self.assertTrue(scene['mix'][role]['url'])
        repeated = self.api.post('/api/v1/jobs/plan', json=dict(body, projectId=project['id'])).raise_for_status().json()
        music = [r for r in repeated['rows'] if r['stage'] == 'music']
        self.assertIsNone(music[0]['quote']['amount'])
        self.assertFalse(music[0]['plannedSilence'])
        self.assertTrue(music[1]['sharedTrack'])
        # A new effects setting does not invalidate a mounted music source across this cut.
        partial = dict(body, projectId=project['id'], sceneId=self.scenes[1]['id'], ambience=False)
        partial.pop('effectsModel')
        partial.pop('effectSteps')
        def cue_cost(**changes):
            plan = self.api.post('/api/v1/jobs/plan', json=dict(partial, **changes)).raise_for_status().json()
            return next(r['quote']['amount'] for r in plan['rows'] if r['stage'] == 'music')
        self.assertEqual(cue_cost(), 0)
        self.assertIsNone(cue_cost(bpm=80))
        self.assertEqual(cue_cost(musicModel=MUSIC_MODEL), .6)

    def test_audio_folder_mirelo_and_film_profile_opt_in(self):
        import base64
        import httpx
        from server.model_catalog import ACE_STEP, MIRELO_MODEL
        self.app.state.vault.save('owner', dict(runwareKey='fixture'))
        self.enable_score_fixture()
        folder, hit, tune = uid(), uid(), uid()
        def prepare(w):
            w['projectFolders'] = [dict(id=folder, name='Sounds', content=dict(visuals=[], sounds=[
                dict(id=hit, name='Bell', role='effect', description='Bell strike', seconds=12),
                dict(id=tune, name='Tune', role='music', description='Jazz piano', seconds=11)]))]
            project = w['projects'][0]
            project['folderId'] = folder
            project['scenes'][0]['soundBindings'] = [dict(soundId=hit, at=.5, gain=.8)]
        self.modify(prepare)
        self.assertFalse(self.api.get('/api/providers').json()['rolesReady']['music'])
        body = dict(kind='audio', operation='folder-sound', soundId=hit)
        plan, row, engine, context = self.claim_audio(dict(body, model=MIRELO_MODEL, effectSteps=9))
        self.assertEqual(plan['rows'][0]['seconds'], 10)
        def accept(*args, **kwargs):
            audio = kwargs['json'][0]
            self.assertEqual((audio['duration'], audio['steps']), (10, 9))
            return dict(data=[dict(taskUUID=audio['taskUUID'], audioURL='https://fixture.invalid/hit')])
        with patch.object(engine, 'paid', side_effect=accept), patch.object(
                self.media, 'download', return_value=self.audio_fixture(880, 1)):
            result = engine.generate(row, context)
        self.store.finish(row['id'], row['lease'], result)
        scene = self.store.workspace('owner')['workspace']['projects'][0]['scenes'][0]
        self.assertEqual(scene['folderSounds'][0]['url'], self.store.job(row['id'])['value']['output'])
        plan, row, engine, context = self.claim_audio(dict(body, model=ACE_STEP, soundId=tune, bpm=73))
        mp3 = base64.b64encode(self.audio_fixture(390, 11).read_bytes()).decode()
        reply = dict(id='tune', status='COMPLETED', output=dict(files=[dict(kind='audio', filename='tune.mp3', data=mp3)]))
        with patch.object(engine, 'paid', return_value=dict(id='tune')) as submitted, patch.object(
                engine, 'request', return_value=httpx.Response(200, json=reply)):
            result = engine.generate(row, context)
        self.assertEqual(submitted.call_args.kwargs['json']['input']['workflow']['4']['inputs']['bpm'], 73)
        self.store.finish(row['id'], row['lease'], result)
        w = self.store.workspace('owner')['workspace']
        self.assertTrue(w['projectFolders'][0]['content']['sounds'][1]['url'])
        self.assertNotIn('musicBed', w['projects'][0])

    def test_audio_fal_film_music_is_instrumental_and_matches_timeline(self):
        import httpx
        from server.providers import MUSIC_MODEL
        self.app.state.vault.save('owner', dict(falKey='fixture'))
        plan, row, engine, context = self.claim_audio(dict(kind='audio', operation='film-music',
                model=MUSIC_MODEL, description='Solo guitar'))
        responses = [httpx.Response(200, json=dict(status='COMPLETED')),
                     httpx.Response(200, json=dict(audio=dict(url='https://fixture.invalid/song')))]
        with patch.object(engine, 'paid', return_value=dict(request_id='music-test')) as sent, \
             patch.object(engine, 'request', side_effect=responses), \
             patch.object(self.media, 'download', return_value=self.audio_fixture(600, 6)):
            result = engine.generate(row, context)
        native = sent.call_args.kwargs['json']
        self.assertTrue(native['force_instrumental'])
        self.assertEqual(native['music_length_ms'], 6000)
        self.assertEqual(plan['rows'][0]['seconds'], 6)
        self.store.finish(row['id'], row['lease'], result)
        project = self.store.workspace('owner')['workspace']['projects'][0]
        self.assertEqual(project['musicBed']['duration'], 6)
        self.assertTrue(project['musicBed']['url'])
        self.assertTrue(all(not scene['mix']['music']['url'] for scene in project['scenes']))

    def test_audio_direct_effect_limits_prompt_and_rejects_silence(self):
        from server.model_catalog import MIRELO_MODEL
        self.app.state.vault.save('owner', dict(runwareKey='fixture'))
        body = dict(kind='audio', operation='single', sceneId=self.scenes[0]['id'], model=MIRELO_MODEL,
                    seconds=12, description='Distant waterfall', effectSteps=17)
        plan, row, engine, context = self.claim_audio(body)
        item = plan['rows'][0]
        self.assertEqual((item['seconds'], item['promptPreview'], item['audioLane']), (10, body['description'], 'effects'))
        self.assertEqual(row['value']['request']['effectSteps'], 17)
        with patch.object(self.media, 'download', side_effect=TimeoutError('interrupted')):
            with self.assertRaises(TimeoutError):
                engine.download_result(row, context, 'https://fixture.invalid/recover', 'audio')
        self.assertFalse(context.state().get('providerTerminalError'))
        broken = self.media.temporary('.mp3')
        broken.write_bytes(b'bad audio')
        with patch.object(self.media, 'download', return_value=broken):
            with self.assertRaisesRegex(ValueError, 'повреждённую'):
                engine.download_result(row, context, 'https://fixture.invalid/broken', 'audio')
        self.assertTrue(context.state()['providerTerminalError'])
        self.assertFalse(broken.exists())
        with patch.object(self.media, 'download', return_value=self.audio_fixture(0, 2)):
            with self.assertRaisesRegex(ValueError, 'пустую'):
                engine.download_result(row, context, 'https://fixture.invalid/silence', 'audio')
        self.assertTrue(context.state()['providerTerminalError'])
        self.assertFalse(self.store.workspace('owner')['workspace']['projects'][0]['scenes'][0]['mix']['ambience']['url'])

    def test_effects_and_sample_models_respect_explicit_provider_settings(self):
        from server.model_catalog import MIRELO_MODEL
        from server.providers import Providers
        from server.voice_catalog import RUNWARE_SPEECH_MODEL, VOICE_DESIGN_MODELS

        self.app.state.vault.save('owner', {'runwareKey': 'fixture', 'falKey': 'fixture'})
        scene_id, actor = self.scenes[0]['id'], uid()
        self.modify(lambda w: w['projects'][0].update(visuals=[dict(id=actor, kind='Персонаж', name='Нина', looks=[])]))
        body = dict(kind='voiceover', operation='batch', projectId=self.project['id'], sceneIds=[scene_id],
                    speechFirst=True, speech=False, ambience=True, music=False, effectsModel=MIRELO_MODEL,
                    effectSteps=12, ambiencePrompt='Ветер в камышах')
        response = self.submit(dict(body, planToken=self.plan(body)['token'], requestId=uid()))
        job = self.store.job(response['ids'][0])['value']
        self.assertEqual((job['provider'], job['modelProfile']['templateId']), ('runware', MIRELO_MODEL))
        native = Providers(self.store, self.media, self.app.state.vault).audio_body(job['request'], 'runware')
        self.assertEqual((native['model'], native['steps'], native['positivePrompt']), (MIRELO_MODEL, 12, body['ambiencePrompt']))
        self.assertEqual(self.api.post('/api/plan', json=dict(body, effectSteps=31)).status_code, 400)
        sample = dict(kind='voice-sample', projectId=self.project['id'], visualId=actor, targetLanguage='ru',
                      text='Пробная запись', description='Низкий голос', speechSpeed=.9, voicePitch=-4)
        self.assertEqual(self.api.post('/api/plan', json=dict(sample, model=RUNWARE_SPEECH_MODEL)).status_code, 400)
        model = VOICE_DESIGN_MODELS['runware'][0]
        job_id = self.submit(dict(sample, model=model, requestId=uid()))['ids'][0]
        sample_job = self.store.job(job_id)['value']
        self.assertEqual((sample_job['inferenceProfiles']['voice-sample']['templateId'], sample_job['request']['speed'],
                          sample_job['request']['pitch']), (model, .9, -4))

    def test_project_dates_follow_content_edits_and_backfill_legacy_history(self):
        from copy import deepcopy
        first = self.project['id']
        other = deepcopy(self.project) | dict(id=uid(), name='Другой фильм')
        self.modify(lambda w: w['projects'].append(other))
        def dates():
            return {p['id']: p['updatedAt'] for p in self.api.get('/api/workspace').json()['workspace']['projects']}
        original = dates()
        self.modify(lambda w: w.update(active=other['id']))
        self.modify(lambda w: w['prefs'].update(compact=True))
        self.assertEqual(dates(), original)
        self.modify(lambda w: w['projects'][0]['scenes'][0]['mix']['music'].update(gain=.2))
        edited = dates()
        self.assertGreater(edited[first], original[other['id']])
        self.assertEqual(edited[other['id']], original[other['id']])
        with self.store.transaction() as db:
            w = self.store.workspace('owner', db)['workspace']
            for p in w['projects']:
                p.pop('updatedAt')
                p['created'] = 100
            w['log'] = [dict(projectId=first, time=250, text='Изменена сцена'),
                        dict(project=other['name'], time=175, text='Изменена сцена'),
                        dict(projectId=other['id'], time=300, text='Скачан пакет проекта')]
            db.execute('UPDATE workspaces SET document=? WHERE owner=?', (json.dumps(w), 'owner'))
        self.assertEqual(dates(), {first: 250, other['id']: 175})
        self.modify(lambda w: w.update(active=first))
        self.assertEqual(dates(), {first: 250, other['id']: 175})

    def test_timeline_filmstrip_samples_real_frames_across_the_take(self):
        from io import BytesIO
        from PIL import Image, ImageChops
        from server.media import ffmpeg
        path = self.media.temporary('.mp4')
        ffmpeg(['-f', 'lavfi', '-i', 'testsrc2=size=192x108:rate=12:duration=2', '-c:v', 'libx264', path])
        clip = self.media.save('owner', path)
        take = dict(id='strip-test', url='srv:' + clip['assetId'], poster=self.still, start=.25, duration=1.5, model='fixture')
        self.modify(lambda w: w['projects'][0]['scenes'][0].update(takes=[take]))
        route = '/api/projects/{}/scenes/{}/takes/strip-test/filmstrip'.format(self.project['id'], self.scenes[0]['id'])
        response = self.api.get(route, params={'count': 4})
        self.assertEqual(response.status_code, 200, response.headers)
        image = Image.open(BytesIO(response.content))
        self.assertEqual(image.size, (512, 72))
        self.assertIsNotNone(ImageChops.difference(image.crop((0,0,128,72)), image.crop((384,0,512,72))).getbbox())
        self.assertEqual(self.api.get(route, params={'count': 4}).content, response.content)
        self.assertEqual(self.api.get(route.replace('strip-test', 'absent')).status_code, 404)

    def test_project_deletion_removes_private_media_jobs_and_caches_only(self):
        from copy import deepcopy
        from server.studio import fingerprint
        first = self.project['id']
        second = deepcopy(self.project)
        second.update(id=uid(), name='Другой фильм')
        shared, private, detached, output = [self.image()['assetId'] for _ in range(4)]
        paths = {i: self.media.path('owner', {'assetId': i}) for i in (shared, private, detached, output)}
        tasks = self.store.config.data / 'tasks'
        self.project['scenes'][0]['frames'][0]['image'] = 'srv:' + shared
        self.project['scenes'][0]['keys']['first']['image'] = 'srv:' + private
        self.project['scenes'][0]['sketch'] = 'srv:' + detached
        second['scenes'][0]['sketch'] = 'srv:' + shared
        self.modify(lambda w: w.update(projects=[self.project, second]))
        self.modify(lambda w: w['projects'][0]['scenes'][0].update(sketch=''))
        job = self.submit(dict(kind='export', draft=True, projectId=first, requestId=uid()))['ids'][0]
        self.store.patch_job(job, {'output': 'srv:' + output})
        private_cache = tasks / 'source-frames' / private
        shared_cache = tasks / 'source-frames' / shared
        old_mix = tasks / 'mix-preview' / fingerprint(['owner',first,self.scenes[0]['id'],'result','voice'])
        mix = tasks / 'mix-preview' / fingerprint(['owner',first])
        digest = self.media.record('owner', shared)['sha256']
        waveform = tasks / 'waveforms' / (digest + '.json')
        waveform.parent.mkdir()
        waveform.write_text('{}')
        for folder in (tasks / job, private_cache, shared_cache, mix, old_mix):
            folder.mkdir(parents=True)
            (folder / 'cached').write_bytes(b'test')
        route = '/api/projects/' + first
        preview = self.api.get(route + '/deletion').json()
        self.assertEqual((preview['files'],preview['shared'],preview['jobs']), (3,1,1))
        original = self.api.get('/api/media/' + private)
        partial = self.api.get('/api/media/' + private, headers={'Range': 'bytes=0-15'})
        self.assertEqual((original.status_code, partial.status_code), (200,206))
        for payload in (original, partial):
            self.assertEqual(payload.headers['cache-control'], 'no-store')
        saved = self.api.get('/api/workspace').json()
        response = self.api.request('DELETE',route,json={'token':preview['token']})
        self.assertEqual(response.json(), {'pendingFiles':0})
        for i in (private, detached, output):
            self.assertFalse(paths[i].exists())
            self.assertEqual(self.api.get('/api/media/' + i).status_code, 404)
        self.assertTrue(paths[shared].is_file() and shared_cache.is_dir() and waveform.is_file())
        self.assertFalse(any(x.exists() for x in (private_cache,mix,old_mix,tasks / job)))
        self.assertEqual(self.api.get('/api/jobs/' + job).status_code,404)
        remaining = self.api.get('/api/workspace').json()
        self.assertEqual([p['id'] for p in remaining['workspace']['projects']], [second['id']])
        self.assertEqual(remaining['workspace']['active'],second['id'])
        self.assertFalse(any(e.get('projectId') == first for e in remaining['workspace']['log']))
        self.assertIn(first,remaining['deletedProjectIds'])
        self.assertEqual(self.api.request('DELETE',route,json={'token':preview['token']}).status_code,200)
        saved['revision'] = remaining['revision']
        self.assertEqual(self.api.put('/api/workspace',json=saved).status_code,409)
        route = '/api/projects/' + second['id']
        self.assertEqual(self.api.request('DELETE',route,json=self.api.get(route + '/deletion').json()).status_code,200)
        self.assertFalse(paths[shared].exists() or shared_cache.exists() or waveform.exists())
        empty = self.api.get('/api/workspace').json()['workspace']
        self.assertEqual((empty['projects'],empty['active']),([], ''))

    def test_project_deletion_checks_confirmation_and_retries_locked_file(self):
        from server.project_files import drain_cleanup
        pid = self.project['id']
        route = '/api/projects/' + pid
        other_temp = self.media.temporary('.png')
        other_temp.write_bytes(b'other owner')
        foreign = self.media.save('another',other_temp)['assetId']
        snapshot = self.api.get('/api/workspace').json()
        snapshot['workspace']['projects'][0]['scenes'][0]['sketch'] = 'srv:'+foreign
        self.assertEqual(self.api.put('/api/workspace',json=snapshot).status_code,422)
        with self.store.transaction() as db:  # A historical reference cannot grant ownership.
            db.execute('INSERT INTO project_media VALUES(?,?,?)',('owner',pid,foreign))
        before = self.api.get(route+'/deletion').json()
        self.assertEqual(before['files'],0)
        asset = self.image()['assetId']
        path = self.media.path('owner',{'assetId':asset})
        self.modify(lambda w: w['projects'][0]['scenes'][0].update(sketch='srv:'+asset))
        self.assertEqual(self.api.request('DELETE',route,json=before).status_code,409)
        preview = self.api.get(route+'/deletion').json()
        with patch.object(Path,'unlink',side_effect=PermissionError):
            response = self.api.request('DELETE',route,json=preview)
        self.assertEqual(response.json(),{'pendingFiles':1})
        self.assertTrue(path.is_file())
        self.assertEqual(self.api.get('/api/media/'+asset).status_code,404)
        self.assertEqual(drain_cleanup(self.store),0)
        self.assertFalse(path.exists())
        self.assertTrue(self.media.path('another',{'assetId':foreign}).is_file())
        with TestClient(self.app) as stranger:
            self.assertEqual(stranger.get(route+'/deletion').status_code,401)
            self.assertEqual(stranger.request('DELETE',route,json=preview).status_code,401)

    def test_delete_while_worker_is_generating_cleans_late_files(self):
        import threading
        import time
        from types import SimpleNamespace
        from server.worker import Worker

        entered, release = threading.Event(), threading.Event()
        paths = []
        def generate(row, context):
            self.image()  # Output exists on disk, still absent from the project and job.
            entered.set()
            release.wait(8)
            late = self.media.temporary('.png')
            late.write_bytes(b'late output')
            paths.append(late)
            return {'image': self.media.save(row['owner'], late)}

        body = self.batch('image') | dict(operation='single',slot='first',sceneIds=[self.scenes[0]['id']],requestId=uid())
        self.submit(body)
        worker = Worker(self.store,self.media,SimpleNamespace(generate=generate),self.app.state.vault)
        worker.start()
        try:
            self.assertTrue(entered.wait(8))
            route = '/api/projects/' + self.project['id']
            preview = self.api.get(route+'/deletion').json()
            self.assertEqual((preview['running'],preview['files']),(1,1))
            self.assertGreater(self.api.request('DELETE',route,json=preview).json()['pendingFiles'],0)
            self.assertEqual(self.api.post('/api/submit',json=body).status_code,410)
            self.assertEqual(self.api.get('/api/workspace').json()['workspace']['jobs'],[])
            release.set()
            deadline = time.monotonic()+8
            while time.monotonic()<deadline:
                with self.store.connect() as db:
                    if not db.execute('SELECT 1 FROM file_cleanup').fetchone(): break
                time.sleep(.025)
            self.assertTrue(paths)
            self.assertFalse(any(self.store.config.data.joinpath('media').iterdir()))
            self.assertFalse(paths[0].parent.exists())
            self.assertTrue(all(t.is_alive() for t in worker.threads))
        finally:
            release.set()
            worker.stop()

    def test_deletion_finishes_after_an_inflight_frame_read(self):
        from server.project_files import drain_cleanup
        asset = self.image()['assetId']
        self.modify(lambda w: w['projects'][0]['scenes'][0].update(sketch='srv:'+asset))
        route = '/api/projects/' + self.project['id']
        cache = self.store.config.data / 'tasks' / 'source-frames' / asset
        with self.store.reading_cache():
            preview = self.api.get(route+'/deletion').json()
            self.assertGreater(self.api.request('DELETE',route,json=preview).json()['pendingFiles'],0)
            cache.mkdir(parents=True)
            (cache/'0.png').write_bytes(b'late decoded frame')
        self.assertEqual(drain_cleanup(self.store),0)
        self.assertFalse(cache.exists())

    def test_removed_processor_keeps_results_and_cannot_resume(self):
        from server.store import Store

        scene = self.scenes[0]
        body = dict(kind='lipsync', projectId=self.project['id'], sceneId=scene['id'], requestId=uid())
        self.assertEqual(self.api.post('/api/submit', json=body).status_code, 400)
        self.assertNotIn('lipsync', self.api.get('/api/providers').json()['analysis'])

        original = dict(scene['source'], id=uid(), model='Vidu', version=5)
        derived = dict(original, id=uid(), version=6, parentTakeId=original['id'], parentVersion=5)
        self.modify(lambda w: w['projects'][0]['scenes'][0].update(takes=[original, derived], takeId=original['id']))
        statuses = ('queued', 'running', 'cancelled', 'error', 'done')
        legacy = {status: dict(id=uid(), kind='video', processor='lipsync', status=status, phase=status)
                  for status in statuses}
        legacy['done']['output'] = derived['url']
        ordinary = dict(id=uid(), kind='video', status='queued', phase='queued')
        with self.store.transaction() as db:
            for job in [*legacy.values(), ordinary]:
                db.execute("INSERT INTO jobs(id,owner,state,document,created) VALUES(?,'owner',?,?,0)",
                           (job['id'], job['status'], json.dumps(job)))
        Store(self.store.config)
        for status in statuses[:-1]:
            job = self.api.get('/api/jobs/' + legacy[status]['id']).json()
            self.assertEqual(job['phase'], 'archived')
            self.assertEqual(job['status'], 'cancelled' if status in ('queued', 'running') else status)
            self.assertEqual(self.api.post('/api/jobs/' + job['id'] + '/resume', json={}).status_code, 410)
        self.assertEqual(self.store.job(legacy['done']['id'])['value'], legacy['done'])
        self.assertEqual(self.store.claim('test')['id'], ordinary['id'])
        saved = self.api.get('/api/workspace').json()['workspace']['projects'][0]['scenes'][0]
        self.assertEqual((saved['takes'], saved['takeId']), ([original, derived], original['id']))

    def test_timed_dialogue_keeps_original_words_and_scaled_visual_beats(self):
        from server.dialogue import scene_dialogue
        from server.studio import native_request, plan_spec, signature
        src = dict(status='ready',language='ja',phrases=[dict(start=15.5,end=17.6,kind='speech',words=[
            dict(start=15.5,end=16.1,text='前',confidence=.95), dict(start=16.3,end=16.8,text='待',confidence=.96),
            dict(start=16.8,end=17.6,text='って',confidence=.97)])])
        shot = self.scenes[0]
        shot.update(seconds=2, script='1. Overview: Close-up. Lips are moving and say: "misheard".\n2. Composition: ' + 'details '*700
                    + '\n7. Timeline: At 16.500s his mouth opens.\n9. Audio/dialogue: No reliable dialogue transcription was supplied for this interval.')
        shot['source'].update(start=16,duration=2)
        before = signature(self.project,shot,'image','first'), signature(self.project,shot,'video')
        shot['dialogue'] = scene_dialogue(src,16,2)
        self.assertEqual(shot['dialogue']['cues'][0]['text'],'待って')
        self.assertEqual(scene_dialogue(src,15,1)['cues'][0]['text'],'前')
        self.assertEqual(scene_dialogue(src,18,1)['status'],'no_speech')
        req = native_request(self.project,shot,plan_spec(self.project,shot,'video','viduq3-turbo',seconds=4))
        self.assertIn('0.600–3.200s',req['prompt'])
        self.assertIn('1.600s って',req['prompt'])
        self.assertIn('1.000s his mouth opens',req['prompt'])
        self.assertIn('待って', req['prompt'])
        self.assertNotIn('No reliable', req['prompt'])
        self.assertNotIn('misheard', req['prompt'])
        self.assertIn('misheard', shot['script'])
        self.assertEqual(before[0],signature(self.project,shot,'image','first'))
        self.assertNotEqual(before[1],signature(self.project,shot,'video'))
        shot['dialogue']['cues'][0].update(kind='uncertain', speaker='off')
        prompt = native_request(self.project,shot,plan_spec(self.project,shot,'video','viduq3-turbo'))['prompt']
        self.assertNotIn('待って',prompt)
        self.assertIn('off-screen',prompt)

    def test_language_routing_and_second_japanese_reading(self):
        from server.analysis.language_id import strong_language
        from server.analysis.japanese_dialogue import combine_readings
        from server.dialogue import scene_dialogue, performance_prompt
        from server.speech_languages import language_mode
        from fastapi import HTTPException
        self.assertTrue(strong_language(('ru',.91,[('ru',.91),('uk',.05)]),3))
        self.assertFalse(strong_language(('ja',.41,[('ja',.41),('ko',.39)]),4))
        self.assertFalse(strong_language(('en',.98,[('en',.98)]),.18))
        self.assertEqual(language_mode({}),'auto')
        self.assertEqual(language_mode({'speechLanguage':'ar'}),'ar')
        with self.assertRaises(HTTPException): language_mode({'speechLanguage':'invented'})
        words = [dict(start=15.78,end=16.18,text='く',confidence=.3),dict(start=16.18,end=16.36,text='そ、',confidence=.98)]
        cues=combine_readings([],words,[('ク',12.04),('ソ',16.16)])
        self.assertEqual(len(cues),1)
        self.assertEqual(combine_readings([],words,[('ク',6),('ソ',6.16)]),[])
        line = dict(start=16.54,end=17.34,kind='uncertain',words=[dict(start=16.54,end=17.34,text='取られた',confidence=.55)])
        checked = combine_readings([line],[],[('取',16.82),('ら',17.14),('れ',18.38),('た',19.22)])
        self.assertEqual(checked[0]['kind'],'speech')
        doc=dict(status='ready',language='mul',phrases=[dict(cues[0],language='ja'), dict(start=16.5,end=17.5,
                 kind='speech',language='en',words=[dict(start=16.5,end=17.5,text=' Go!',confidence=.98)])])
        self.assertEqual(scene_dialogue(doc,14,2)['cues'],[])
        dialogue=scene_dialogue(doc,16,2)
        prompt=performance_prompt(dict(seconds=2,dialogue=dialogue),2)
        self.assertIn('[ja]',prompt)
        self.assertIn('[en]',prompt)
        self.assertIn('くそ、',prompt)

    def test_local_speech_reanalysis_preserves_edits_and_uses_one_job(self):
        from server.pipeline import analyze, transcribe_existing
        from server.worker import Context, Worker
        from server.media import ffmpeg
        movie = self.media.temporary('.mp4')
        ffmpeg(['-f','lavfi','-i','color=black:s=32x32:r=5','-t','1','-c:v','libx264',movie])
        ref = self.media.save('owner',movie,'quiet.mp4','video/mp4')
        self.media.config.runtime.update(speechPython='fixture',speechModel='fixture')
        source = 'srv:' + ref['assetId']
        body = dict(kind='analyze',projectId=self.project['id'],source=source,split=False,describe=False,requestId=uid())
        self.submit(body)
        worker = Worker(self.store,self.media,None,self.app.state.vault)
        row = self.store.claim('test')
        result = analyze(row,Context(worker,row),self.media)
        self.assertEqual(result['scenes'][0]['dialogue']['status'],'no_audio')
        self.store.finish(row['id'],'test',result)
        def old_import(workspace):
            for i,s in enumerate(workspace['projects'][0]['scenes'][:2]):
                s['source'].update(url=source,start=i / 2,duration=.5)
                s['seconds']=.5
        self.modify(old_import)
        request = dict(kind='transcribe',projectId=self.project['id'],source=source,requestId=uid())
        receipt = self.submit(request)
        self.assertEqual(self.submit(request | dict(requestId=uid())),receipt)
        row = self.store.claim('test')
        def edit_line(workspace):
            s=workspace['projects'][0]['scenes'][0]
            s.update(script='My edit',dialogue=dict(status='ready',language='en',edited=True,cues=[
                dict(start=0,end=.5,text='Hello',kind='speech',speaker='on')]))
        self.modify(edit_line)
        result = transcribe_existing(row,Context(worker,row),self.media)
        self.store.finish(row['id'],'test',result)
        scenes=self.store.workspace('owner')['workspace']['projects'][0]['scenes']
        self.assertEqual(len(scenes),3)
        self.assertEqual(scenes[0]['dialogue']['cues'][0]['text'],'Hello')
        self.assertEqual(scenes[0]['script'],'My edit')
        self.assertEqual(scenes[1]['dialogue']['status'],'no_audio')
        self.assertEqual(self.store.job(receipt['ids'][0])['value']['analysis']['planCount'],2)

    def test_source_frames_have_real_count_and_exact_pixels(self):
        from io import BytesIO
        from PIL import Image
        from server.media import ffmpeg
        movie = self.media.temporary('.mp4')
        ffmpeg(['-f', 'lavfi', '-i', 'testsrc2=s=224x168:r=10', '-frames:v', 30,
                '-c:v', 'libx264', '-pix_fmt', 'yuv420p', movie])
        ref = self.media.save('owner', movie, 'source.mp4', 'video/mp4')
        root = '/api/media/' + ref['assetId'] + '/frames/'
        info = self.api.get(root + 'index').json()
        self.assertEqual(info['count'], 30)
        self.assertAlmostEqual(info['step'], .1)
        for index in (0, 12, 29):
            expected = self.media.temporary('.png')
            ffmpeg(['-i', self.media.path('owner', ref), '-vf', f'select=eq(n\\,{index})',
                    '-frames:v', 1, expected])
            response = self.api.get(root + str(index))
            self.assertEqual(response.status_code, 200)
            with Image.open(BytesIO(response.content)) as actual, Image.open(expected) as target:
                self.assertEqual(actual.convert('RGB').tobytes(), target.convert('RGB').tobytes())
        self.assertEqual(self.api.get(root + '30').status_code, 404)
        self.assertEqual(self.api.get(root + '29?thumb=true').headers['content-type'], 'image/jpeg')
        with TestClient(self.app) as outsider:
            self.assertEqual(outsider.get(root + '29').status_code, 401)

    def test_generation_uses_the_current_storyboard_selection(self):
        from server.routes import ready_frame
        from server.studio import plan_spec, signature
        shot = self.scenes[0]
        shot['frames'] = [
            {'at': 0, 'image': self.still}, {'at': 1, 'image': '/media/picked.webp', 'origin': 'video', 'sourceIndex': 10},
            {'at': 2, 'image': '/media/drawing.webp', 'origin': 'sketch'}, {'at': 2.9, 'image': self.still}]
        old = signature(self.project, shot, 'image', 'first')
        self.assertEqual(plan_spec(self.project, shot, 'image', 'fixture', 'first')['start'], self.still)
        shot['storyboard'] = True
        self.assertNotEqual(old, signature(self.project, shot, 'image', 'first'))
        self.assertEqual(plan_spec(self.project, shot, 'image', 'fixture', 'first')['start'], '/media/picked.webp')
        self.assertEqual(plan_spec(self.project, shot, 'image', 'fixture', 'last')['start'], '/media/drawing.webp')
        shot['keys']['first']['image'] = '/media/picked.webp'
        self.assertFalse(ready_frame(shot, 'first'))
        shot['keys']['first']['chosen'] = True
        self.assertTrue(ready_frame(shot, 'first'))

    def test_single_and_batch_video_respect_the_models_supported_keyframes(self):
        from server.providers import runware_video_payload
        from server.routes import plan
        from server.video_models import BY_ID
        p = self.project
        s = p['scenes'][0]
        body = dict(self.batch('video'), model='klingai:kling-video@4.0', sceneIds=[s['id']])
        for explicit in (False, True):
            if explicit:
                s['middleKeys'] = []
            for text, sides in [(' ', []), ('A door opens.', []), ('', ['first']), ('', ['last']), ('', ['first', 'last'])]:
                s['script'] = text
                for k in s['keys']:
                    s['keys'][k].update(image=self.still, chosen=k in sides)
                for op in ('single', 'batch'):
                    rows, jobs = plan({'jobs': []}, p, dict(body, operation=op), {'runwareKey': 'fixture'}, self.store.config)
                    if not (text.strip() or sides):
                        self.assertTrue(rows[0]['reason'])
                        self.assertFalse(jobs)
                        continue
                    if sides == ['last']:
                        self.assertIn('одного конечного кадра', rows[0]['reason'])
                        self.assertFalse(jobs)
                        continue
                    self.assertFalse(rows[0]['reason'])
                    req = jobs[0]['request']
                    self.assertEqual(req['mode'], 'frames-to-video' if sides else 'text-to-video')
                    wire = runware_video_payload(BY_ID[body['model']], req, ['asset'] * len(req['images']))
                    self.assertEqual([f['frame'] for f in wire.get('inputs', {}).get('frameImages', [])], sides)
                    if not sides:
                        self.assertEqual((wire['width'], wire['height']), (1280,720))

    def test_storyboard_drawings_at_endpoints_override_old_sketches_in_batch(self):
        from server.studio import plan_spec
        shot = self.scenes[0]
        shot['frames'] = [
            dict(at=0, image='sample'), dict(at=0, image='opening', origin='sketch'),
            dict(at=1, image='middle', origin='sketch'),
            dict(at=2, image='closing', origin='sketch'), dict(at=2, image='sample'),
        ]
        for slot, expected in [('first', 'opening'), ('last', 'closing')]:
            shot['keys'][slot]['sketch'] = 'old'
            self.assertEqual(plan_spec(self.project, shot, 'image', 'gpt-image-2', slot)['start'], expected)

    def test_still_requests_isolate_each_endpoint_of_a_timed_shot_report(self):
        from server.studio import native_request, plan_spec
        shot = self.scenes[0]
        shot['script'] = ('1. Overview: A single satellite fills the view. At 18.000s, the lens is dark. '
                          'By 20.000s, the lens glows.\n2. Composition: Frontal close-up.\n'
                          '7. Timeline: At 18.000s, the lens is dark. At 19.000s, a red line appears. '
                          'By 20.000s, the lens glows.')
        for slot, expected, other in [('first','the lens is dark','the lens glows'), ('last','the lens glows','the lens is dark')]:
            spec = plan_spec(self.project, shot, 'image', 'gpt-image-2', slot)
            prompt = native_request(self.project, shot, spec)['prompt']
            self.assertIn(expected, prompt)
            self.assertIn('Frontal close-up', prompt)
            self.assertNotIn(other, prompt)
            self.assertNotIn('18.000', prompt)
            self.assertNotIn('a red line appears', prompt)
        self.assertIn('19.000s', shot['script'])

    def test_handwritten_storyboard_prompts_keep_only_the_selected_composition(self):
        from server.studio import native_request, plan_spec, still_description
        shot = self.scenes[0]
        for cues in ('Начало — кораблик слева, середина — в центре, конец — кораблик справа.',
                     'Начальный кадр: кораблик слева.\nПромежуточный кадр: в центре.\nКонечный кадр: кораблик справа.'):
            shot['script'] = 'Вода бирюзовая. ' + cues + ' Камера неподвижна.'
            for slot, wanted, other in [('first', 'слева', 'справа'), ('last', 'справа', 'слева')]:
                spec = plan_spec(self.project, shot, 'image', 'gpt-image-2', slot)
                prompt = native_request(self.project, shot, spec)['prompt']
                self.assertIn(wanted, prompt)
                self.assertNotIn(other, prompt)
                self.assertNotIn('в центре', prompt)
                self.assertIn('Вода бирюзовая.', prompt)
                self.assertIn('Камера неподвижна.', prompt)
            video = plan_spec(self.project, shot, 'video', 'viduq3-turbo')
            self.assertIn(cues, native_request(self.project, shot, video)['prompt'])
        text = 'Середина озера спокойна. Конец — название фильма.'
        self.assertEqual(still_description(text, 'first'), text)

    def test_still_requests_use_the_selected_instant_from_prose(self):
        from server.studio import native_request, plan_spec

        shot = self.scenes[0]
        shot['keys']['first'].update(image=self.still, chosen=True)
        opening = 'крупный план лица ведущего хоббита'
        middle = 'над водой видны трое бегущих'
        closing = 'вся погоня видна сверху в широком плане'
        setting = 'Герои бегут с бургерами по мелководью.'
        for beats in (
            f'С первого же кадра {opening}. Камера отъезжает и поднимается. К пятой секунде {closing}.',
            f'В первом кадре {opening}, а в последнем кадре {closing}.',
            f'From the first frame, {opening}. By the fifth second, {closing}.',
            f'Opening frame: {opening}. Closing frame: {closing}.',
            f'Начальный кадр:\nКамера на уровне глаз. Очень {opening}.\nКонечный кадр: Камера высоко. Теперь {closing}.',
            f'00:00–00:01 — {opening}.\n00:03 — {middle}.\n00:05 — {closing}.',
            f'At 0 seconds, {opening}. At 3 seconds, {middle}. By 5 seconds, {closing}.',
        ):
            shot['script'] = setting + '\n' + beats
            for slot, expected, other in [('first', opening, closing), ('last', closing, opening)]:
                with self.subTest(beats=beats, slot=slot):
                    spec = plan_spec(self.project, shot, 'image', 'gpt-image-2', slot)
                    prompt = native_request(self.project, shot, spec)['prompt']
                    self.assertIn(expected, prompt)
                    self.assertNotIn(other, prompt)
                    self.assertNotIn(middle, prompt)
                    self.assertIn('Continuity context: ' + setting, prompt)
                    if beats.startswith('Начальный кадр:'):
                        self.assertIn('Камера на уровне глаз.' if slot == 'first' else 'Камера высоко.', prompt)
                        self.assertNotIn('Камера высоко.' if slot == 'first' else 'Камера на уровне глаз.', prompt)

            video = native_request(self.project, shot, plan_spec(self.project, shot, 'video', 'viduq3-turbo'))
            self.assertIn(shot['script'], video['prompt'])

        direction = 'Лицо заполняет кадр, камера на уровне глаз.'
        shot['keys']['first']['prompt'] = direction
        spec = plan_spec(self.project, shot, 'image', 'gpt-image-2', 'first')
        prompt = native_request(self.project, shot, spec)['prompt']
        self.assertLess(prompt.index(direction), prompt.index('Scene:'))
        self.assertIn('Use Image 1 to maintain visual continuity.', prompt)

    def test_geometry_frame_sends_preview_bytes_and_keeps_the_original_across_edits(self):
        import base64
        from server.providers import Providers
        from server.runpod_image import prepare
        from server.studio import key, ref
        from server.worker import Context, Worker

        original, color_style = self.image(), self.still
        def configure(w):
            p = w['projects'][0]
            p.update(style='custom-depth-test', customStyles=[dict(id='custom-depth-test', name='Clay',
                     subtitle='Clay surface', image=color_style)])
            frame = p['scenes'][0]['keys']['first']
            frame.update(image=key(original), chosen=True, geometryOnly=True)
        self.modify(configure)
        body = dict(self.batch('image'), operation='single', sceneIds=[self.scenes[0]['id']], slot='first')
        engine = Providers(self.store, self.media, self.app.state.vault)
        worker = Worker(self.store, self.media, engine, self.app.state.vault)
        def guide(path, *, details):
            return b'fixture depth and silhouettes' if details else b'fixture depth map'

        objects = (b'fixture cutouts', ((.25, .35, .06, .04),))
        with (patch.object(self.media.frame_depth, 'picture', side_effect=guide) as depth,
              patch.object(self.media.frame_depth, 'objects', return_value=objects) as cutouts):
            plain = self.api.get('/api/frame-depth', params={'source': key(original)})
            self.assertEqual(plain.content, b'fixture depth map')
            self.assertEqual(self.api.get('/api/frame-depth', params={'source': 'srv:' + uid()}).status_code, 404)
            for details in (True, False):
                if not details:
                    scene = self.api.get('/api/workspace').json()['workspace']['projects'][0]['scenes'][0]
                    edit = dict(projectId=self.project['id'], sceneId=scene['id'], revision=scene['revision'],
                                slot='first', preserveSmallObjects=False)
                    self.assertEqual(self.api.post('/api/v1/actions/set_keyframe', json=edit).status_code, 200)
                preview = self.api.get('/api/frame-depth', params={'source': key(original), 'details': details})
                self.assertEqual(preview.status_code, 200)
                self.assertEqual(preview.headers['content-type'], 'image/jpeg')
                job_id, = self.submit(dict(body, requestId=uid()))['ids']
                row = self.store.claim('depth-test', images=True)
                self.assertEqual(row['id'], job_id)
                ctx = Context(worker, row)
                request = row['value']['request']
                self.assertEqual(request['geometrySource'], original)
                self.assertIs(request['preserveSmallObjects'], details)
                self.assertIs(row['value']['spec']['preserveSmallObjects'], details)
                self.assertEqual('small scene subjects' in request['prompt'], details)
                self.assertIn('depth map', request['prompt'])
                self.assertNotIn('specified subjects only', request['prompt'])
                # Previously queued jobs, and studios without a vision profile, keep the original guide.
                ctx.patch(dict(inferenceProfiles={}))
                reply = dict(data=[dict(b64_json=base64.b64encode(self.media.picture('owner', original)).decode())])
                with patch.object(engine, 'paid', return_value=reply) as paid:
                    result = engine.generate(row, ctx)
                pictures = [file[1][1] for file in paid.call_args.kwargs['files']]
                expected = [preview.content, self.media.picture('owner', ref(color_style))]
                if details:
                    visible_objects = self.api.get('/api/frame-objects', params={'source': key(original)})
                    self.assertEqual(visible_objects.status_code, 200)
                    expected.append(visible_objects.content)
                    for phrase in ('Image 3 shows a flat-colour overview', 'partly occluded figures',
                                   'center (25.0%, 35.0%)', 'width 6.0%, height 4.0%'):
                        self.assertIn(phrase, paid.call_args.kwargs['data']['prompt'])
                    old_request = {k: v for k, v in request.items() if k != 'objectOverview'}
                    old_prompt = engine.image_request(row, ctx, old_request)['prompt']
                    self.assertIn('Image 3 contains enlarged cutouts', old_prompt)
                    cutouts.assert_called_with(self.media.path('owner', original), overview=False)
                    # A full set of author references keeps its numbering and all its slots.
                    limited = engine.image_request(row, ctx, request, max_images=2)
                    self.assertEqual(limited, request)
                self.assertEqual(pictures, expected)
                payload = prepare(engine, row, ctx, request)
                self.assertEqual([base64.b64decode(i['image']) for i in payload['input']['images']], pictures)
                depth.assert_called_with(self.media.path('owner', original), details=details)
                self.store.finish(job_id, 'depth-test', result)
                frame = self.api.get('/api/workspace').json()['workspace']['projects'][0]['scenes'][0]['keys']['first']
                self.assertEqual(frame['originalImage'], key(original))
                self.assertEqual(frame['image'], key(result['image']))
                self.assertTrue(frame['geometryOnly'])
            legacy = dict(request)
            del legacy['preserveSmallObjects']
            self.assertEqual(engine.frame_picture('owner', legacy, legacy['images'][0]), plain.content)
            cutouts.return_value = None
            self.assertEqual(self.api.get('/api/frame-objects', params={'source': key(original)}).status_code, 204)
            self.assertEqual(self.api.get('/api/frame-objects', params={'source': 'srv:' + uid()}).status_code, 404)

    def test_geometry_frame_reads_original_and_reuses_measured_subjects_for_both_providers(self):
        import base64
        from io import BytesIO
        from PIL import Image
        from server.assistant_files import image_input
        from server.providers import Providers
        from server.runpod_image import prepare
        from server.studio import key
        from server.worker import Context, Worker

        original = self.image()
        self.modify(lambda w: w['projects'][0]['scenes'][0]['keys']['first'].update(
            image=key(original), chosen=True, geometryOnly=True, prompt=''))
        engine = Providers(self.store, self.media, self.app.state.vault)
        worker = Worker(self.store, self.media, engine, self.app.state.vault)
        body = dict(self.batch('image'), operation='single', sceneIds=[self.scenes[0]['id']], slot='first')
        reading = dict(scene='Пустой проход позади фигуры.', viewport=[0, 0, 1000, 850], subjects=[
            dict(name='Фигура', kind='person', pose='Стоит спиной, ноги перекрыты.', box=[300, 680, 360, 850]),
            dict(name='Рука', kind='foreground', pose='Видна у края.', box=[500, 670, 550, 850])])
        photo = self.media.picture('owner', original)
        result_image = dict(data=[dict(b64_json=base64.b64encode(photo).decode())])
        director_reply = dict(status='completed', output=[dict(type='message', content=[
            dict(type='output_text', text=json.dumps(reading, ensure_ascii=False))])])
        for index in range(2):
            jid, = self.submit(dict(body, requestId=uid()))['ids']
            row = self.store.claim('frame-reading', images=True)
            ctx = Context(worker, row)
            available = [director_reply, result_image] if index == 0 else [result_image]
            with (patch.object(engine, 'paid', side_effect=available) as paid,
                  patch.object(self.media, 'depth_picture', return_value=photo)):
                result = engine.generate(row, ctx)
                if not index:
                    request = paid.call_args_list[0].kwargs['json']
                    inputs = request['input'][0]['content']
                    self.assertEqual(inputs[1]['image_url'], image_input(self.media.path('owner', original))['image_url'])
                    self.assertNotEqual(inputs[1]['image_url'], inputs[2]['image_url'])
                self.assertEqual(paid.call_count, len(available))
                kwargs = paid.call_args.kwargs
                self.assertIn('1 visible person', kwargs['data']['prompt'])
                self.assertIn('Стоит спиной', kwargs['data']['prompt'])
                self.assertEqual(Image.open(BytesIO(kwargs['files'][-1][1][1])).size, (1536, 1024))
                native = row['value']['request']
                limited = engine.image_request(row, ctx, native, max_images=1)
                self.assertEqual(limited['images'], native['images'])
                self.assertIn('Стоит спиной', limited['prompt'])
                flux = prepare(engine, row, ctx, native)['input']
                self.assertIn('1 visible person', flux['workflow']['4']['inputs']['text'])
                self.assertEqual(Image.open(BytesIO(base64.b64decode(flux['images'][-1]['image']))).size, (1536, 864))
            self.store.finish(jid, 'frame-reading', result)
            job = self.api.get('/api/v1/jobs/' + jid).json()
            self.assertEqual(job['frameComposition'], reading)
            self.assertTrue(job['frameCompositionModel'])
            preview = self.api.get('/api/frame-objects', params=dict(source=key(original), job=jid))
            self.assertEqual(Image.open(BytesIO(preview.content)).size, (1536, 864))
            self.assertEqual(self.api.get('/api/frame-objects', params=dict(source=key(self.image()), job=jid)).status_code, 404)
            frame = self.store.workspace('owner')['workspace']['projects'][0]['scenes'][0]['keys']['first']
            self.assertEqual((frame['prompt'], frame['originalImage']), ('', key(original)))

    def test_geometry_frame_resumes_saved_reading_without_resending_a_synchronous_request(self):
        from server.studio import key
        original = self.image()
        self.modify(lambda w: w['projects'][0]['scenes'][0]['keys']['first'].update(
            image=key(original), chosen=True, geometryOnly=True))
        jid, = self.submit(dict(self.batch('image'), operation='single', sceneIds=[self.scenes[0]['id']],
                                slot='first', requestId=uid()))['ids']
        self.store.patch_job(jid, dict(status='error', submissionState='uncertain', submissionAttempted=True))
        self.assertEqual(self.api.get('/api/v1/jobs/' + jid).json()['recovery'], 'review')
        attempt = self.api.post('/api/jobs/' + jid + '/resume', json={})
        self.assertEqual(attempt.status_code, 409)
        self.assertIn('автоописания', attempt.json()['detail'])
        self.store.patch_job(jid, dict(submissionState='completed', directorReply=dict(step='frame-composition', output='{}')))
        self.assertEqual(self.api.post('/api/jobs/' + jid + '/resume', json={}).status_code, 200)
        self.assertEqual(self.store.job(jid)['value']['status'], 'queued')

    def test_legacy_original_follows_the_matching_chain_of_image_outputs(self):
        from server.project_files import recover_frame_originals
        from server.studio import key
        original, first, second = [key(self.image()) for _ in range(3)]
        scene = self.scenes[0]
        scene['keys']['first'].update(image=second, chosen=True)
        with self.store.connect() as db:
            for i, (source, output) in enumerate(((original, first), (first, second))):
                doc = dict(projectId=self.project['id'], sceneId=scene['id'], kind='image', output=output,
                           spec=dict(slot='first', start=source))
                db.execute('INSERT INTO jobs(id,owner,state,document,created) VALUES(?,?,?,?,?)',
                           (uid(), 'owner', 'done', json.dumps(doc), i))
            self.assertTrue(recover_frame_originals(db, 'owner', [self.project]))
            self.assertEqual(scene['keys']['first']['originalImage'], original)
            self.assertFalse(recover_frame_originals(db, 'owner', [self.project]))

    def test_closing_frame_sends_scene_direction_and_opening_image_to_provider(self):
        import base64
        from server.providers import Providers
        from server.studio import key, ref
        from server.worker import Context, Worker

        opening = self.image()
        subjects = 'У кресла графа сидит бежевый мопс с тёмной мордой.'
        direction = 'Камера смотрит на него сверху вниз.'
        script = subjects + ' Начало — кубок на столе, конец — кубок у губ.'
        def prepare(w):
            ready, linked = w['projects'][0]['scenes']
            for shot in (ready, linked):
                shot['script'] = script
                shot['keys']['last']['prompt'] = direction
            ready['keys']['first'].update(image=key(opening), chosen=True)
            linked['frames'][-1]['image'] = key(opening)
        self.modify(prepare)

        engine = Providers(self.store, self.media, self.app.state.vault)
        worker = Worker(self.store, self.media, engine, self.app.state.vault)
        reply = dict(data=[dict(b64_json=base64.b64encode(self.media.path('owner', opening).read_bytes()).decode())])
        for shot, operation in zip(self.scenes, ('single', 'batch')):
            with self.subTest(operation=operation):
                body = dict(self.batch('image'), operation=operation, sceneIds=[shot['id']], slot='last',
                            linkFirstFrame=operation == 'batch', requestId=uid())
                if operation == 'batch':
                    body.pop('slot')  # The fixture generates both frames and waits for the new opening.
                ids = self.submit(body)['ids']
                if operation == 'batch':
                    first = self.store.claim('opening', images=True)
                    self.assertEqual(first['id'], ids[0])
                    self.store.finish(first['id'], 'opening', dict(image=opening))
                last = self.store.claim('closing', images=True)
                self.assertEqual(last['id'], ids[-1])
                ctx = Context(worker, last)
                with patch.object(engine, 'paid', return_value=reply) as paid:
                    result = engine.generate(last, ctx)
                self.assertTrue(paid.call_args.args[3].endswith('/images/edits'))
                sent = paid.call_args.kwargs
                prompt = sent['data']['prompt']
                for expected in (subjects, 'кубок у губ', direction):
                    self.assertIn(expected, prompt)
                self.assertNotIn('кубок на столе', prompt)
                images = [ref(self.still), opening] if operation == 'single' else [opening]
                self.assertIn(f'Image {len(images)} is the opening frame', prompt)
                self.assertEqual([part[1][1] for part in sent['files']],
                                 [self.media.picture('owner', image) for image in images])
                self.store.finish(last['id'], 'closing', result)

    def test_parallel_workers_generate_both_endpoints_of_one_scene_together(self):
        import threading
        from time import monotonic, sleep
        from types import SimpleNamespace
        from server.worker import Worker

        body = self.batch('image')
        preview = self.plan(body)
        self.assertFalse(any(row.get('waitingForFirst') for row in preview['rows']))
        linked = body | dict(linkFirstFrame=True)
        self.assertTrue(self.plan(linked)['rows'][1]['waitingForFirst'])
        self.assertEqual(self.api.post('/api/submit', json=linked | dict(planToken=preview['token'], requestId=uid())).status_code, 409)
        ids = self.submit(body | dict(requestId=uid(), planToken=preview['token']))['ids']
        self.assertEqual(len(ids), 4)
        release = threading.Event()
        started = threading.Event()
        together = threading.Barrier(len(ids), action=started.set)
        seen = []
        def generate(row, context):
            seen.append(row['id'])
            together.wait(timeout=8)
            release.wait(timeout=8)
            return dict(image=self.image())

        worker = Worker(self.store, self.media, SimpleNamespace(generate=generate), self.app.state.vault)
        worker.start()
        try:
            self.assertTrue(started.wait(timeout=10))
            self.assertCountEqual(seen, ids)
            self.assertEqual([self.store.job(i)['state'] for i in ids], ['running'] * 4)
            release.set()
            until = monotonic() + 10
            while monotonic() < until and any(self.store.job(i)['state'] != 'done' for i in ids):
                sleep(.05)
            self.assertEqual([self.store.job(i)['state'] for i in ids], ['done'] * 4)
            self.assertCountEqual(seen, ids)
        finally:
            release.set()
            worker.stop()

    def test_parallel_image_workers_wait_only_for_their_own_references(self):
        import threading
        import time
        from types import SimpleNamespace
        from server.worker import Worker

        third = dict(self.scenes[0], id=uid(), name='Third')
        fourth = dict(self.scenes[0], id=uid(), name='Fourth')
        self.modify(lambda w: w['projects'][0]['scenes'].extend([third, fourth]))
        selected = [shot['id'] for shot in self.scenes + [third]]
        jobs = self.submit(self.batch('image') | dict(sceneIds=selected, linkFirstFrame=True, requestId=uid()))['ids']
        independent, = self.submit(self.batch('image') | dict(operation='single', slot='first', sceneIds=[fourth['id']],
                                                              requestId=uid()))['ids']
        independent_started, release_first = threading.Event(), threading.Event()
        seen = []
        def generate(row, context):
            job = context.state()
            if job['id'] == independent:
                independent_started.set()
            elif job['spec']['slot'] == 'first':
                self.assertTrue(release_first.wait(timeout=8))
            else:
                reference = self.store.job(job['referenceJob'], row['owner'])['value']
                self.assertEqual((reference['sceneId'], reference['status']), (job['sceneId'], 'done'))
            seen.append(job['id'])
            return dict(image=self.image())

        worker = Worker(self.store, self.media, SimpleNamespace(generate=generate), self.app.state.vault)
        worker.start()
        try:
            self.assertTrue(independent_started.wait(timeout=8))
            self.assertEqual([self.store.job(job)['state'] for job in jobs], ['running', 'queued'] * 3)
            release_first.set()
            ids = jobs + [independent]
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                states = [self.store.job(job)['state'] for job in ids]
                if all(state not in ('queued','running') for state in states):
                    break
                time.sleep(.05)
            self.assertEqual(states, ['done'] * 7)
            self.assertCountEqual(seen, ids)
        finally:
            release_first.set()
            worker.stop()

    def test_both_sides_apply_and_all_videos_use_two_materials_once(self):
        batch=self.batch('image')
        self.assertEqual(self.plan(self.batch('video'))['count'],2)
        plan=self.plan(batch)
        self.assertEqual(plan['count'],4)
        request=batch|dict(requestId=uid(),planToken=plan['token'])
        first=self.submit(request)
        self.assertEqual(self.submit(request),first)
        self.assertEqual(self.plan(batch)['count'],0)
        self.assertEqual(self.api.post('/api/submit',json=request|{'model':'other'}).status_code,409)
        for _ in first['ids']:
            row=self.store.claim('test')
            self.store.finish(row['id'],'test',dict(image=self.image()))
        self.assertEqual(self.plan(batch)['count'],0)
        videos=self.batch('video')
        self.assertEqual(self.plan(videos)['count'],2)
        ids=self.submit(videos|dict(requestId=uid()))['ids']
        for identifier in ids:
            request=self.store.job(identifier)['value']['request']
            self.assertEqual(request['durationMs'],3000)
            self.assertEqual(request['resolution'],'540p')
            self.assertEqual(len(request['images']),2)
            self.assertNotEqual(request['images'][0],request['images'][1])
        self.assertEqual(self.plan(videos)['count'],0)

    def test_frame_batch_limits_plan_and_submission_to_selected_positions(self):
        first, second = [scene['id'] for scene in self.scenes]
        middle = dict(id='middle', at=1, image='', sketch='', prompt='Новый ракурс', chosen=False)
        self.modify(lambda w: w['projects'][0]['scenes'][0].update(middleKeys=[middle]))
        batch = self.batch('image')
        all_frames = self.plan(batch)
        self.assertEqual([(row['sceneId'], row['slot']) for row in all_frames['rows']],
                         [(first, 'first'), (first, 'middle:middle'), (first, 'last'), (second, 'first'), (second, 'last')])
        start_frames = self.plan(dict(batch, slot='first'))
        self.assertEqual([row['slot'] for row in start_frames['rows']], ['first', 'first'])
        endings = dict(batch, slot='last')
        end_frames = self.plan(endings)
        self.assertEqual([row['slot'] for row in end_frames['rows']], ['last', 'last'])
        self.assertEqual(self.api.post('/api/submit', json=dict(endings, requestId=uid(), planToken=start_frames['token'])).status_code, 409)
        receipt = self.submit(dict(endings, requestId=uid(), planToken=end_frames['token']))
        self.assertEqual([self.store.job(job_id)['value']['spec']['slot'] for job_id in receipt['ids']], ['last', 'last'])

    def test_batch_attaches_pending_first_reference_and_respects_later_edits(self):
        body = self.batch('image') | dict(sceneIds=[self.scenes[0]['id']], linkFirstFrame=True)
        self.modify(lambda w: w['projects'][0]['scenes'][0]['keys']['first'].update(image=self.still, chosen=True))
        start = self.submit(body | dict(operation='single', slot='first', requestId=uid()))['ids'][0]
        first = self.store.claim('first', images=True)
        parallel = self.plan(body | dict(linkFirstFrame=False))
        self.assertEqual(parallel['count'], 1)
        self.assertFalse(parallel['rows'][1].get('waitingForFirst'))
        self.assertTrue(self.plan(body)['rows'][1]['waitingForFirst'])
        end = self.submit(body | dict(slot='last', requestId=uid()))['ids'][0]
        closing = self.store.job(end)['value']
        self.assertEqual(closing['referenceJob'], start)
        self.assertNotIn('firstReference', closing)
        self.assertEqual(closing['phase'], 'waiting_first')
        self.assertIsNone(self.store.claim('another-image', images=True))
        self.store.finish(first['id'], 'first', dict(image=self.image()))
        self.assertEqual(self.store.claim('end', images=True)['id'], end)
        self.modify(lambda w: w['projects'][0]['scenes'][0]['keys']['first'].update(image=self.still, chosen=True))
        self.store.finish(end, 'end', dict(image=self.image()))
        self.assertEqual(self.store.job(end)['state'], 'stale')
        self.assertFalse(self.store.workspace('owner')['workspace']['projects'][0]['scenes'][0]['keys']['last']['image'])

    def test_concurrent_quick_regenerations_apply_in_either_order_and_keep_manual_edits(self):
        from server.studio import key
        body = self.batch('image') | dict(operation='single', sceneIds=[self.scenes[0]['id']])
        for first_sent in ('first', 'last'):
            for first_finished in ('first', 'last'):
                with self.subTest(first_sent=first_sent, first_finished=first_finished):
                    def choose_initial(w):
                        for slot in ('first', 'last'):
                            w['projects'][0]['scenes'][0]['keys'][slot].update(image=self.still, chosen=True)
                    self.modify(choose_initial)
                    ids = {}
                    for slot in (first_sent, 'last' if first_sent == 'first' else 'first'):
                        ids[slot] = self.submit(body | dict(slot=slot, requestId=uid()))['ids'][0]
                        self.assertEqual(self.store.claim(slot, images=True)['id'], ids[slot])
                    self.assertEqual(self.store.job(ids['last'])['value']['firstReference'], self.still)
                    for slot in (first_finished, 'last' if first_finished == 'first' else 'first'):
                        self.store.finish(ids[slot], slot, dict(image=self.image()))
                    scene = self.store.workspace('owner')['workspace']['projects'][0]['scenes'][0]
                    for slot in ids:
                        job = self.store.job(ids[slot])['value']
                        self.assertEqual(job['status'], 'done')
                        self.assertEqual(scene['keys'][slot]['image'], job['output'])
        last = self.submit(body | dict(slot='last', requestId=uid()))['ids'][0]
        self.store.claim('ending', images=True)
        manual = key(self.image())
        self.modify(lambda w: w['projects'][0]['scenes'][0]['keys']['first'].update(image=manual, chosen=True))
        self.store.finish(last, 'ending', dict(image=self.image()))
        self.assertEqual(self.store.job(last)['state'], 'stale')

    def test_videos_can_be_queued_immediately_after_images(self):
        from server.worker import Worker,Context
        images=self.submit(self.batch('image')|dict(requestId=uid()))
        videos=self.batch('video')
        plan=self.plan(videos)
        self.assertEqual(plan['count'],2)
        self.assertTrue(all(r.get('waitingForFrames') for r in plan['rows']))
        ids=self.submit(videos|dict(requestId=uid(),planToken=plan['token']))['ids']
        self.assertEqual(self.plan(videos)['count'],0)
        for i in images['ids']:
            row=self.store.claim('image-worker')
            self.assertEqual(row['id'],i)
            self.store.finish(i,'image-worker',dict(image=self.image()))
        worker=Worker(self.store,self.media,None,self.app.state.vault)
        row=self.store.claim('video-worker')
        self.assertEqual(row['id'],ids[0])
        ctx=Context(worker,row)
        worker.resolve_frames(row,ctx)
        resolved=ctx.state()
        self.assertTrue(resolved['inputsResolved'])
        self.assertEqual(len(resolved['request']['images']),2)
        self.assertTrue(all('assetId' in image['media'] for image in resolved['request']['images']))
        self.modify(lambda w:w['projects'][0]['scenes'][1].update(script='A changed script'))
        ctx.patch({'providerTaskId': 'first-video', 'submissionAttempted': True, 'submissionState': 'accepted'})
        row=self.store.claim('second-video-worker')
        self.assertEqual(row['id'],ids[1])
        with self.assertRaisesRegex(ValueError,'Сцена изменилась'):
            worker.resolve_frames(row,Context(worker,row))

    def test_concurrent_edit_keeps_detached_output(self):
        body=self.batch('image')|dict(sceneIds=[self.scenes[0]['id']],requestId=uid())
        self.submit(body)
        row=self.store.claim('test')
        self.modify(lambda w:w['projects'][0]['scenes'][0].update(script='Different shot'))
        self.store.finish(row['id'],'test',dict(image=self.image()))
        job=self.api.get('/api/jobs/'+row['id']).json()
        self.assertEqual(job['status'],'stale')
        self.assertTrue(job['output'].startswith('srv:'))
        self.assertFalse(self.api.get('/api/workspace').json()['workspace']['projects'][0]['scenes'][0]['keys']['first']['image'])

    def test_plan_conflict_cancel_uncertain_and_access(self):
        body=self.batch('image')
        plan=self.plan(body)
        self.modify(lambda w:w['projects'][0].update(style='noir'))
        self.assertEqual(self.api.post('/api/submit',json=body|dict(requestId=uid(),planToken=plan['token'])).status_code,409)
        job=self.submit(body|dict(requestId=uid()))['ids'][0]
        self.store.patch_job(job,dict(status='error',submissionAttempted=True,submissionState='uncertain'))
        self.assertEqual(self.api.post('/api/jobs/'+job+'/resume',json={}).status_code,409)
        self.assertEqual(self.plan(body)['count'],0)
        self.assertTrue(self.api.get('/api/jobs/'+job).json()['blocksGeneration'])
        self.store.patch_job(job,dict(providerTerminalError=True))
        public_jobs=self.api.get('/api/workspace').json()['workspace']['jobs']
        self.assertFalse(next(j for j in public_jobs if j['id']==job)['blocksGeneration'])
        self.assertEqual(self.plan(body)['count'],1)
        self.assertEqual(self.api.post('/api/submit',json=body,headers={'Origin':'https://outside.example'}).status_code,403)
        with TestClient(self.app) as outsider:
            self.assertEqual(outsider.get('/api/workspace').status_code,401)

    def test_retry_unconfirmed_frame_replaces_only_the_stopped_attempt(self):
        body = self.batch('image') | dict(operation='single', sceneIds=[self.scenes[0]['id']], slot='first')
        old = self.submit(body | dict(requestId=uid()))['ids'][0]
        retry = body | dict(retryJobId=old, requestId=uid())
        self.assertEqual(self.api.post('/api/submit', json=retry).status_code, 409)

        self.store.patch_job(old, dict(status='error', submissionAttempted=True, submissionState='uncertain'))
        self.assertEqual(self.api.post('/api/submit', json=body | dict(requestId=uid())).status_code, 409)
        self.assertEqual(self.api.post('/api/submit', json=retry | dict(slot='last')).status_code, 409)
        self.assertEqual(self.plan(retry)['count'], 1)
        missing = self.api.post('/api/submit', json=retry | dict(start='srv:' + uid()))
        self.assertEqual(missing.status_code, 404, missing.text)
        self.assertTrue(self.api.get('/api/jobs/' + old).json()['blocksGeneration'])

        receipt = self.submit(retry)
        self.assertEqual(self.submit(retry), receipt)
        self.assertEqual(receipt['count'], 1)
        replacement = self.api.get('/api/jobs/' + receipt['ids'][0]).json()
        self.assertEqual((replacement['status'], replacement['spec']['slot']), ('queued', 'first'))
        closed = self.api.get('/api/jobs/' + old).json()
        self.assertEqual(closed['submissionState'], 'abandoned')
        self.assertFalse(closed['blocksGeneration'])
        self.assertEqual(self.api.post('/api/submit', json=retry | dict(requestId=uid())).status_code, 409)
        self.assertEqual(self.api.post('/api/submit', json=body | dict(requestId=uid())).status_code, 409)

    def test_new_video_versions_mount_unless_the_author_changed_the_cut(self):
        shot = self.scenes[0]
        prior = dict(id='original', url='/media/s1-a.mp4', poster=self.still, start=0, duration=3, model='fixture')
        keys = {side: dict(image=self.still, chosen=True, sketch='') for side in ('first','last')}
        self.modify(lambda w: w['projects'][0]['scenes'][0].update(keys=keys,takes=[prior], takeId='original', lastTakeVersion=4))
        body = self.batch('video') | dict(operation='single', sceneIds=[shot['id']], seconds=4, resolution='720p')
        import shutil
        path = self.media.temporary('.mp4')
        shutil.copyfile(self.media.config.root / 'public/media/s1-a.mp4', path)
        result = dict(take=dict(video=self.media.save('owner', path, 'clip.mp4'), poster=self.image(), durationMs=4000))
        invalid = body | dict(requestId=uid(), seconds=33, saveProjectResolution=True)
        self.assertEqual(self.api.post('/api/submit', json=invalid).status_code, 409)
        self.assertEqual(self.api.get('/api/workspace').json()['workspace']['projects'][0]['resolution'], '540p')
        for version, save_default in [(5, False), (6, True), (7, True)]:
            identifier = self.submit(body | dict(requestId=uid(), saveProjectResolution=save_default))['ids'][0]
            job = self.store.claim('fixture')
            self.assertEqual(job['id'], identifier)
            self.assertEqual(job['value']['request']['resolution'], '720p')
            if version == 7:
                self.modify(lambda w: w['projects'][0]['scenes'][0].update(takeId='original'))
            self.store.finish(identifier, 'fixture', result)
            project = self.api.get('/api/workspace').json()['workspace']['projects'][0]
            updated = project['scenes'][0]
            self.assertEqual(updated['takes'][-1]['version'], version)
            self.assertEqual(updated['takeId'], prior['id'] if version == 7 else identifier)
            self.assertEqual(updated['takes'][0], prior)
            self.assertEqual(project['resolution'], '720p' if save_default else '540p')

    def test_video_for_previous_inputs_is_previewed_until_the_author_mounts_it(self):
        import shutil
        shot = self.scenes[0]
        original = dict(id='mounted', url='/media/s1-a.mp4', poster=self.still, start=0, duration=3, model='fixture')
        keys = {side: dict(image=self.still, chosen=True, sketch='') for side in ('first', 'last')}
        self.modify(lambda w: w['projects'][0]['scenes'][0].update(keys=keys, takes=[original], takeId='mounted'))
        body = self.batch('video') | dict(operation='single', sceneIds=[shot['id']], seconds=10)
        identifier = self.submit(body | dict(requestId=uid()))['ids'][0]
        job = self.store.claim('fixture')
        self.assertFalse(job['value']['request']['audio'])
        self.modify(lambda w: w['projects'][0]['scenes'][0].update(script='Новый сценарий'))
        path = self.media.temporary('.mp4')
        shutil.copyfile(self.media.config.root / 'public/media/s2-a.mp4', path)
        result = dict(take=dict(video=self.media.save('owner', path), poster=self.image(), durationMs=10000))
        self.store.finish(identifier, 'fixture', result)
        saved = self.store.workspace('owner')['workspace']['projects'][0]['scenes'][0]
        self.assertEqual(self.store.job(identifier)['state'], 'stale')
        self.assertEqual((saved['takeId'], saved['previewTakeId']), ('mounted', identifier))
        fresh = self.submit(body | dict(requestId=uid(), audio=True))['ids'][0]
        self.assertTrue(self.store.claim('fixture')['value']['request']['audio'])
        self.store.finish(fresh, 'fixture', result)
        saved = self.store.workspace('owner')['workspace']['projects'][0]['scenes'][0]
        self.assertEqual(saved['takeId'], fresh)
        self.assertNotIn('previewTakeId', saved)

    def test_worker_provider_payloads_and_idempotent_delivery(self):
        from io import BytesIO
        import base64
        import httpx
        from PIL import Image
        from server.providers import Providers
        from server.worker import Worker, Context
        from server.media import ffmpeg
        providers = Providers(self.store,self.media,self.app.state.vault)
        worker=Worker(self.store,self.media,providers,self.app.state.vault)
        shot=self.scenes[0]['id']
        payloads=[]
        def provider_call(method,url,**kwargs):
            payloads.append((method,url,kwargs))
            if url.endswith('/images/edits'):
                image=BytesIO()
                Image.new('RGB',(32,32),'#8899af').save(image,'PNG')
                return httpx.Response(200,json={'data':[{'b64_json':base64.b64encode(image.getvalue()).decode()}]})
            if url.endswith('/start-end2video'):
                return httpx.Response(200,json={'task_id':'known-remote'})
            if url.endswith('/known-remote/creations'):
                return httpx.Response(200,json={'id':'known-remote','state':'success','credits':3,'creations':[{'url':'https://fixture.invalid/video'}]})
            raise AssertionError(url)
        def deliver(owner,url,kind,check):
            self.assertEqual(url,'https://fixture.invalid/video')
            target=self.media.temporary('.mp4')
            ffmpeg(['-f','lavfi','-i','color=c=blue:s=320x180:r=24','-t','3','-c:v','libx264','-pix_fmt','yuv420p',target])
            return target
        with patch.object(providers,'request',side_effect=provider_call), patch.object(self.media,'download',side_effect=deliver):
            for kind in ('image','video'):
                request = self.batch(kind) | dict(sceneIds=[shot], requestId=uid())
                if kind == 'image':
                    request['linkFirstFrame'] = True
                ids=self.submit(request)['ids']
                for known in ids:
                    row=self.store.claim('stub-worker')
                    self.assertEqual(row['id'],known)
                    result=providers.generate(row,Context(worker,row))
                    self.store.finish(row['id'],'stub-worker',result)
            self.assertEqual([len(k['files']) for m,u,k in payloads if u.endswith('/images/edits')],[1,2])
            sent=[k['json'] for m,u,k in payloads if u.endswith('/start-end2video')]
            self.assertEqual(len(sent),1)
            self.assertEqual((sent[0]['duration'],len(sent[0]['images']),sent[0]['resolution']),(3,2,'540p'))
            ws=self.api.get('/api/workspace').json()['workspace']
            cut=ws['projects'][0]['scenes'][0]
            self.assertEqual(len(cut['takes']),1)
            self.assertEqual(cut['takes'][0]['duration'],3)
            self.assertEqual(cut['takeId'],ids[0])
            # Known remote IDs are polled on recovery without resending the create request.
            self.store.patch_job(ids[0],dict(status='queued',outputUrl=''))
            row=self.store.claim('recovered')
            self.store.finish(row['id'],'recovered',providers.generate(row,Context(worker,row)))
            self.assertEqual(sum(u.endswith('/start-end2video') for m,u,k in payloads),1)

    def test_model_specific_batch_dependencies_and_size(self):
        self.app.state.vault.save('owner', dict(runwareKey='fixture', openaiKey='fixture'))
        shot = self.scenes[0]['id']
        batch = dict(self.batch('video'), sceneIds=[shot], model='runway:1@2')
        self.assertEqual(self.plan(batch)['count'], 1)
        start = self.submit(dict(self.batch('image'), operation='single', slot='first',
                                 sceneIds=[shot], requestId=uid()))['ids'][0]
        self.assertTrue(self.plan(batch)['rows'][0]['waitingForFrames'])
        self.assertTrue(self.plan(dict(batch, model='bytedance:seedance@2.5'))['rows'][0]['waitingForFrames'])
        self.modify(lambda w: w['projects'][0]['scenes'][0]['keys']['last'].update(image=self.still, chosen=True))
        selection = self.plan(batch)
        self.assertEqual(selection['count'], 1)
        self.assertTrue(selection['rows'][0]['waitingForFrames'])
        self.assertEqual(self.plan(dict(batch, model='bytedance:seedance@2.5'))['count'], 1)
        job_id = self.submit(dict(batch, requestId=uid(), planToken=selection['token']))['ids'][0]
        job = self.store.job(job_id)['value']
        self.assertEqual((job['dependsOn'],job['frameSlots'],job['spec']['resolution']),([start],['first'],'720p'))
        self.assertEqual(job['request']['images'], [{'fromJob':start}])
        self.assertEqual(self.store.workspace('owner')['workspace']['projects'][0]['resolution'], '540p')
        source_plan = dict(batch, sceneIds=[self.scenes[1]['id']], model='bfl:flux@video-edit-fast', inputMode='video')
        self.assertEqual(self.plan(source_plan)['count'], 1)
        source_job = self.store.job(self.submit(dict(source_plan, requestId=uid()))['ids'][0])['value']['request']
        self.assertEqual((source_job['images'],source_job['source']['startMs'],source_job['durationMs']),([],3000,3000))
        # A one-frame model can start when its first frame is ready, even after authoring the other slot.
        from server.worker import Worker, Context
        def unrelated_change(w):
            w['projects'][0]['scenes'][0]['keys']['last'].update(image='/media/s1-b.webp', chosen=True)
            w['projects'][0]['resolution']='2160p'
        image_row=self.store.claim('image')
        self.assertEqual(image_row['id'], start)
        self.store.finish(start,'image',dict(image=self.image()))
        self.modify(unrelated_change)
        row=self.store.claim('video')
        self.assertEqual(row['id'], job_id)
        worker=Worker(self.store,self.media,None,self.app.state.vault)
        context=Context(worker,row)
        worker.resolve_frames(row,context)
        self.assertEqual(context.state()['request']['images'],[{'media':{'assetId':context.state()['spec']['start'][4:]}}])

    def test_runware_native_sound_sends_only_trimmed_audio_and_polls_same_uuid(self):
        import base64
        import io
        import uuid
        import wave
        import httpx
        from server.providers import Providers, RUNWARE
        from server.worker import Worker, Context
        from server.media import ffmpeg

        self.app.state.vault.save('owner', {'runwareKey':'fixture'})
        source = self.media.temporary('.mp4')
        ffmpeg(['-f','lavfi','-i','color=s=64x64:r=24','-f','lavfi','-i','sine=frequency=660',
                '-t',3,'-c:v','libx264','-c:a','aac',source])
        asset = self.media.save('owner',source,'source.mp4','video/mp4')['assetId']
        def set_cut(w):
            w['projects'][0]['scenes'][0].update(seconds=1.25,
                source=dict(url='srv:'+asset, poster=self.still, start=.75, duration=1.25),
                frames=[dict(at=0, image=self.still)])
        self.modify(set_cut)
        body = dict(self.batch('video'), model='prunaai:p-video@2-pro-avatar', operation='single',
                    sceneIds=[self.scenes[0]['id']], inputMode='audio', resolution='768p', requestId=uid())
        self.assertEqual(self.api.post('/api/submit',json=body).status_code, 409)
        self.modify(lambda w: w['projects'][0]['scenes'][0]['keys']['first'].update(image=self.still, chosen=True))
        job_id = self.submit(body)['ids'][0]
        provider = Providers(self.store,self.media,self.app.state.vault)
        worker = Worker(self.store,self.media,provider,self.app.state.vault)
        row = self.store.claim('audio-test')
        context = Context(worker,row)
        remote = []
        uploaded = uid()

        def call(method, url, *, json, **kwargs):
            self.assertEqual((method,url),('POST',RUNWARE))
            item, = json
            if item['taskType'] == 'mediaStorage':
                prefix,encoded = item['media'].split(',',1)
                self.assertEqual(prefix, 'data:audio/wav;base64')
                with wave.open(io.BytesIO(base64.b64decode(encoded))) as sound:
                    self.assertEqual((sound.getnframes(),sound.getframerate()),(60000,48000))
                return httpx.Response(200,json={'data':[dict(taskUUID=item['taskUUID'],mediaUUID=uploaded)]})
            if item['taskType'] == 'videoInference':
                self.assertEqual(set(item['inputs']), {'audio','image'})
                self.assertEqual(item['inputs']['audio'], uploaded)
                self.assertNotIn('duration', item)
                self.assertEqual(item['resolution'],'768p')
                self.assertTrue(item['inputs']['image'].startswith('data:image/jpeg;base64,'))
                self.assertEqual(uuid.UUID(item['taskUUID']).version,4)
                self.assertEqual(context.state()['runwareTaskUUID'], item['taskUUID'])
                remote.append(item['taskUUID'])
                raise httpx.ReadTimeout('lost confirmation')
            self.assertEqual(item, {'taskType':'getResponse','taskUUID':remote[0]})
            return httpx.Response(200,json={'data':[dict(taskUUID=remote[0],videoURL='https://example.org/clip.mp4')]})

        with patch.object(provider,'request',side_effect=call), patch.object(provider,'download_result',return_value={'ok':True}):
            with self.assertRaises(httpx.ReadTimeout):
                provider.generate(row,context)
            self.assertEqual(self.api.get('/api/jobs/'+job_id).json()['providerTaskId'], remote[0])
            self.assertEqual(provider.generate(row,context),{'ok':True})
            self.assertEqual(len(remote),1)
        self.assertFalse(list((self.store.config.data / 'tasks').glob('*.wav')))

    def test_model_prompt_limits_and_native_dimensions(self):
        from server.studio import prompt_text
        from server.video_models import BY_ID, FAL_EDIT_PREFIX, FAL_EDIT_REFERENCE
        from server.providers import runware_video_payload, quote
        shot = self.scenes[0] | {'script': '日本語の描写。' * 4500}
        prompt = prompt_text(self.project, shot, 'video', seconds=4, model='klingai:kling-video@4.0')
        ascii_count = sum(char.isascii() for char in prompt)
        self.assertLessEqual(ascii_count * 11000 + (len(prompt)-ascii_count) * 26000, 26000 * 11000)
        self.assertGreater(len(prompt),10000)
        edit = prompt_text(self.project,shot,'video',seconds=4,model='fal-ai/kling-video/o3/pro/video-to-video/edit')
        self.assertLessEqual(len(FAL_EDIT_PREFIX + edit + FAL_EDIT_REFERENCE),2500)
        request = dict(resolution='1080p', durationMs=3250, prompt='A square frame.')
        payload = runware_video_payload(BY_ID['lightricks:ltx@2.3'], request, ['image'], image_size=(900,900))
        self.assertEqual((payload['width'],payload['height'],payload['duration']), (1088,1088,3.25))
        grok = dict(request, model='xai:grok-imagine@video-1.5', mode='frames-to-video', durationMs=3000,
                    resolution='480p', images=[{'media':{'assetId':'test'}}])
        self.assertEqual(quote('video',grok,{'runwareKey':'fixture'})['amount'],.25)

    def test_fal_model_uses_its_image_fields_and_returned_queue_path(self):
        import base64
        from io import BytesIO
        import httpx
        from PIL import Image
        from server.media import ffmpeg
        from server.providers import Providers, FAL_QUEUE
        from server.worker import Worker, Context
        self.app.state.vault.save('owner', {'falKey':'fixture'})
        model = 'kling/v4/image-to-video'
        def prepare(workspace):
            project = workspace['projects'][0]
            project['aspectRatio'] = '9:16'
            project['scenes'][0]['keys'] = {side: dict(image=self.still, sketch='', chosen=True) for side in ('first', 'last')}
        self.modify(prepare)
        self.submit(dict(self.batch('video'),model=model,operation='single',sceneIds=[self.scenes[0]['id']],
                         resolution='1080p',seconds=4,requestId=uid()))
        prefs = self.api.get('/api/workspace').json()['workspace']['prefs']
        self.assertEqual((prefs['model'], prefs['videoInput']), (model, 'frames'))
        provider = Providers(self.store,self.media,self.app.state.vault)
        row = self.store.claim('fal-test')
        context = Context(Worker(self.store,self.media,provider,self.app.state.vault),row)
        base = FAL_QUEUE + 'kling/shared-queue/requests/known'
        horizontal = self.media.temporary('.mp4')
        ffmpeg(['-f', 'lavfi', '-i', 'color=s=320x180:d=0.2:r=24', '-c:v', 'libx264', horizontal])
        def call(method, url, **options):
            if method == 'POST':
                self.assertEqual(url,FAL_QUEUE+model)
                body = options['json']
                self.assertEqual((body['duration'],body['resolution']),(4,'1080p'))
                self.assertNotIn('aspect_ratio', body)
                for field in ('start_image_url', 'end_image_url'):
                    prefix, _, data = body[field].partition(',')
                    self.assertEqual(prefix, 'data:image/jpeg;base64')
                    with Image.open(BytesIO(base64.b64decode(data))) as photo:
                        self.assertEqual(photo.width * 16, photo.height * 9)
                return httpx.Response(200,json=dict(request_id='known',response_url=base))
            if url == base+'/status':
                return httpx.Response(200,json={'status':'COMPLETED'})
            self.assertEqual(url,base)
            return httpx.Response(200,json={'video':{'url':'https://example.org/take.mp4'}})
        with patch.object(provider, 'request', side_effect=call), patch.object(self.media, 'download', return_value=horizontal):
            with self.assertRaisesRegex(ValueError, '320×180.*1080×1920'):
                provider.generate(row, context)
        self.assertEqual(context.state()['expectedVideoSize'], [1080, 1920])
        self.assertTrue(context.state()['resultRejected'])

    def test_voiceover_project_dubbing_cast_and_retake(self):
        from server.voiceover import generate_voice
        from server.worker import Worker, Context
        from server.providers import Providers
        from server.media import ffmpeg
        from server.voice_catalog import SPEECH_MODEL
        self.app.state.vault.save('owner', {'falKey': 'fixture'})
        def dialogue(w):
            for s in w['projects'][0]['scenes']:
                s['dialogue'] = dict(status='ready', language='mul', cues=[
                    dict(kind='speech', text='Bonjour !', language='fr', character='Alice', speaker='on', start=.25, end=1.5),
                    dict(kind='speech', text='Hello!', language='en', character='Tom', speaker='on', start=1.6, end=2.9)])
        self.modify(dialogue)
        engine = Providers(self.store, self.media, self.app.state.vault)
        worker = Worker(self.store, self.media, engine, self.app.state.vault)
        calls = []
        def provider(engine, row, ctx, step, endpoint, body):
            calls.append((step, endpoint, body))
            if endpoint == SPEECH_MODEL:
                return {'audio': {'url': 'https://fixture.invalid/speech.mp3'}}
            data = json.loads(body['prompt'])
            self.assertEqual(data['target'], 'ja')
            return {'output': json.dumps({'lines': [
                dict(index=i, text='こんにちは', language=c['language'], character=c['character'], voice='Japanese_KindLady')
                for i, c in enumerate(data['cues'])]})}
        def recording(*args):
            path = self.media.temporary('.mp3')
            ffmpeg(['-f','lavfi','-i','sine=frequency=440:duration=0.5','-c:a','libmp3lame',path])
            return path
        def work():
            row = self.store.claim('speech', images=False)
            result = generate_voice(row, Context(worker, row), engine)
            self.store.finish(row['id'], 'speech', result)
            return row
        body = dict(kind='voiceover', projectId=self.project['id'], targetLanguage='ja', requestId=uid())
        receipt = self.submit(body)
        self.assertEqual(self.submit(body), receipt)
        self.assertEqual(receipt['count'], 2)
        self.assertEqual(self.api.post('/api/submit',json=dict(body,requestId=uid())).status_code,409)
        with patch('server.voiceover.fal_step', side_effect=provider), patch.object(self.media,'download',side_effect=recording):
            work()
            work()
            p = self.store.workspace('owner')['workspace']['projects'][0]
            a,b = [s['voiceover']['lines'] for s in p['scenes']]
            self.assertEqual([v['voice'] for v in a], [v['voice'] for v in b])
            self.assertNotEqual(a[0]['voice'], a[1]['voice'])
            self.assertTrue(all(v['language'] == 'ja' for v in a))
            self.assertTrue(all(s['mix']['voice']['url'] and s['muteTake'] and s['mix']['origin']['muted'] for s in p['scenes']))
            self.assertTrue(all(payload['language_boost'] == 'Japanese' for _,ep,payload in calls if ep == SPEECH_MODEL))
            mix = self.api.get(f"/api/projects/{p['id']}/scenes/{p['scenes'][0]['id']}/audio?basis=result")
            self.assertEqual(mix.status_code,200)
            self.assertGreater(len(mix.content),1000)
            preview = self.api.get(f"/api/projects/{p['id']}/scenes/{p['scenes'][0]['id']}/preview-film")
            self.assertEqual(preview.status_code,200)
            self.assertEqual(preview.headers['content-type'],'video/mp4')
            self.assertIn(b'ftyp',preview.content[:32])
            retake = self.submit(dict(body,requestId=uid(),line=0,sceneId=p['scenes'][0]['id'],text='おはよう'))
            job_path = '/api/v1/jobs/' + retake['ids'][0]
            self.assertEqual(self.api.get(job_path).json()['speechText'], 'おはよう')
            calls.clear()
            work()
            new = self.store.workspace('owner')['workspace']['projects'][0]['scenes'][0]['voiceover']['lines']
            self.assertEqual(new[1], a[1])
            self.assertNotEqual(new[0]['url'], a[0]['url'])
            self.assertEqual(len(calls), 1)
            self.assertEqual(self.api.get(job_path).json()['speechText'], calls[0][2]['prompt'])

    def test_voice_cast_keeps_the_voice_type_when_presets_repeat(self):
        from server.soundtrack import plan_audio_first
        from server.voice_catalog import VOICE_GENDERS
        from server.voiceover import casting_hints, eleven_voice, parse_plan, saved_cast, voice_inputs

        project = self.project
        project['visuals'] = [
            dict(id='lead', kind='Персонаж', name='Лида', looks=[{'description': 'An adult woman, not the man at the door.'}]),
            dict(id='guest', kind='Персонаж', name='Антон', looks=[{'description': 'An adult man by the window.'}]),
        ]
        names = ['Лида', 'Антон', 'Вера', 'Ирина', 'Маша', 'Роза', 'Света', 'Лида']
        data = voice_inputs(project, self.scenes[0])
        hints = casting_hints(project)
        self.assertEqual(hints, {'lead': 'female', 'guest': 'male'})
        for actor in data['actors']:
            actor['voiceGender'] = hints[actor['id']]
        cast = {'lead/ru': 'Russian_HandsomeChildhoodFriend', 'guest/ru': 'Russian_AmbitiousWoman'}
        cues = [dict(character=name, text=f'Реплика {i}', start=i * .1, end=(i+1) * .1) for i, name in enumerate(names)]
        cues[2]['voiceGender'] = 'female'
        raw = json.dumps({'lines': [dict(index=i, language='ru', voice='Russian_ReliableMan' if i in (0, 2) else 'Russian_BrightHeroine',
                                         voiceGender='male' if i in (0, 2) else 'female') for i in range(len(cues))]})
        lines = parse_plan(raw, cues, data, 'original', cast, 3)
        self.assertEqual([VOICE_GENDERS[line['voice']] for line in lines], ['female', 'male'] + ['female'] * 6)
        self.assertEqual(lines[0]['voice'], lines[-1]['voice'])
        self.assertEqual(len({line['voice'] for line in lines if VOICE_GENDERS[line['voice']] == 'female'}), 4)
        self.assertIn(eleven_voice(dict(language='de', voice='German_FriendlyMan')), ('Roger', 'Liam', 'George', 'Will'))
        self.assertIn(eleven_voice(dict(language='de', voice='German_SweetLady')), ('Aria', 'Sarah', 'Jessica', 'Laura'))

        selected, other = self.scenes
        for shot, role, line in zip((selected, other), ('Лида', 'Антон'), lines[:2], strict=True):
            cue = dict(start=.1, end=1.1, kind='speech', speaker='on', text='Привет', character=role)
            shot['dialogue'] = dict(status='ready', edited=True, language='ru', cues=[cue])
            track = 'srv:' + uid()
            shot['mix']['voice']['url'] = track
            shot['voiceover'] = dict(target='original', seconds=3, track=track,
                                    lines=[dict(line, original=cue['text'], character=role, voice='Russian_ReliableMan')])
        self.assertEqual(saved_cast(project, data['actors'], hints), {'guest/ru': 'Russian_ReliableMan'})
        _, jobs = plan_audio_first({'jobs': []}, project, {'ambience': False}, {'falKey': 'fixture'}, self.store.config,
                                   (selected, other), 'original')
        self.assertEqual([job['sceneId'] for job in jobs], [selected['id']])

    def test_voice_cast_matches_visible_age_and_keeps_a_chosen_voice(self):
        from server.voiceover import casting_ages, parse_plan

        visuals = [dict(id='anna', kind='Персонаж', looks=[dict(description='Молодая женщина 23 лет с короткими волосами.')]),
                   dict(id='sergey', kind='Персонаж', looks=[dict(description='A 44-year-old man, not a teenage boy.')])]
        ages = casting_ages({'visuals': visuals})
        self.assertEqual(ages, {'anna': 'young', 'sergey': 'adult'})
        actors = [dict(id='anna', name='Анна', inScene=True, voiceAge=ages['anna'], voiceGender='female'),
                  dict(id='sergey', name='Сергей', inScene=True, voiceAge=ages['sergey'], voiceGender='male')]
        cues = [dict(character=actor['id'], text='Проба', start=0, end=1) for actor in actors]
        raw = json.dumps({'lines': [dict(index=0, language='ru', voice='Russian_AmbitiousWoman'),
                                    dict(index=1, language='ru', voice='Russian_Bad-temperedBoy')]})
        data = dict(actors=actors)
        lines = parse_plan(raw, cues, data, 'original', {}, 2)
        self.assertEqual([line['voice'] for line in lines], ['Russian_BrightHeroine', 'Russian_ReliableMan'])
        actors[1]['voice'] = {'language': 'ru', 'preset': 'Russian_AttractiveGuy'}
        self.assertEqual(parse_plan(raw, cues, data, 'original', {}, 2)[1]['voice'], 'Russian_AttractiveGuy')

    def test_voiceover_original_timing_and_stale_inputs(self):
        from server.voiceover import parse_plan, voice_inputs, voice_jobs, apply_voice
        from server.studio import fingerprint
        p, s = self.project, self.scenes[0]
        data = voice_inputs(p,s)
        cues = [dict(start=0,end=1,text='Hola',language=None),dict(start=1,end=2,text='Bonjour',language='fr')]
        records = [dict(index=0,language='es',character='Rosa',text='wrong'), dict(index=1,language='en',character='Guy',text='wrong')]
        lines = parse_plan(json.dumps(dict(lines=records)),cues,data,'original',{},3)
        self.assertEqual([(v['text'],v['language']) for v in lines], [('Hola','es'),('Bonjour','fr')])
        with self.assertRaises(ValueError):
            parse_plan('{"lines":[{"original":"made up words"}]}',[],data,'original',{},3)
        job = voice_jobs({'jobs':[]},p,{}, {'falKey':'fixture'})[0]
        s['script'] += ' new'
        apply_voice(p,s,job,dict(track='srv:'+uid(), voiceover={}))
        self.assertEqual(job['status'],'stale')
        self.assertFalse(s['mix']['voice']['url'])
        self.assertNotEqual(job['inputSignature'],fingerprint(voice_inputs(p,s)))
        queued_before_reset = voice_jobs({'jobs': []}, p, {}, {'falKey': 'fixture'})[0]
        s.update(audioReset=1, muteTake=False)
        apply_voice(p, s, queued_before_reset, dict(track='srv:' + uid(), voiceover={}))
        self.assertEqual(queued_before_reset['status'], 'stale')
        self.assertFalse(s['mix']['voice']['url'])
        self.assertFalse(s['muteTake'])

    def test_scene_description_is_visible_action_and_only_dialogue_goes_to_speech(self):
        from server.studio import native_request, plan_spec
        from server.video_models import RUNPOD_H3
        from server.voiceover import has_voice_inputs, local_speech_cues, scene_has_dialogue, speech_inputs

        project = dict(self.project, workMode='photo-audio-prompt', resolution='768p')
        scene = project['scenes'][0]
        action = 'Ужин сбегает ножками с тарелки и бегает по столу.'
        scene.update(script=action, source=None)
        scene['keys']['first'].update(image=self.still, chosen=True)
        for references in (False, True):
            mode = 'reference' if references else 'frames'
            spec = plan_spec(project, scene, 'video', RUNPOD_H3, mode=mode)
            request = native_request(project, scene, dict(spec, audio=True))
            field = 'detailed_description' if references else 'integrated_multimodal_description'
            self.assertIn(f'{field}: [Shot 1] On-screen action: ' + action, request['prompt'].splitlines())
            self.assertEqual(request['prompt'].count(action), 1)
            self.assertIn('without spoken words', request['prompt'])
            self.assertNotIn('<d>', request['prompt'])
            self.assertNotIn('referenceAudio', request)
            self.assertTrue(request['audio'])
        self.assertFalse(has_voice_inputs(speech_inputs(project, scene)))
        scene.update(scriptFormat='action', script=action + ' На табличке написано «Стоп».')
        self.assertFalse(scene_has_dialogue(scene))
        self.assertEqual(speech_inputs(project, scene)['script'], '')
        scene['dialogue'] = dict(edited=True, language='ru', cues=[
            dict(kind='speech', speaker='off', character='Маша', text='Лови его!', start=.5, end=1.5)])
        words, = local_speech_cues(speech_inputs(project, scene), 'original', scene['seconds'])
        self.assertEqual((words['text'], words['start'], words['end']), ('Лови его!', .5, 1.5))
        prompt = native_request(project, scene, spec)['prompt']
        self.assertIn('На табличке написано «Стоп»', prompt)
        self.assertIn('0.500–1.500s, off-screen voice; no lip movement Маша (S1): says in an off-screen voiceover <d>[Russian] Лови его!</d>', prompt)
        self.assertIn('listeners keep their lips closed', prompt)
        self.assertEqual(prompt.count('Лови его!'), 1)
        prompt = native_request(project, scene, plan_spec(project, scene, 'video', 'viduq3-turbo'))['prompt']
        self.assertIn('On-screen action: ' + scene['script'], prompt)
        self.assertLess(prompt.index(scene['script']), prompt.index('Original dialogue'))
        scene['dialogue']['cues'].clear()
        self.assertFalse(has_voice_inputs(speech_inputs(project, scene)))

    def test_voiceover_ignores_generated_speech_and_previous_episode_quotes(self):
        from server.voiceover import has_voice_inputs, parse_plan, spoken_cues, voice_inputs

        script = ('Продолжение третьей серии. Последние слова Алёны — «Сейчас начнётся шоу».\n\n'
                  'Алёна смотрит на танцпол. София говорит: «Смотри туда».')
        shot = dict(self.scenes[0], source=None, script=script)
        take = dict(id=uid(), url='/media/s1-a.mp4', poster=self.still, model='viduq3-turbo', start=0, duration=3)
        shot.update(takes=[take], takeId=take['id'])
        data = voice_inputs(self.project, shot, soundtrack=True)
        self.assertIn('Смотри туда', data['script'])
        self.assertNotIn('Сейчас начнётся шоу', data['script'])
        with patch('server.voiceover.transcript') as transcript:
            self.assertEqual(spoken_cues(self.media, 'owner', dict(data, take=take), None, soundtrack=True), ([], False))
        transcript.assert_not_called()
        old = json.dumps({'lines': [dict(original='Сейчас начнётся шоу')]})
        with self.assertRaisesRegex(ValueError, 'отсутствует в сценарии'):
            parse_plan(old, [], data, 'ru', {}, 3)
        self.assertFalse(has_voice_inputs(dict(data, script='', source=None, take=dict(take, hasAudio=False))))
        self.assertFalse(has_voice_inputs(dict(data, script='', source=take, dialogue={'status': 'no_audio'})))
        self.assertTrue(has_voice_inputs(dict(data, source=None, take=dict(take, hasAudio=False))))

    def test_character_voice_samples_are_reviewable_and_reuse_provider_result(self):
        from shutil import copyfile
        import httpx
        from server.media import ffmpeg
        from server.providers import Providers
        from server.timeline_audio import speech_groups
        from server.voice_catalog import ELEVEN_SPEECH_MODEL, REFERENCE_SPEECH_MODEL, VOICE_DESIGN_MODELS
        from server.voice_samples import generate_voice_sample
        from server.voiceover import speech_inputs
        from server.worker import Context, Worker

        actor_id = uid()
        sample_text = 'Я тебя внимательно слушаю.'
        description = 'A calm adult male voice with a low register.'

        def prepare(workspace):
            project = workspace['projects'][0]
            project['visuals'] = [dict(id=actor_id, name='Сергей', kind='Персонаж',
                                       looks=[dict(id=uid(), name='Образ', image=self.still)])]
            shot = project['scenes'][0]
            shot.pop('source')
            shot['script'] = 'Сергей: «' + sample_text + '»'

        self.modify(prepare)
        vault = self.app.state.vault
        vault.save('owner', {'runwareKey': 'fixture'})
        body = dict(kind='voice-sample', projectId=self.project['id'], visualId=actor_id,
                    targetLanguage='ru', description=description, text=sample_text)
        plan = self.plan(body)
        request = dict(body, requestId=uid(), planToken=plan['token'])
        receipt = self.submit(request)
        self.assertEqual(self.submit(request), receipt)
        self.assertEqual(self.api.post('/api/submit', json=dict(body, requestId=uid())).status_code, 409)
        self.assertIsNone(self.store.claim('other', lane='general'))
        row = self.store.claim('voice', lane='voice')
        self.assertEqual(row['id'], receipt['ids'][0])
        engine = Providers(self.store, self.media, vault)
        context = Context(Worker(self.store, self.media, engine, vault), row)

        original = self.media.temporary('.wav')
        ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=140:duration=3', original])
        recording = self.media.temporary('.wav')
        copyfile(original, recording)
        url = 'https://example.test/sample.wav'

        def submit_native(_method, _url, **kwargs):
            payload = kwargs['json'][0]
            self.assertEqual(payload['model'], VOICE_DESIGN_MODELS['runware'][0])
            self.assertEqual(payload['positivePrompt'], description)
            self.assertEqual(payload['speech'], dict(text=sample_text, voice='design', language='Russian'))
            return httpx.Response(200, json={'data': [{'taskUUID': payload['taskUUID'], 'audioURL': url, 'cost': .001}]})

        with patch.object(engine, 'request', side_effect=submit_native) as native, \
             patch.object(self.media, 'download', side_effect=[httpx.ReadTimeout('Fixture timeout'), recording]) as download:
            with self.assertRaises(httpx.ReadTimeout):
                generate_voice_sample(row, context, engine)
            self.assertEqual(context.state()['voiceSampleResultUrl'], url)
            result = generate_voice_sample(row, context, engine)
        native.assert_called_once()
        self.assertEqual([call.args[1] for call in download.call_args_list], [url, url])
        self.store.finish(row['id'], row['lease'], result)
        workspace = self.api.get('/api/workspace').json()['workspace']
        sample_job = workspace['jobs'][0]
        self.assertEqual(sample_job['status'], 'done')
        self.assertEqual(sample_job['voiceSampleTarget'], dict(visualId=actor_id, language='ru'))
        self.assertEqual(sample_job['actualCost'], .001)
        self.assertEqual(self.api.get('/api/media/' + sample_job['output'][4:]).headers['content-type'], 'audio/wav')
        self.assertNotIn('voice', workspace['projects'][0]['visuals'][0])

        profile = dict(language='ru', sample=dict(url=sample_job['output'], name='Образец', description=description, text=sample_text))
        self.modify(lambda w: w['projects'][0]['visuals'][0].update(voice=profile))
        project = self.store.workspace('owner')['workspace']['projects'][0]
        speaker = speech_inputs(project, project['scenes'][0])['actors'][0]
        self.assertEqual(speaker['voice'], profile)
        line = dict(text=sample_text, language='ru', voice='Russian_Bad-temperedBoy')
        groups = speech_groups([(self.scenes[0]['id'], line, speaker['voice'])], dict(model=ELEVEN_SPEECH_MODEL, emotion=''))
        self.assertEqual(groups[0][0][0], REFERENCE_SPEECH_MODEL)

        vault.save('owner', {'falKey': 'fixture'})
        preset = self.submit(dict(kind='voice-sample', projectId=project['id'], visualId=actor_id,
                                  targetLanguage='ru', text=sample_text, voicePreset='Russian_ReliableMan', requestId=uid()))['ids'][0]
        planned = self.store.job(preset)['value']
        self.assertEqual((planned['provider'], planned['request']['preset']), ('fal', 'Russian_ReliableMan'))

    def test_runware_voice_description_limit_and_confirmed_rejection(self):
        import httpx
        from server.providers import Providers
        from server.voice_catalog import (RUNWARE_VOICE_DESCRIPTION_ERROR, RUNWARE_VOICE_DESCRIPTION_LIMIT,
                                          RUNWARE_VOICE_DESCRIPTION_REJECTION, VOICE_SAMPLE_DESCRIPTION_LIMIT)
        from server.voice_samples import generate_voice_sample
        from server.worker import Context, Worker

        actor = dict(id=uid(), name='София', kind='Персонаж',
                     looks=[dict(id=uid(), name='Образ', image=self.still)])
        self.modify(lambda workspace: workspace['projects'][0]['visuals'].append(actor))
        vault = self.app.state.vault
        vault.save('owner', {'runwareKey': 'fixture'})
        limit = RUNWARE_VOICE_DESCRIPTION_LIMIT
        description = 'а' * limit
        long_description = description + 'б' * 11
        body = dict(kind='voice-sample', projectId=self.project['id'], visualId=actor['id'],
                    targetLanguage='ru', description=description, text='Я тебя слушаю.')
        for path in ('/api/providers', '/api/v1/models'):
            self.assertEqual(self.api.get(path).json()['voiceDesignDescriptionLimit'], limit)
        for path in ('/api/plan', '/api/v1/jobs/plan', '/api/submit', '/api/v1/jobs'):
            invalid = dict(body, description=long_description)
            if not path.endswith('/plan'):
                invalid['requestId'] = uid()
            result = self.api.post(path, json=invalid)
            self.assertEqual(result.status_code, 400, result.text)
            self.assertEqual(result.json()['detail'], RUNWARE_VOICE_DESCRIPTION_ERROR)
        self.assertIsNone(self.store.claim('voice', lane='voice'))

        plan = self.plan(dict(body, description=' ' + description + ' '))
        old = self.submit(dict(body, requestId=uid(), planToken=plan['token']))['ids'][0]
        saved = self.store.job(old)['value']
        # A job saved before the provider limit was enforced must be checked before sending.
        self.store.patch_job(old, dict(request=dict(saved['request'], description=long_description),
                                      spec=dict(saved['spec'], style=long_description)))
        row = self.store.claim('voice', lane='voice')
        engine = Providers(self.store, self.media, vault)
        context = Context(Worker(self.store, self.media, engine, vault), row)
        with patch.object(engine, 'request') as provider:
            with self.assertRaisesRegex(ValueError, RUNWARE_VOICE_DESCRIPTION_ERROR):
                generate_voice_sample(row, context, engine)
            provider.assert_not_called()

        # Older workers stored the length rejection after acknowledgement without marking it terminal.
        rejection = 'Провайдер ответил HTTP 400. ' + RUNWARE_VOICE_DESCRIPTION_REJECTION
        self.store.patch_job(old, dict(status='error', submissionAttempted=True, submissionState='accepted',
                                      providerTaskId=uid(), error=rejection), row['lease'])
        failed, = self.api.get('/api/workspace').json()['workspace']['jobs']
        self.assertEqual(failed['error'], f'Runware отклонил пробу с описанием длиннее {limit} символов.')
        self.assertFalse(failed['blocksGeneration'])
        self.assertTrue(failed['providerTerminalError'])
        self.assertNotIn('recovery', failed)
        resumed = self.api.post(f'/api/jobs/{old}/resume', json={})
        self.assertEqual(resumed.status_code, 409, resumed.text)

        vault.save('owner', {'falKey': 'fixture'})
        self.assertEqual(self.api.get('/api/providers').json()['voiceDesignDescriptionLimit'], VOICE_SAMPLE_DESCRIPTION_LIMIT)
        self.assertEqual(self.plan(dict(body, description=long_description))['count'], 1)

        vault.save('owner', {'runwareKey': 'fixture'})
        fresh = self.submit(dict(body, requestId=uid(), planToken=self.plan(body)['token']))['ids'][0]
        row = self.store.claim('retry', lane='voice')
        self.assertEqual(row['id'], fresh)
        context = Context(Worker(self.store, self.media, engine, vault), row)

        def reject_after_acknowledgement(_method, _url, **kwargs):
            item, = kwargs['json']
            if item['taskType'] == 'audioInference':
                self.assertEqual(item['positivePrompt'], description)
                return httpx.Response(200, json={'data': [{'taskUUID': item['taskUUID']}]})
            self.assertEqual(item['taskType'], 'getResponse')
            error = RuntimeError(rejection)
            error.provider_status = 400
            raise error

        with patch.object(engine, 'request', side_effect=reject_after_acknowledgement), patch.object(context, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, 'Instructions too long'):
                generate_voice_sample(row, context, engine)
        self.assertTrue(context.state()['providerTerminalError'])

    def test_voiceover_uses_stored_character_sample_for_a_named_silent_shot(self):
        from shutil import copyfile
        from server.media import ffmpeg, inspect
        from server.providers import Providers
        from server.studio import key, ref
        from server.voice_catalog import REFERENCE_SPEECH_MODEL
        from server.voiceover import generate_voice, parse_plan
        from server.worker import Context, Worker

        wave = self.media.temporary('.wav')
        ffmpeg(['-f', 'lavfi', '-i', 'sine=duration=0.8', wave])
        sample = key(self.media.save('owner', wave, metadata=inspect(wave)))
        actor_id = uid()
        cue = dict(kind='speech', character='Алена', speaker='off', text='Смотри туда', language='ru', start=.1, end=2.5)
        name = 'Алёна'

        def prepare(workspace):
            project = workspace['projects'][0]
            shot = project['scenes'][0]
            project['scenes'] = [shot]
            shot.pop('source')
            shot['dialogue'] = dict(status='ready', language='ru', edited=True, cues=[cue])
            project['visuals'] = [dict(id=actor_id, name=name, kind='Персонаж', looks=[],
                                       voice=dict(language='ru', sample=dict(url=sample, name='Образец')))]

        self.modify(prepare)
        vault = self.app.state.vault
        vault.save('owner', {'falKey': 'fixture'})
        engine = Providers(self.store, self.media, vault)
        worker = Worker(self.store, self.media, engine, vault)
        receipt = self.submit(dict(kind='voiceover', projectId=self.project['id'], targetLanguage='ru', requestId=uid()))
        row = self.store.claim('voice')
        self.assertEqual(row['id'], receipt['ids'][0])
        raw = json.dumps({'lines': [dict(index=0, language='ru', character='Алена', voice='Russian_ReliableMan')]})
        calls = []

        def provider(_, __, ___, ____, endpoint, body):
            calls.append(endpoint)
            if endpoint == 'openrouter/router':
                self.assertNotIn(sample, body['prompt'])
                return dict(output=raw)
            self.assertEqual(endpoint, REFERENCE_SPEECH_MODEL)
            self.assertEqual(body, dict(text=cue['text'], voice='https://fixture.invalid/sample.wav',
                                        custom_audio_language='russian', cfg_scale=.5, temperature=.65))
            return dict(audio=dict(url='https://fixture.invalid/line.wav'))

        def downloaded(*_):
            file = self.media.temporary('.mp3')
            copyfile(self.media.path('owner', ref(sample)), file)
            return file

        with patch('server.voiceover.fal_step', side_effect=provider), patch.object(self.media, 'download', side_effect=downloaded), \
                patch.object(engine, 'fal_upload', return_value='https://fixture.invalid/sample.wav') as uploaded:
            output = generate_voice(row, Context(worker, row), engine)
        self.assertEqual(calls, ['openrouter/router', REFERENCE_SPEECH_MODEL])
        uploaded.assert_called_once()
        line = output['voiceover']['lines'][0]
        self.assertEqual(line['voiceModel'], REFERENCE_SPEECH_MODEL)
        self.assertTrue(line['offscreen'])
        self.store.finish(row['id'], 'voice', output)
        snapshot = self.store.workspace('owner')['workspace']['projects'][0]
        self.assertEqual(snapshot['scenes'][0]['voiceover']['lines'][0]['voiceModel'], REFERENCE_SPEECH_MODEL)
        data = row['value']['request']['inputs']
        data['actors'][0]['voice']['preset'] = 'Russian_BrightHeroine'
        result = parse_plan(raw, [dict(cue)], data, 'ru', {actor_id + '/ru': 'Russian_ReliableMan'}, 3)
        self.assertEqual(result[0]['voice'], 'Russian_BrightHeroine')

        from server.soundtrack import same_voice_inputs
        old_data = dict(data, actors=[{k: v for k, v in data['actors'][0].items() if k != 'voice'}])
        prior = dict(inputSignature='prior', spec={'seconds': 3}, request=dict(inputs=old_data, target='ru'))
        planned = dict(inputSignature='planned', spec={'seconds': 3}, request=dict(inputs=data, target='ru'))
        self.assertTrue(same_voice_inputs(prior, planned, lines=result))
        self.assertFalse(same_voice_inputs(prior, planned, lines=[dict(result[0], voice='Russian_ReliableMan')]))

    def test_timeline_speech_progress_counts_complete_scenes_once(self):
        from server.store import public_job

        voice = dict(kind='voiceover', status='running', timelineScenes={'one': 1, 'two': 1, 'three': 1},
                     request={'cuts': [{'id': 'one'}, {'id': 'two'}, {'id': 'three'}]},
                     timelinePlan_0=[[{}, {}]], timelinePlan_1=[[{}]], timelinePlan_2=[[{}]],
                     timelineSpeech={'0': [['one', {}], ['two', {}]], '1-retake-0': [['one', {}]]})
        self.assertEqual(public_job(voice)['timelineSpeechProgress'], {'ready': 1, 'total': 3})
        voice['timelineSpeech']['1'] = [['one', {}]]
        self.assertEqual(public_job(voice)['timelineSpeechProgress'], {'ready': 2, 'total': 3})
        self.assertNotIn('timelineSpeechProgress', public_job(dict(voice, status='error')))

    def test_continuous_timeline_audio_uses_one_recording_and_cuts_at_exact_samples(self):
        import wave

        from server.media import ffmpeg
        from server.providers import AMBIENCE_MODEL, Providers
        from server.studio import ref
        from server.timeline_audio import generate_timeline_audio
        from server.voice_catalog import SPEECH_MODEL
        from server.worker import Context, Worker

        def setup(workspace):
            project = workspace['projects'][0]
            project['visuals'] = [dict(id='speaker', name='Антон', kind='Персонаж', looks=[]),
                                  dict(id='listener', name='Лида', kind='Персонаж',
                                       looks=[dict(id='listener-look', name='Основной', image=self.still)])]
            for scene, text in zip(project['scenes'], ('Добрый вечер!', 'Рад вас видеть.'), strict=True):
                scene.pop('source')
                scene.update(script=text, dialogue=dict(status='ready', language='ru', edited=True, cues=[
                    dict(start=.2, end=1.2, kind='speech', speaker='on', language='ru', text=text, character='Антон'),
                ]))
            # The second scene uses a four-second cut in the montage.
            scene['takeId'] = 'chosen'
            scene['takes'] = [dict(id='chosen', url='/media/s1-b.mp4', poster=self.still, start=0, duration=4, model='fixture')]

        self.modify(setup)
        vault = self.app.state.vault
        vault.save('owner', {'falKey': 'fixture'})
        body = dict(kind='voiceover', operation='batch', projectId=self.project['id'],
                    targetLanguage='ru', speechModel=SPEECH_MODEL, ambience=True,
                    ambiencePrompt='One continuous station ambience.')
        response = self.api.post('/api/v1/jobs/plan', json=body)
        self.assertEqual(response.status_code, 200, response.text)
        plan = response.json()
        self.assertEqual(plan['count'], 2)
        self.assertEqual(sum(bool(row.get('sharedTrack')) for row in plan['rows']), 1)
        self.assertGreater(plan['estimatedTotals']['USD'], .014)
        self.assertEqual(plan['jobsWithoutEstimate'], 0)
        response = self.api.post('/api/v1/jobs', json=dict(body, requestId=uid(), planToken=plan['token']))
        self.assertEqual(response.status_code, 202, response.text)
        receipt = response.json()
        self.assertEqual(self.api.post('/api/v1/jobs/plan', json=body).json()['count'], 0)
        engine = Providers(self.store, self.media, vault)
        worker = Worker(self.store, self.media, engine, vault)
        provider_calls = []

        def provider(_, row, ctx, step, model, body):
            provider_calls.append((model, body))
            return {'audio': {'url': 'https://fixture.invalid/' + ('speech' if model == SPEECH_MODEL else 'ambient')}}

        def audio_file(owner, url, kind, check):
            path = self.media.temporary('.wav')
            if url.endswith('speech'):
                ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=300:duration=0.8',
                        '-f', 'lavfi', '-i', 'anullsrc=d=2.7:r=44100:cl=mono',
                        '-f', 'lavfi', '-i', 'sine=frequency=500:duration=0.8',
                        '-filter_complex', '[0:a][1:a][2:a]concat=n=3:v=0:a=1', '-c:a', 'pcm_s16le', path])
            else:
                ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=317:duration=7', '-c:a', 'pcm_s16le', path])
            return path

        casts = [dict(start=.2, end=1.2, text=text, original=text, character='Антон', language='ru',
                      voice='Russian_ReliableMan', emotion='neutral') for text in ('Добрый вечер!', 'Рад вас видеть.')]
        with patch('server.timeline_audio.plan_lines', side_effect=[[line] for line in casts]), \
             patch('server.timeline_audio.fal_step', side_effect=provider), patch.object(self.media, 'download', side_effect=audio_file):
            for lane, job_id in zip(('voice', 'sound'), receipt['ids'], strict=True):
                row = self.store.claim(lane, lane=lane)
                self.assertEqual(row['id'], job_id)
                result = generate_timeline_audio(row, Context(worker, row), engine)
                if lane == 'voice':
                    # The author adds a silent character to a shot while the speech file is being saved.
                    self.modify(lambda w: w['projects'][0]['scenes'][0]['bindings'].update(listener='listener-look'))
                self.store.finish(job_id, lane, result)
                with wave.open(str(self.media.path('owner', ref(result['master']))), 'rb') as master:
                    self.assertEqual(master.getnframes(), 7 * 48000)
                    full = master.readframes(master.getnframes())
                fragments = []
                for scene, seconds in zip(self.scenes, (3, 4), strict=True):
                    with wave.open(str(self.media.path('owner', ref(result['clips'][scene['id']]))), 'rb') as clip:
                        self.assertEqual(clip.getnframes(), seconds * 48000)
                        fragments.append(clip.readframes(clip.getnframes()))
                self.assertEqual(b''.join(fragments), full)
        self.assertEqual([model for model, _ in provider_calls], [SPEECH_MODEL, AMBIENCE_MODEL])
        self.assertEqual(provider_calls[0][1]['prompt'], 'Добрый вечер! <#2.7#> Рад вас видеть.')
        self.assertEqual(provider_calls[1][1]['duration_seconds'], 7)
        saved = self.store.workspace('owner')['workspace']
        for scene in saved['projects'][0]['scenes']:
            self.assertTrue(scene['mix']['voice']['url'] and scene['mix']['ambience']['url'])
            clips = [job for job in saved['jobs'] if job.get('sceneId') == scene['id'] and job.get('timelineParent')]
            self.assertEqual(len(clips), 2)
            self.assertTrue(all(job['status'] == 'done' and job['output'] for job in clips))
        scene = saved['projects'][0]['scenes'][0]
        parent = receipt['ids'][0]
        jobs = self.api.get('/api/v1/jobs', params={'timelineParent': parent, 'sceneId': scene['id']}).json()['jobs']
        child = jobs[0]
        self.modify(lambda w: w['projects'][0]['scenes'][0]['mix']['voice'].update(url=''))
        selected = self.api.post('/api/v1/actions/select_audio_version', json=dict(projectId=self.project['id'],
                                 sceneId=scene['id'], revision=scene['revision'], jobId=child['id'], previous=''))
        self.assertEqual(selected.status_code, 200, selected.text)
        self.assertEqual(self.store.scene('owner', self.project['id'], scene['id'])[1]['mix']['voice']['url'], child['output'])

    def test_runpod_speech_profiles_use_the_existing_key_and_record_the_full_track(self):
        import wave
        from types import SimpleNamespace

        from server.media import ffmpeg
        from server.model_catalog import provider_connection
        from server.providers import Providers, remote_cancel_target
        from server.studio import ref
        from server.timeline_audio import generate_timeline_audio
        from server.voice_catalog import RUNPOD_CHATTERBOX_MODEL, RUNPOD_MINIMAX_MODEL, RUNPOD_QWEN_MODEL, RUNPOD_SPEECH_MODELS
        from server.worker import Context, Worker

        vault = self.app.state.vault
        document = vault.catalog('owner')
        # Simulate a catalogue saved before the speech profiles were introduced.
        for model, provider in RUNPOD_SPEECH_MODELS.items():
            document['models'].pop(model)
            document['providers'].pop(provider)
        document['providers']['runpod'].update(key='runpod-fixture', baseUrl='https://api.runpod.ai/v2/existing-video')
        vault.save_catalog('owner', document)
        settings = self.api.get('/api/studio/settings').json()
        speech_models = {model['id']: model for model in settings['models'] if model['id'] in RUNPOD_SPEECH_MODELS}
        self.assertEqual(set(speech_models), set(RUNPOD_SPEECH_MODELS))
        self.assertTrue(all(model['params']['speechFirst'] for model in speech_models.values()))
        self.assertEqual({name for name, model in speech_models.items() if model['configured']},
                         set(RUNPOD_SPEECH_MODELS) - {RUNPOD_QWEN_MODEL})
        self.assertEqual(speech_models[RUNPOD_CHATTERBOX_MODEL]['params']['languages'], ['en'])
        self.assertNotIn('runpod-fixture', json.dumps(settings))
        assignment = self.api.put('/api/studio/settings/assignments', json=dict(
            revision=settings['revision'], assignments={'speech': RUNPOD_MINIMAX_MODEL}))
        self.assertEqual(assignment.status_code, 200, assignment.text)

        texts = ('Добрый вечер!', 'Рад вас видеть.')
        def setup(workspace):
            project = workspace['projects'][0]
            project['visuals'] = [dict(id='speaker', name='Антон', kind='Персонаж', looks=[],
                                       voice=dict(language='ru', preset='Russian_ReliableMan'))]
            for scene, text in zip(project['scenes'], texts, strict=True):
                scene.pop('source')
                scene.update(script=text, dialogue=dict(status='ready', language='ru', edited=True, cues=[
                    dict(start=.2, end=1.2, kind='speech', speaker='on', language='ru', text=text, character='speaker'),
                ]))
            project['scenes'][0]['script'] = 'Гости входят в зал. Антон говорит: «Добрый вечер!»'
            project['scenes'][0].pop('dialogue')

        self.modify(setup)
        body = dict(kind='voiceover', operation='batch', projectId=self.project['id'], speechFirst=True,
                    timelineAudio=True, speech=True, ambience=False, music=False, speechEmotion='angry')
        preview = lambda args: self.api.post('/api/v1/jobs/plan', json=args).raise_for_status().json()
        refused = preview(dict(body, speechProvider='runpod', speechModel=RUNPOD_CHATTERBOX_MODEL))
        self.assertEqual(refused['count'], 0)
        self.assertIn('поддерживает английский', refused['rows'][0]['reason'])
        plan = preview(body)
        self.assertEqual(plan['count'], 1)
        self.assertTrue(all(row['quote']['model'] == RUNPOD_MINIMAX_MODEL for row in plan['rows']))
        single = preview(dict(body, operation='single', sceneId=self.scenes[0]['id'], timelineAudio=False,
                              speechProvider='runpod', speechModel=RUNPOD_MINIMAX_MODEL))
        self.assertEqual(single['count'], 1)
        receipt = self.api.post('/api/v1/jobs', json=dict(body, planToken=plan['token'], requestId=uid()))
        self.assertEqual(receipt.status_code, 202, receipt.text)

        row = self.store.claim('speech', lane='voice')
        self.assertEqual(row['id'], receipt.json()['ids'][0])
        engine = Providers(self.store, self.media, vault)
        context = Context(Worker(self.store, self.media, engine, vault), row)
        calls = []
        endpoint = 'https://api.runpod.ai/v2/minimax-speech-02-hd'

        def request(method, url, *, headers, **options):
            self.assertEqual(headers['Authorization'], 'Bearer runpod-fixture')
            if method == 'POST':
                self.assertEqual(url, endpoint + '/run')
                calls.append(options['json']['input'])
                payload = dict(id=f'voice-{len(calls)}', status='IN_QUEUE')
            else:
                self.assertTrue(url.startswith(endpoint + '/status/voice-'), url)
                payload = dict(status='COMPLETED', output=dict(result='https://fixture.invalid/speech.mp3'))
            return SimpleNamespace(json=lambda: payload)

        def download(*args):
            path = self.media.temporary('.mp3')
            ffmpeg(['-f', 'lavfi', '-i', 'sine=duration=1', '-c:a', 'libmp3lame', path])
            return path

        with patch.object(engine, 'request', side_effect=request), patch.object(context, 'sleep'), \
             patch.object(self.media, 'download', side_effect=RuntimeError('interrupted')):
            with self.assertRaisesRegex(RuntimeError, 'interrupted'):
                generate_timeline_audio(row, context, engine)
        job_path = '/api/v1/jobs/' + row['id']
        self.assertEqual(self.api.get(job_path).json()['speechText'], '\n'.join(texts))
        self.assertEqual(remote_cancel_target(context.state())[1], endpoint + '/cancel/voice-1')
        with patch.object(engine, 'request', side_effect=request), patch.object(context, 'sleep'), \
             patch.object(self.media, 'download', side_effect=download):
            result = generate_timeline_audio(row, context, engine)
        self.store.finish(row['id'], 'speech', result)
        self.assertEqual([call['prompt'] for call in calls], list(texts))
        queue = self.api.get('/api/v1/jobs', params={'projectId': self.project['id']}).json()['jobs']
        self.assertEqual(next(job for job in queue if job['id'] == row['id'])['speechText'], '\n'.join(texts))
        self.assertEqual({job['speechText'] for job in queue if job.get('timelineParent') == row['id']}, set(texts))
        self.assertEqual([(call['voice_id'], call['emotion']) for call in calls], [('Russian_ReliableMan', 'angry')] * 2)
        with wave.open(str(self.media.path('owner', ref(result['master']))), 'rb') as master:
            self.assertEqual(master.getnframes(), 6 * 48000)
        for scene in self.scenes:
            self.assertTrue(self.store.scene('owner', self.project['id'], scene['id'])[1]['mix']['voice']['url'])
        document = vault.catalog('owner')
        document['providers'][RUNPOD_SPEECH_MODELS[RUNPOD_MINIMAX_MODEL]]['key'] = 'public-fixture'
        public = provider_connection(document, RUNPOD_SPEECH_MODELS[RUNPOD_CHATTERBOX_MODEL])
        self.assertEqual(public['key'], 'public-fixture')
        self.assertEqual(document['providers']['runpod']['key'], 'runpod-fixture')

    def test_qwen_voice_design_default_records_timeline_from_inline_mp3(self):
        from base64 import b64encode

        import httpx

        from server.media import ffmpeg
        from server.providers import Providers
        from server.timeline_audio import generate_timeline_audio
        from server.voice_catalog import RUNPOD_QWEN_MODEL, RUNPOD_SPEECH_MODELS
        from server.worker import Context, Worker

        vault = self.app.state.vault
        document = vault.catalog('owner')
        document['providers']['runpod'].update(key='account-fixture', baseUrl='https://api.runpod.ai/v2/existing-video')
        document['providers']['runpod-minimax-speech']['key'] = 'public-fixture'
        endpoint = 'https://api.runpod.ai/v2/fixture-qwen'
        document['providers'][RUNPOD_SPEECH_MODELS[RUNPOD_QWEN_MODEL]]['baseUrl'] = endpoint
        vault.save_catalog('owner', document)
        settings = self.api.get('/api/studio/settings').raise_for_status().json()
        assigned = self.api.put('/api/studio/settings/assignments', json=dict(
            revision=settings['revision'], assignments={'speech': RUNPOD_QWEN_MODEL})).raise_for_status().json()
        self.assertEqual(assigned['assignments']['speech'], RUNPOD_QWEN_MODEL)

        texts = ('Стоять!', 'Верните все мои бургеры!')
        def setup(workspace):
            for shot, text in zip(workspace['projects'][0]['scenes'], texts, strict=True):
                shot.pop('source')
                shot['script'] = f'Клоун говорит: «{text}»'
        self.modify(setup)
        body = dict(kind='voiceover', operation='batch', projectId=self.project['id'], speechFirst=True,
                    timelineAudio=True, speech=True, ambience=False, music=False, speechEmotion='angry')
        plan = self.api.post('/api/v1/jobs/plan', json=body).raise_for_status().json()
        self.assertEqual(plan['count'], 1)
        self.assertTrue(all(item['quote']['model'] == RUNPOD_QWEN_MODEL for item in plan['rows']))
        self.api.post('/api/v1/jobs', json=dict(body, planToken=plan['token'], requestId=uid())).raise_for_status()
        row = self.store.claim('speech', lane='voice')
        engine = Providers(self.store, self.media, vault)
        context = Context(Worker(self.store, self.media, engine, vault), row)
        sample = self.media.temporary('.mp3')
        ffmpeg(['-f', 'lavfi', '-i', 'sine=duration=1', '-c:a', 'libmp3lame', sample])
        encoded = b64encode(sample.read_bytes()).decode('ascii')
        calls = []
        rejected = []

        def remote(method, url, *, headers, **kwargs):
            if headers['Authorization'] == 'Bearer public-fixture':
                self.assertEqual((method, url), ('POST', endpoint + '/run'))
                rejected.append(headers['X-Request-ID'])
                error = RuntimeError('Forbidden')
                error.provider_status = 403
                raise error
            self.assertEqual(headers['Authorization'], 'Bearer account-fixture')
            if method == 'POST':
                self.assertEqual(url, endpoint + '/run')
                if not calls:
                    self.assertEqual(rejected, [headers['X-Request-ID']])
                calls.append(kwargs['json']['input'])
                return httpx.Response(200, json=dict(id=f'qwen-{len(calls)}', status='IN_QUEUE'))
            self.assertEqual(url, endpoint + f'/status/qwen-{len(calls)}')
            return httpx.Response(200, json=dict(status='COMPLETED',
                                         output=dict(audio_base64=encoded, output_format='mp3')))

        with patch.object(engine, 'request', side_effect=remote), patch.object(context, 'sleep'), \
             patch.object(self.media, 'download', side_effect=AssertionError('Inline audio should be decoded locally')):
            result = generate_timeline_audio(row, context, engine)
        self.assertEqual(context.state()['inferenceProfiles']['speech']['credentialProviderId'], 'runpod')
        self.store.finish(row['id'], 'speech', result)
        self.assertEqual([item['text'] for item in calls], list(texts))
        self.assertTrue(all(item['language'] == 'Russian' and 'angry' in item['voice_description'] for item in calls))
        self.assertEqual(calls[0]['seed'], calls[1]['seed'])
        for shot in self.scenes:
            self.assertTrue(self.store.scene('owner', self.project['id'], shot['id'])[1]['mix']['voice']['url'])

    def test_speech_snapshot_keeps_legacy_jobs_and_rejects_a_changed_speaker(self):
        from server.studio import fingerprint
        from server.voice_catalog import SPEECH_MODEL, VOICES
        from server.voiceover import voice_inputs_match, voice_job

        project = self.project
        scene = self.scenes[0]
        scene['dialogue'] = dict(status='ready', language='ru', edited=True, cues=[
            dict(start=.1, end=1.1, kind='speech', speaker='on', text='Привет!', character='Антон'),
        ])
        voices = VOICES['ru'][1]
        speaker = dict(id='speaker', kind='Персонаж', name='Антон', voice=dict(language='ru', preset=voices[0]))
        project['visuals'] = [speaker, dict(id='listener', kind='Персонаж', name='Лида')]
        job = voice_job(project, scene, 'ru', soundtrack=True,
                        synthesis=dict(model=SPEECH_MODEL, speed=1, pause=0, emotion=''))
        legacy = dict(job, inputSignature=fingerprint(job['request']['inputs']))
        scene['bindings']['listener'] = 'look'
        self.assertTrue(voice_inputs_match(project, scene, job))
        self.assertTrue(voice_inputs_match(project, scene, legacy))
        speaker['voice'] = dict(language='ru', preset=voices[1])
        self.assertFalse(voice_inputs_match(project, scene, job))
        self.assertFalse(voice_inputs_match(project, scene, legacy))

    def test_long_timeline_ambience_does_not_overwrite_moved_scenes(self):
        import wave

        from server.media import ffmpeg
        from server.providers import Providers
        from server.studio import ref
        from server.timeline_audio import generate_timeline_audio
        from server.worker import Context, Worker

        self.modify(lambda w: [shot.update(seconds=18) for shot in w['projects'][0]['scenes']])
        vault = self.app.state.vault
        vault.save('owner', {'falKey': 'fixture'})
        body = dict(kind='voiceover', operation='batch', projectId=self.project['id'], speechFirst=True,
                    timelineAudio=True, speech=False, ambience=True, ambiencePrompt='One continuous station ambience.')
        plan = self.plan(body)
        self.assertEqual(plan['count'], 1)
        job_id = self.submit(dict(body, planToken=plan['token'], requestId=uid()))['ids'][0]
        row = self.store.claim('sound', lane='sound')
        engine = Providers(self.store, self.media, vault)
        worker = Worker(self.store, self.media, engine, vault)
        path = self.media.temporary('.wav')
        ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=294:duration=30', '-c:a', 'pcm_s16le', path])
        with patch('server.timeline_audio.fal_step', return_value={'audio': {'url': 'https://fixture.invalid/room'}}) as call, \
             patch.object(self.media, 'download', return_value=path):
            result = generate_timeline_audio(row, Context(worker, row), engine)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(call.call_args.args[-1]['duration_seconds'], 30)
        self.assertTrue(call.call_args.args[-1]['loop'])
        with wave.open(str(self.media.path('owner', ref(result['master']))), 'rb') as audio:
            self.assertEqual(audio.getnframes(), 36 * 48000)
        self.modify(lambda w: w['projects'][0]['scenes'].reverse())
        self.store.finish(job_id, 'sound', result)
        value = self.store.workspace('owner')['workspace']
        self.assertTrue(all(not shot['mix']['ambience']['url'] for shot in value['projects'][0]['scenes']))
        jobs = [job for job in value['jobs'] if job['id'] == job_id or job.get('timelineParent') == job_id]
        self.assertEqual(len(jobs), 3)
        self.assertTrue(all(job['status'] == 'stale' and job['output'] for job in jobs))

    def test_story_soundtrack_preserves_music_across_cuts_and_layers_timed_foley(self):
        import wave
        import numpy as np
        from server.media import ffmpeg
        from server.providers import AMBIENCE_MODEL, MUSIC_MODEL, Providers
        from server.studio import ref
        from server.timeline_audio import generate_timeline_audio
        from server.worker import Context, Worker

        def setup(w):
            for shot, script in zip(w['projects'][0]['scenes'], ['Танцует под свинг.', 'Музыка стихает. Гудит теплоход.']):
                shot.pop('source')
                shot.update(script=script, dialogue=dict(status='no_speech', language='ru', cues=[], edited=True))
        self.modify(setup)
        self.app.state.vault.save('owner', {'falKey': 'fixture'})
        engine = Providers(self.store, self.media, self.app.state.vault)
        worker = Worker(self.store, self.media, engine, self.app.state.vault)
        calls = []
        spots = [dict(index=0, focus='music', ambience='Open river air', music='Swing quartet in motion'),
                 dict(index=1, ambience='=Open river air=', music='The swing fades under dialogue', musicContinues=True,
                      musicEnd=.75, fadeOut=1, focus='effect', effect='Steam whistle', effectEvidence='Гудит теплоход', effectStart=.5)]
        def provider(_, row, ctx, step, model, body):
            calls.append((model, body))
            if model == 'openrouter/router':
                return {'output': json.dumps({'shots': spots})}
            return {'audio': {'url': 'https://fixture.invalid/record'}}
        def download(*args):
            path = self.media.temporary('.wav')
            ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=379:duration=6', '-ar', 48000, path])
            return path
        body = dict(kind='voiceover', operation='batch', projectId=self.project['id'])
        plan = self.api.post('/api/v1/jobs/plan', json=body).json()
        self.assertEqual(plan['count'], 1)
        self.assertEqual({row['stage'] for row in plan['rows']}, {'voice', 'ambience', 'music'})
        self.assertTrue(all(r['reason'] for r in plan['rows'] if r['stage'] == 'voice'))
        job_id = self.api.post('/api/v1/jobs', json=dict(body, requestId=uid(), planToken=plan['token'])).json()['ids'][0]
        row = self.store.claim('beds', lane='sound')
        with patch('server.sound_design.fal_step', side_effect=provider), patch.object(self.media, 'download', side_effect=download):
            result = generate_timeline_audio(row, Context(worker, row), engine)
        self.store.finish(job_id, 'beds', result)
        self.assertEqual([m for m, _ in calls], ['openrouter/router', AMBIENCE_MODEL, AMBIENCE_MODEL, MUSIC_MODEL])
        self.assertEqual(calls[-1][1]['music_length_ms'], 5250)
        self.assertTrue(calls[-1][1]['force_instrumental'])
        self.assertIn('Steam whistle', calls[2][1]['text'])
        def read(asset):
            with wave.open(str(self.media.path('owner', ref(asset))), 'rb') as src:
                return np.frombuffer(src.readframes(src.getnframes()), dtype='<i2').reshape(-1, 2)
        scenes = self.store.workspace('owner')['workspace']['projects'][0]['scenes']
        self.assertEqual(len(read(result['master'])), 6 * 48000)
        from server.sound_design import cue_targets, recorded_sources, source_key
        job = self.store.job(job_id)['value']
        sources = recorded_sources(job)
        events = {e['role']: e for e in cue_targets(job['request'], job['soundCues'])[1]}
        river = read(sources[source_key(events['ambience'])])[48000:96000]
        mounted = read(scenes[0]['mix']['ambience']['url'])[48000:96000]
        np.testing.assert_allclose(mounted, river * 10 ** (-12 / 20), atol=1)
        music = np.concatenate([read(s['mix']['music']['url']) for s in scenes])
        self.assertLess(abs(int(music[144000, 0]) - int(music[143999, 0])), 2000)
        self.assertGreater(np.abs(music[143940:144060]).max(), 1000)
        self.assertFalse(np.any(music[252000:]))
        self.assertTrue(all(s['mix']['ambience']['url'] for s in scenes))
        self.assertEqual(scenes[0]['mix']['music']['gain'], .78)
        args, filters = self.media.mix_audio('owner', scenes[0], None, {}, 4, solo='music')
        self.assertNotIn('-stream_loop', args)
        self.assertIn('atempo=0.75', ''.join(filters))
        film = self.api.get('/api/v1/projects/' + self.project['id'] + '/audio')
        self.assertEqual((film.status_code, film.headers['content-type']), (200, 'audio/mp4'))
        self.assertEqual(self.api.get('/api/v1/projects/' + self.project['id'] + '/audio?basis=bad').status_code, 400)
        # A second preview reuses the spotting sheet, prices the shared song only once, and never calls a model.
        again = self.api.post('/api/v1/jobs/plan', json=dict(body, replaceMusic=True)).json()
        music_rows = [r for r in again['rows'] if r['stage'] == 'music']
        self.assertEqual([r['quote']['amount'] for r in music_rows], [.6, 0])
        self.assertTrue(music_rows[1]['sharedTrack'])
        single_body = dict(body, speechFirst=True, sceneIds=[scenes[1]['id']], music=True, replaceMusic=True)
        single = self.plan(single_body)
        self.assertEqual({r['sceneId'] for r in single['rows']}, {scenes[1]['id']})
        self.assertEqual(next(r for r in single['rows'] if r['stage'] == 'music')['quote']['amount'], 0)
        next_id = self.submit(dict(single_body, requestId=uid(), planToken=single['token']))['ids'][0]
        next_row = self.store.claim('single', lane='sound')
        self.assertEqual(next_row['id'], next_id)
        with patch('server.sound_design.fal_step', side_effect=AssertionError('A mounted continuous cue was already paid for')):
            selected = generate_timeline_audio(next_row, Context(worker, next_row), engine)
        self.store.finish(next_id, 'single', selected)
        np.testing.assert_array_equal(read(selected['layers']['music'][scenes[1]['id']]), music[144000:])

        # Re-spotting a legacy film may reword a prompt; a partial edit still needs the neighbour's performance.
        from copy import deepcopy
        from server.sound_design import continuity_key, plan_beds
        from server.studio import fingerprint
        workspace = self.store.workspace('owner')['workspace']
        for version in (1, 2):
            with self.subTest(previous_score_version=version):
                old = deepcopy(job)
                old['request']['scoreVersion'] = version
                for shot in old['request']['story']:
                    shot.pop('locations')
                    if version == 1:
                        shot.pop('hasSpeech')
                        shot.pop('speechWindows', None)
                old['scoreSignature'] = fingerprint(old['request']['story'])
                workspace['jobs'] = [old, *(c for c in workspace['jobs'] if c.get('timelineParent') == job_id)]
                _, parents = plan_beds(workspace, workspace['projects'][0], [scenes[1]], dict(replaceMusic=True),
                                       {'falKey': 'fixture'}, self.store.config, ambience=False, music=True)
                upgraded = parents[0]['request']
                self.assertNotIn('knownCues', upgraded)
                self.assertEqual(upgraded['continuingSources'][continuity_key(events['music'])], sources[source_key(events['music'])])

    def test_sound_design_respects_silence_new_locations_and_an_interior_music_entrance(self):
        from server.sound_design import parse_cues, spans
        from server.voiceover import scene_has_dialogue
        plan = [dict(index=0, ambience='Cold server room, cooling fans', music=''),
                dict(index=1, ambience='', music=''),
                dict(index=2, ambience='Wind over dry grass', music='Slow solo cello', musicStart=.6),
                dict(index=3, ambience='=', music='=', effect='Rain strikes a metal roof', effectEvidence='дождь бьёт по крыше', effectStart=.25)]
        shots = [dict(script=s, hasSpeech=False) for s in ('Серверная.', 'Тишина.', 'Ветер в траве.', 'Слышно, как дождь бьёт по крыше.')]
        cues = parse_cues(json.dumps(dict(shots=plan)), 0, shots, {})
        events = spans([dict(frames=48)] * 4, cues)
        intervals = {event['prompt']: (event['start'] / 48000, event['end'] / 48000) for event in events}
        self.assertEqual(intervals, {'Cold server room, cooling fans': (0, 2), 'Wind over dry grass': (4, 8),
                                    'Slow solo cello': (5.2, 8), 'Rain strikes a metal roof': (6.5, 8)})
        self.assertFalse(scene_has_dialogue(dict(script='Audio: waves and a foghorn.')))
        self.assertTrue(scene_has_dialogue(dict(script='Лида — Я слышу дождь.')))
        self.assertTrue(scene_has_dialogue(dict(script='Narrator: A year passed.')))
        self.assertFalse(scene_has_dialogue(dict(script='Последние слова Алёны в третьей серии — «Сейчас начнётся шоу» (не повторять в звуке).')))

    def test_sound_design_accepts_shot_local_seconds_and_ignores_silent_layer_timing(self):
        from server.sound_design import parse_cues, spans

        shot = dict(script='Sound: a short knock on wood.', hasSpeech=True, seconds=4)
        spot = dict(index=0, focus='speech', ambience='', music='', effect='Wooden knock', effectEvidence='knock on wood',
                    effectStart=2, effectEnd=3.5, musicStart=None, musicEnd=12, fadeOut=None)
        cues = parse_cues(json.dumps(dict(shots=[spot])), 0, [shot], {})
        event, = spans([dict(frames=96)], cues)
        self.assertEqual((event['start'], event['end']), (96000, 168000))
        clipped = parse_cues(json.dumps(dict(shots=[dict(spot, effectEnd=4.5)])), 0, [shot], {})
        self.assertEqual(clipped[0]['effectEnd'], 1)
        outside = parse_cues(json.dumps(dict(shots=[dict(spot, effectStart=4, effectEnd=4.5)])), 0, [shot], {})
        self.assertEqual(outside[0]['effect'], '')
        with self.assertRaisesRegex(ValueError, 'Сцена 1.*effectStart/effectEnd'):
            parse_cues(json.dumps(dict(shots=[dict(spot, effectEnd=1.5)])), 0, [shot], {})

    def test_sound_design_handles_quoted_timings_and_null_defaults(self):
        from server.sound_design import parse_cues
        shots = [dict(script='An instrumental opening.', hasSpeech=False, seconds=4)]
        spot = dict(index=0, focus='music', ambience='', music='Bass', musicStart=None, musicEnd='0,8',
                    fadeIn='0.25', fadeOut=None)
        cue, = parse_cues(json.dumps(dict(shots=[spot])), 0, shots, {})
        self.assertEqual((cue['musicStart'], cue['musicEnd'], cue['fadeIn'], cue['fadeOut']), (0, .8, .25, 0))
        with self.assertRaisesRegex(ValueError, 'musicStart/musicEnd'):
            parse_cues(json.dumps(dict(shots=[dict(spot, musicStart='0.9')])), 0, shots, {})

    def test_sound_design_short_action_keeps_delayed_impact(self):
        import numpy as np
        import wave
        from server.sound_design import RATE, impact_offset, samples
        from server.timeline_audio import initialize_wav
        path = self.media.temporary('.wav')
        raw = np.zeros((RATE, 2), dtype='<i2')
        raw[30000:30100] = 10000
        with wave.open(str(path), 'wb') as target:
            initialize_wav(target)
            target.writeframes(raw.tobytes())
        length = RATE // 5
        event = dict(role='effect', start=RATE, end=RATE + length, fadeIn=0, fadeOut=0,
                     sourceOffset=impact_offset(path, length))
        self.assertEqual(impact_offset(path, RATE), 0)
        with wave.open(str(path), 'rb') as recording:
            self.assertIsNone(samples(event, recording, 0, RATE))
            pos, signal = samples(event, recording, RATE, 2 * RATE)
            self.assertEqual((pos, len(signal)), (0, length))
            self.assertGreater(np.max(signal), 9000)

    def test_sound_design_foreground_follows_the_brief_across_a_cut(self):
        import numpy as np
        from server.sound_design import RATE, cue_targets, focus_automation, parse_cues
        shots = [dict(id=str(i), frames=72, script=script, hasSpeech=voice) for i, (script, voice) in enumerate([
            ('Она делает шаг. Motion: compact dance steps. Sound: tail of lively terrace music, no intelligible background speech.', False),
            ('София — Как всегда. Audio: music continues underneath the line.', True),
            ('У причала. Звук: вода у борта; гудок теплохода. Камера: крупный план.', False),
            ('Солнце заходит. Полная тишина.', False),
            ('The detective stops as the footsteps approach in the dark.', False),
        ])]
        plan = [dict(index=0, music='Live dance tune', ambience='Crowd and glasses', effect='Shoes tapping',
                     effectEvidence='compact dance steps', focus='music'),
                dict(index=1, music='=the same tune gets quieter=', ambience='=crowd=', focus='speech'),
                dict(index=2, music='', ambience='Water at the hull', effect='Ship horn', effectStart=.5, effectEnd=.75,
                     effectEvidence='гудок теплохода', focus='effect'),
                dict(index=3, music='=', ambience='=', focus='silence'),
                dict(index=4, music='', ambience='', effect='Footsteps coming closer',
                     effectEvidence='footsteps approach', focus='effect')]
        cues = parse_cues(json.dumps(dict(shots=plan)), 0, shots, {})
        children = [dict(sceneId=s['id'], spec=dict(audioRole=r)) for s in shots for r in ('music', 'ambience')]
        _, events = cue_targets(dict(story=shots, children=children, override=''), cues)
        self.assertEqual([(e['role'], e['start']/RATE, e['end']/RATE) for e in events],
                         [('ambience', 6, 9), ('effect', 7.5, 8.25), ('effect', 12, 15), ('music', 0, 6)])
        times, levels = focus_automation(shots, cues)
        gain = lambda role, sec: np.interp(np.asarray(sec) * RATE, times, levels[role])
        self.assertAlmostEqual(gain('music', 1), 1)
        self.assertAlmostEqual(gain('music', 4), 10 ** (-10/20))
        self.assertLess(abs(gain('music', 3) - gain('music', 3 - 1/RATE)), .0001)
        self.assertAlmostEqual(gain('ambience', 6.5), 1)
        self.assertAlmostEqual(gain('effect', 7.9), 1)
        self.assertAlmostEqual(gain('effect', 13), 1)
        # A late line leaves the music playing through the picture cut and lets it recover in the pause.
        shots[1]['speechWindows'] = [[RATE, 2 * RATE]]
        times, levels = focus_automation(shots, cues)
        self.assertAlmostEqual(gain('music', 3.55), 1)
        self.assertAlmostEqual(gain('music', 4), 10 ** (-10/20))
        self.assertAlmostEqual(gain('music', 5.5), 1)

    def test_sound_design_resolves_conflicting_ambience_flags_across_locations(self):
        from server.sound_design import RATE, parse_cues, spans

        story = [dict(frames=72, script='', hasSpeech=False, locations=[location] if location else [], setting=[prop])
                 for location, prop in [('Kitchen', 'Kettle'), ('Kitchen', 'Bowl'), (None, 'Boat'),
                                        ('Kitchen', 'Plate'), ('Hall', 'Door')]]
        spots = [dict(index=0, focus='ambience', ambience='A refrigerator hum', music='Solo piano'),
                 dict(index=1, focus='ambience', ambience='Steady fridge motor', ambienceContinues=True, music='='),
                 dict(index=2, focus='ambience', ambience='Waves wash at the pier', ambienceContinues=True,
                      music='Piano continues', musicContinues=True),
                 dict(index=3, focus='ambience', ambience='=', music='='),
                 dict(index=4, focus='music', ambience='', ambienceContinues=True, music='=')]
        opening = parse_cues(json.dumps({'shots': spots[:2]}), 0, story[:2], {})
        ending = parse_cues(json.dumps({'shots': spots[2:]}), 2, story[2:], opening[-1],
                            previous_locations=story[1]['locations'])
        self.assertEqual([c['ambience'] for c in opening + ending],
                         ['A refrigerator hum', 'A refrigerator hum', 'Waves wash at the pier', 'Waves wash at the pier', ''])
        music = [e for e in spans(story, opening + ending) if e['role'] == 'music']
        self.assertEqual([(e['start'], e['end'], e['prompt']) for e in music], [(0, 15 * RATE, 'Solo piano')])

    def test_sound_design_checks_the_authored_foreground_and_recorded_signal(self):
        import wave
        import numpy as np
        from server.sound_design import RATE, audible_recording, parse_cues, sound_brief
        from server.timeline_audio import initialize_wav
        shot = dict(script='Motion:\nThe dancer turns.\nSound:\nOnly a waltz, with distant rain.', hasSpeech=False)
        self.assertEqual(sound_brief(shot['script'])[0], 'Only a waltz, with distant rain.')
        missing = dict(index=0, focus='music', music='', ambience='Rain')
        with self.assertRaisesRegex(ValueError, 'главного звука'):
            parse_cues(json.dumps(dict(shots=[missing])), 0, [shot], {})
        present = dict(missing, music='String waltz', ambienceEvidence='distant rain')
        self.assertEqual(parse_cues(json.dumps(dict(shots=[present])), 0, [shot], {})[0]['ambience'], 'Rain')
        path = self.media.temporary('.wav')
        samples = np.zeros((RATE + 12, 2), dtype='<i2')
        def write():
            with wave.open(str(path), 'wb') as wav:
                initialize_wav(wav)
                wav.writeframes(samples.tobytes())
        write()
        self.assertFalse(audible_recording(path, 'effect', 500, lambda: None))
        samples[RATE // 2] = 10000
        write()
        self.assertTrue(audible_recording(path, 'effect', 500, lambda: None))
        self.assertFalse(audible_recording(path, 'music', 3000, lambda: None))
        samples[RATE // 4:RATE // 2] = 100
        write()
        self.assertTrue(audible_recording(path, 'music', 3000, lambda: None))

    def test_sound_design_anchors_opening_music_and_recovers_verbatim_effect_evidence(self):
        from server.sound_design import RATE, parse_cues, spans

        story = [dict(frames=72, script=script, hasSpeech=voice) for script, voice in (
            ('Sound: The live waltz is already playing, with quiet terrace chatter.', False),
            ('Sound: The same waltz continues under the line.', True),
            ('Sound: Crisp toast first, then a single connected cluster of light glass clinks.', True),
            ('Sound: The first bars of a slow terrace song begin here.', False),
        )]
        spots = [
            dict(index=0, focus='music', ambience='Quiet terrace chatter', ambienceContinues=True,
                 ambienceEvidence='quiet terrace chatter', music='Live waltz', musicContinues=True),
            dict(index=1, focus='speech', ambience='=', music='='),
            dict(index=2, focus='effect', ambience='', music='', effectEvidence='За знакомство!',
                 effect='Crisp toast sound followed by a cluster of light glass clinks, close and clear'),
            dict(index=3, focus='music', ambience='', music='Slow terrace song', musicContinues=True),
        ]
        cues = parse_cues(json.dumps({'shots': spots}), 0, story, {})
        self.assertEqual(cues[0]['ambience'], 'Quiet terrace chatter')
        self.assertEqual(cues[2]['effectEvidence'], 'cluster of light glass clinks')
        music = [event for event in spans(story, cues) if event['role'] == 'music']
        self.assertEqual([(event['start'] / RATE, event['end'] / RATE) for event in music], [(0, 6), (9, 12)])
        story[2]['script'] = 'Sound: no sharp taps from hard wooden shoes.'
        spots[2]['effect'] = 'Sharp taps from hard wooden shoes'
        with self.assertRaisesRegex(ValueError, 'сцены 3.*точная цитата'):
            parse_cues(json.dumps({'shots': spots}), 0, story, {})

    def test_timeline_sound_inputs_survive_browser_number_round_trip(self):
        from server.timeline_audio import input_change

        def prepare(workspace):
            project = workspace['projects'][0]
            project.update(mode='create', workMode='photo-audio-prompt')
            first = project['scenes'][0]
            first.update(seconds=3.0, script='Лида — Идём. Sound: distant rain.',
                         dialogue=dict(status='ready', edited=True, language='ru', cues=[dict(
                             kind='speech', start=0.0, end=1.0, text='Идём.', speaker='on', language='ru')]))

        self.modify(prepare)
        self.app.state.vault.save('owner', {'falKey': 'fixture'})
        body = dict(kind='voiceover', operation='batch', projectId=self.project['id'], speechFirst=True,
                    timelineAudio=True, ambience=True, music=True, requestId=uid())
        jobs = [self.store.job(identifier)['value'] for identifier in self.submit(body)['ids']]
        self.assertEqual({job['kind'] for job in jobs}, {'audio', 'voiceover'})

        def browser_round_trip(workspace):
            first = workspace['projects'][0]['scenes'][0]
            first['seconds'] = 3
            first['dialogue']['cues'][0].update(start=0, end=1)

        self.modify(browser_round_trip)
        project, first = self.store.scene('owner', self.project['id'], self.scenes[0]['id'])
        for job in jobs:
            self.assertEqual(input_change(project, job['request']), '', job['kind'])
        first['seconds'] = 3.01  # The frame count can stay at 72 even if the actual authored duration changes.
        for job in jobs:
            self.assertTrue(input_change(project, job['request']), job['kind'])

    def test_storyboard_sound_autostart_is_idempotent_and_respects_text_only(self):
        from server.assistant import queue_storyboard_sound
        from server.production import Production
        self.app.state.vault.save('owner', {'falKey': 'fixture'})
        production = Production(self.store, self.media, self.app.state.vault, None, None)
        project_id, turn = self.project['id'], uid()
        self.modify(lambda w: w['projects'][0].update(mode='create', workMode='photo-audio-prompt', autoSoundtrack=False))
        def queue():
            return queue_storyboard_sound(production, 'owner', project_id, turn, lambda db: None)[0]
        self.assertEqual(queue(), [])
        self.modify(lambda w: w['projects'][0].update(autoSoundtrack=True))
        ids = queue()
        self.assertTrue(ids)
        self.assertEqual(queue(), ids)
        self.assertEqual(len(self.store.workspace('owner')['workspace']['jobs']), len(ids))

    def test_timeline_audio_retry_from_a_scene_requeues_the_shared_job(self):
        self.app.state.vault.save('owner', {'falKey': 'fixture'})
        project_id = self.project['id']
        body = dict(kind='voiceover', operation='batch', projectId=project_id, speechFirst=True,
                    timelineAudio=True, speech=False, ambience=True, requestId=uid())
        first = self.submit(body)['ids'][0]
        self.store.patch_job(first, {'status': 'error', 'phase': 'failed', 'submissionState': 'rejected'})
        retry = self.submit(dict(kind='audio-retry', projectId=project_id,
                                 sceneId=self.scenes[-1]['id'], jobIds=[first], requestId=uid()))
        self.assertEqual(retry['count'], 1)
        value = self.store.job(retry['ids'][0])['value']
        self.assertEqual(value['retryOf'], first)
        self.assertEqual(set(value['timelineScenes']), {shot['id'] for shot in self.scenes})

    def test_speech_first_records_natural_timing_then_drives_video_with_current_audio(self):
        from server.media import ffmpeg, inspect
        from server.providers import FAL_QUEUE, Providers
        from server.studio import ref
        from server.voice_catalog import ELEVEN_SPEECH_MODEL
        from server.voiceover import generate_voice
        from server.worker import Context, Worker

        def setup(workspace):
            project = workspace['projects'][0]
            project['mode'] = 'create'
            shot, silent = project['scenes']
            shot.pop('source')
            silent.pop('source')
            shot['keys']['first'].update(image=self.still, chosen=True)
            shot.update(script='Антон говорит с гостями.', dialogue=dict(status='ready', language='ru', edited=True, cues=[
                dict(start=.2, end=.8, kind='speech', speaker='on', language='ru', text='Добрый вечер!', character='Антон'),
                dict(start=1, end=2, kind='speech', speaker='on', language='ru', text='Рад вас видеть.', character='Антон'),
            ]))

        self.modify(setup)
        vault = self.app.state.vault
        vault.save('owner', {'falKey': 'fixture'})
        p = self.project['id']
        s, silent = (shot['id'] for shot in self.scenes)
        audio = dict(kind='voiceover', operation='batch', projectId=p, speechFirst=True, targetLanguage='ru',
                     speechModel=ELEVEN_SPEECH_MODEL, speechSpeed=.9, speechPause=.4, ambience=False)
        v = dict(kind='video', operation='single', projectId=p, sceneIds=[s],
                 model='fal-ai/veo3.1/first-last-frame-to-video')
        self.assertTrue(self.plan(v)['rows'][0]['audioRequired'])
        self.assertEqual(self.plan(dict(v, sceneIds=[silent]))['count'], 1)
        plan = self.plan(audio)
        self.assertEqual(plan['count'], 1)
        self.assertEqual(plan['rows'][0]['quote']['model'], ELEVEN_SPEECH_MODEL)
        self.assertGreater(plan['rows'][0]['quote']['amount'], 0)
        receipt = self.submit(dict(audio, requestId=uid(), planToken=plan['token']))
        row = self.store.claim('speech', lane='voice')
        self.assertEqual(row['id'], receipt['ids'][0])
        self.assertEqual(self.plan(v)['count'], 0)
        engine = Providers(self.store, self.media, vault)
        worker = Worker(self.store, self.media, engine, vault)

        def speech_call(_, row, ctx, step, endpoint, body):
            if endpoint == ELEVEN_SPEECH_MODEL:
                self.assertEqual((body['language_code'], body['voice'], body['speed']), ('ru', 'Roger', .9))
                return dict(audio=dict(url='https://fixture.invalid/audio.mp3'))
            cues = json.loads(body['prompt'])['cues']
            return dict(output=json.dumps(dict(lines=[dict(index=i, language='ru', voice='Russian_ReliableMan')
                                                      for i in range(len(cues))])))

        def voice_file(*_):
            path = self.media.temporary('.mp3')
            ffmpeg(['-f', 'lavfi', '-i', 'sine=duration=1.95', '-c:a', 'libmp3lame', path])
            return path

        with patch('server.voiceover.fal_step', side_effect=speech_call), patch.object(self.media, 'download', side_effect=voice_file):
            result = generate_voice(row, Context(worker, row), engine)
        self.store.finish(row['id'], 'speech', result)
        voice, track = result['voiceover'], result['track']
        first, second = voice['lines']
        self.assertAlmostEqual(first['end'] - first['start'], first['duration'], places=4)
        self.assertAlmostEqual(second['start'] - first['end'], .4, places=4)
        self.assertGreater(voice['seconds'], 5)
        self.assertNotIn('approved', voice)
        self.assertEqual(self.plan(v)['rows'][0]['seconds'], 6)
        self.assertEqual(self.plan(dict(v, seconds=4))['count'], 0)
        frame_plan = self.plan(v)
        self.assertEqual(frame_plan['rows'][0]['speechDelivery'], 'timings')
        clip = self.submit(dict(v, requestId=uid(), planToken=frame_plan['token']))['ids'][0]
        frames_job = self.store.claim('video', lane='general')
        self.assertEqual(frames_job['id'], clip)
        self.assertIn(f"{second['start']:.3f}–{second['end']:.3f}s", frames_job['value']['request']['prompt'])
        self.assertEqual(frames_job['value']['request']['durationMs'], 6000)
        self.store.patch_job(clip, dict(status='cancelled'), 'video')

        avatar = dict(v, inputMode='voice', model='fal-ai/kling-video/v1/pro/ai-avatar')
        plan = self.plan(avatar)
        self.assertAlmostEqual(plan['rows'][0]['seconds'], voice['seconds'], places=3)
        take_id = self.submit(dict(avatar, requestId=uid(), planToken=plan['token']))['ids'][0]
        avatar_row = self.store.claim('avatar', lane='general')
        self.assertEqual(avatar_row['id'], take_id)

        def upload(_, path, mime):
            self.assertEqual(mime, 'audio/mp4')
            self.assertAlmostEqual(inspect(path)['durationMs'] / 1000, voice['seconds'], places=2)
            return 'https://fixture.invalid/recording.m4a'

        video_file = self.media.temporary('.mp4')
        ffmpeg(['-f', 'lavfi', '-i', 'testsrc2=size=108x192:rate=24', '-i', self.media.path('owner', ref(track)),
                '-t', voice['seconds'], '-c:v', 'libx264', '-c:a', 'aac', video_file])
        video_info = inspect(video_file)
        fixture = dict(take=dict(video=self.media.save('owner', video_file, metadata=video_info), poster=self.image(), **video_info))
        with patch.object(engine, 'fal_upload', side_effect=upload), patch.object(engine, 'poll', return_value=fixture), \
                patch.object(engine, 'request') as provider:
            provider.return_value.json.return_value = dict(request_id='avatar-fixture')
            result = engine.generate(avatar_row, Context(worker, avatar_row))
        self.assertEqual(provider.call_args.args, ('POST', FAL_QUEUE + avatar['model']))
        body = provider.call_args.kwargs['json']
        self.assertEqual(body['audio_url'], 'https://fixture.invalid/recording.m4a')
        self.assertTrue(body['image_url'].startswith('data:image/jpeg;base64,'))
        self.assertNotIn('duration', body)
        self.store.finish(take_id, 'avatar', result)
        _, scene = self.store.scene('owner', p, s)
        self.assertEqual(scene['takeId'], take_id)
        self.assertTrue(scene['takes'][0]['audioDriven'])
        self.assertEqual(scene['takes'][0]['syncedVoice'], track)
        sync = self.api.post('/api/submit', json=dict(kind='video', operation='voiceover-sync', projectId=p,
                             sceneId=s, requestId=uid(), takeId=take_id, track=track))
        self.assertEqual(sync.status_code, 409)
        self.assertIn('уже создан', sync.json()['detail'])
        self.modify(lambda w: w['projects'][0]['scenes'][0].update(script='Изменённый сценарий.'))
        self.assertEqual(self.plan(avatar)['count'], 1)
        self.modify(lambda w: w['projects'][0]['scenes'][0]['mix']['voice'].update(url=''))
        self.assertTrue(self.plan(avatar)['rows'][0]['audioRequired'])

    def test_speech_first_uses_legacy_and_uploaded_tracks_as_soon_as_they_are_selected(self):
        from server.media import ffmpeg
        from server.studio import key
        from server.voiceover import eleven_voice

        self.assertEqual(eleven_voice(dict(language='en', voice='English_CalmWoman'),
                                      dict(language='ru', preset='Russian_AmbitiousWoman')), 'Sarah')

        recording = self.media.temporary('.wav')
        ffmpeg(['-f', 'lavfi', '-i', 'sine=duration=3', recording])
        track = key(self.media.save('owner', recording))
        line = dict(text='Добрый день', original='Добрый день', start=.2, end=1.2, duration=1, language='ru',
                    character='Антон', voice='Russian_ReliableMan', emotion='neutral', url=track)
        project_id = self.project['id']
        def setup(workspace):
            project = workspace['projects'][0]
            project['mode'] = 'create'
            for shot in project['scenes']:
                shot['mix']['voice']['url'] = track
                shot['keys']['first'].update(image=self.still, chosen=True)
                shot['script'] = 'Антон говорит: «Добрый день».'
            project['scenes'][0]['voiceover'] = dict(track=track, target='ru', seconds=3, lines=[line])
        self.modify(setup)
        audio = dict(kind='voiceover', operation='batch', projectId=project_id, speechFirst=True,
                     speech=True, targetLanguage='ru', ambience=False)
        rows = self.plan(audio)['rows']
        self.assertEqual([r['reason'] for r in rows], ['Озвучка готова', 'Загруженная запись'])
        video = dict(self.batch('video'), speechFirst=True)
        self.assertEqual(self.plan(video)['count'], 2)
        self.assertEqual([r['speechDelivery'] for r in self.plan(video)['rows']], ['timings', 'duration'])
        self.modify(lambda w: w['projects'][0]['scenes'][1]['mix']['voice'].update(offset=.3))
        self.assertEqual(self.plan(video)['rows'][1]['voiceSeconds'], 2.7)
        self.app.state.vault.save('owner', {'falKey':'fixture'})
        other = self.plan(dict(audio, targetLanguage='en'))
        self.assertEqual(other['count'], 1)
        self.assertEqual(other['rows'][0]['stage'], 'voice')
        take_id = uid()
        def mount(w):
            shot = w['projects'][0]['scenes'][1]
            shot.update(takeId=take_id, takes=[dict(id=take_id, model='viduq3-turbo', url='/media/s1-a.mp4',
                                                   poster=self.still, start=0, duration=3)])
        self.modify(mount)
        sync = self.submit(dict(kind='video', operation='voiceover-sync', projectId=project_id,
                                sceneId=self.scenes[1]['id'], takeId=take_id, track=track, requestId=uid()))
        request = self.store.job(sync['ids'][0])['value']['request']
        self.assertEqual((request['track'], request['offset']), (track, .3))
        self.assertTrue(request['detectSpeaker'])
        self.assertNotIn('pictureSync', request)

    def test_legacy_voice_drives_new_take_at_its_recorded_times(self):
        from server.media import ffmpeg
        from server.providers import Providers
        from server.speaker_coverage import recorded_coverage
        from server.studio import key, ref
        from server.voice_sync import generate_sync
        from server.worker import Worker, Context

        path = self.media.temporary('.wav')
        ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=673:sample_rate=48000:duration=3', '-c:a', 'pcm_s16le', path])
        track = key(self.media.save('owner', path))
        speech = dict(start=1.5, end=2.5, duration=1, character='София', text='Привет',
                      language='ru', original='Привет', emotion='neutral', voice='Russian_BrightHeroine',
                      url='/media/station.wav', pictureFrames=[8, 28])
        take = dict(id=uid(), model='viduq3-turbo', url='/media/s1-a.mp4', poster=self.still, start=0, duration=3)
        def prepare(w):
            project = w['projects'][0]
            shot = project['scenes'][0]
            shot.pop('source', None)
            shot.update(takes=[take], takeId=take['id'], seconds=3, voiceover=dict(
                track=track, target='ru', seconds=3, lines=[dict(speech, character='Рассказчик', start=0, end=1), speech]))
            shot['mix']['voice']['url'] = track
        self.modify(prepare)
        project, scene_id = self.project['id'], self.scenes[0]['id']
        vault = self.app.state.vault
        vault.save('owner', {'falKey': 'fixture'})
        self.submit(dict(kind='video', operation='voiceover-sync', speechFirst=True, projectId=project,
                         sceneId=scene_id, takeId=take['id'], track=track, requestId=uid()))
        job = self.store.claim('review', lane='sound')
        self.assertTrue(job['value']['request']['recordedTiming'])
        face = dict(box=[.2,.2,.6,.7], point=[.4,.48], mouth=[.3,.5,.5,.6])
        faces = [dict(face, frame=n) for n in range(36,61,4)]
        with self.assertRaisesRegex(ValueError, 'София.*1.50–2.50'):
            recorded_coverage([speech], {0:[faces[:3]]})
        engine = Providers(self.store, self.media, vault)
        def pcm(source, start=0):
            return ffmpeg(['-ss', start, '-i', source, '-t', 1, '-map', '0:a:0', '-ar', '48000', '-ac', '1',
                           '-f','s16le','pipe:1'], check=lambda: None)
        def upload(_, path, mime):
            if mime == 'audio/wav':
                self.assertEqual(pcm(path), pcm(self.media.path('owner', ref(track)), 1.5))
            return 'https://fixture.invalid/' + path.name
        with patch('server.voice_sync.coverage_options', return_value={1:[faces]}), \
                patch('server.voice_sync.render_voice_file', side_effect=AssertionError('rebuilt selected voice')), \
                patch('server.voice_sync.conform_speaking_shots', side_effect=AssertionError('reused old frame timing')), \
                patch.object(engine, 'fal_upload', side_effect=upload), \
                patch('server.voice_sync.fal_step', side_effect=RuntimeError('fixture submission')) as submit:
            with self.assertRaisesRegex(RuntimeError, 'fixture submission'):
                generate_sync(job, Context(Worker(self.store, self.media, engine, vault), job), engine)
        self.assertTrue(submit.call_args.args[-1]['audio_url'].endswith('line-0.wav'))

    def test_saved_audio_versions_restore_their_track_and_timings(self):
        from server.media import ffmpeg
        from server.studio import key, ref

        tracks = []
        for frequency in (440, 680, 900):
            recording = self.media.temporary('.wav')
            ffmpeg(['-f', 'lavfi', '-i', f'sine=frequency={frequency}:duration=3', recording])
            tracks.append(key(self.media.save('owner', recording)))
        old_track, new_track, ambience = tracks
        project_id = self.project['id']
        scene_id, other_scene = [shot['id'] for shot in self.scenes]
        self.app.state.vault.save('owner', {'falKey': 'fixture'})

        def prepare(w):
            shot = w['projects'][0]['scenes'][0]
            shot['keys']['first'].update(image=self.still, chosen=True)
            shot['dialogue'] = dict(status='ready', language='ru', edited=True, cues=[
                dict(kind='speech', speaker='on', start=.2, end=1.2, text='Привет', character='София')])
            shot['mix']['ambience']['url'] = ambience
        self.modify(prepare)
        body = dict(kind='voiceover', operation='batch', projectId=project_id, sceneIds=[scene_id],
                    targetLanguage='ru', speechFirst=True, speech=True, ambience=False, replaceVoice=True)
        voice_ids = []
        for track, text, seconds in ((old_track, 'Привет', 1), (new_track, 'Добрый день', 1.3)):
            job_id = self.submit(dict(body, requestId=uid()))['ids'][0]
            job = self.store.claim('audio-version', lane='voice')['value']
            self.assertEqual(job['id'], job_id)
            line = dict(start=.2, end=.2+seconds, duration=seconds, character='София', text=text, original=text,
                        language='ru', emotion='neutral', voice='Russian_BrightHeroine', url=track)
            voice = dict(target='ru', seconds=3, lines=[line], synthesis=job['request']['synthesis'],
                         sourceSignature=job['inputSignature'])
            self.store.finish(job_id, 'audio-version', dict(track=track, voiceover=voice))
            voice_ids.append(job_id)

        path = f'/api/projects/{project_id}/scenes/{scene_id}/audio-version'
        self.assertEqual(self.api.post(path.replace(scene_id, other_scene),
                                       json=dict(jobId=voice_ids[0], previous=new_track)).status_code, 404)
        self.assertEqual(self.api.post(path, json=dict(jobId=voice_ids[0], previous='')).status_code, 409)
        _, current = self.store.scene('owner', project_id, scene_id)
        choice = dict(jobId=voice_ids[0], previous=new_track, revision=current['revision'])
        self.assertEqual(self.api.post(path, json=dict(choice, revision=choice['revision'] - 1)).status_code, 409)
        response = self.api.post(path, json=choice)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['before']['mix']['voice']['url'], new_track)
        self.assertEqual(response.json()['scene']['mix']['voice']['url'], old_track)
        project, shot = self.store.scene('owner', project_id, scene_id)
        self.assertEqual((shot['mix']['voice']['url'], shot['mix']['ambience']['url']), (old_track, ambience))
        self.assertEqual(shot['voiceover']['lines'][0]['text'], 'Привет')
        self.assertIsNotNone(self.store.job(voice_ids[1])['value']['output'])
        self.assertEqual(self.api.get(path.replace('audio-version', 'audio?basis=result&group=scene')).status_code, 200)
        video = dict(kind='video', operation='single', projectId=project['id'], sceneIds=[scene_id],
                     inputMode='voice', model='fal-ai/kling-video/v1/pro/ai-avatar', resolution='1080p')
        receipt = self.submit(dict(video, requestId=uid()))
        request = self.store.job(receipt['ids'][0])['value']['request']
        self.assertEqual(request['speechAudio']['audio'], ref(old_track))

        delete = '/api/v1/actions/delete_audio_version'
        remove = dict(projectId=project_id, sceneId=scene_id, revision=shot['revision'],
                      jobId=voice_ids[1], previous=old_track)
        invalid = self.api.post(delete, json=dict(remove, previous=new_track))
        self.assertEqual(invalid.status_code, 409)
        self.assertEqual(self.api.post(delete, json=remove).status_code, 200)
        _, shot = self.store.scene('owner', project_id, scene_id)
        self.assertEqual(shot['mix']['voice']['url'], old_track)
        missing = self.api.get('/api/v1/jobs/' + voice_ids[1]).json()
        self.assertTrue(missing['audioVersionDeletedAt'])
        self.assertNotIn('output', missing)
        self.assertEqual(self.api.post(path, json=dict(jobId=voice_ids[1], previous=old_track)).status_code, 404)

        removed = self.api.post(delete, json=dict(remove, jobId=voice_ids[0], revision=shot['revision']))
        self.assertEqual(removed.status_code, 200, removed.text)
        _, shot = self.store.scene('owner', project_id, scene_id)
        self.assertEqual((shot['mix']['voice']['url'], shot['mix']['ambience']['url']), ('', ambience))
        self.assertNotIn('voiceover', shot)
        self.assertEqual(self.api.get('/api/v1/media/' + ref(old_track)['assetId']).status_code, 200)

    def test_soundtrack_batch_replaces_generated_noise_and_also_covers_silent_takes(self):
        from server.media import ffmpeg, inspect

        def prepare(workspace):
            for shot, has_audio in zip(workspace['projects'][0]['scenes'], (True, False)):
                take = dict(id=uid(), url='/media/s1-a.mp4', poster=self.still, model='viduq3-turbo',
                            start=0, duration=3, hasAudio=has_audio)
                shot.pop('source')
                shot.update(script='Открытая терраса', takes=[take], takeId=take['id'],
                            dialogue=dict(status='no_speech', edited=True, language='ru', cues=[]))

        self.modify(prepare)
        self.app.state.vault.save('owner', {'falKey': 'fixture'})
        body = dict(kind='voiceover', operation='batch', projectId=self.project['id'])
        plan = self.api.post('/api/plan', json=body).json()
        self.assertEqual([r['stage'] for r in plan['rows'] if not r['reason']], ['ambience', 'ambience'])
        receipt = self.submit(dict(body, requestId=uid(), planToken=plan['token']))
        wave = self.media.temporary('.wav')
        ffmpeg(['-f', 'lavfi', '-i', 'sine=duration=0.8', wave])
        sound = self.media.save('owner', wave, metadata=inspect(wave))
        for identifier in receipt['ids']:
            self.assertEqual(self.store.claim('ambient')['id'], identifier)
            self.store.finish(identifier, 'ambient', dict(sound=dict(media=sound, durationMs=800)))
        shots = self.store.workspace('owner')['workspace']['projects'][0]['scenes']
        self.assertEqual([s.get('muteTake', False) for s in shots], [True, False])
        self.assertEqual([s['mix']['ambience']['url'] for s in shots], ['srv:' + sound['assetId']] * 2)

    def test_soundtrack_batch_runs_stages_in_order_and_places_sync_in_the_montage(self):
        from array import array
        from shutil import copyfile
        from server.media import ffmpeg, inspect
        from server.providers import AMBIENCE_MODEL, AMBIENCE_PROMPT_LIMIT, Providers
        from server.studio import key, ref
        from server.voice_sync import ENDPOINT, generate_sync
        from server.voiceover import render_voice
        from server.worker import Context, Worker

        project_id = self.project['id']
        first, second = [s['id'] for s in self.scenes]
        video = self.media.temporary('.mp4')
        ffmpeg(['-f', 'lavfi', '-i', 'testsrc2=size=108x192:rate=24:duration=3', '-c:v', 'libx264', video])
        source = key(self.media.save('owner', video))
        tone = self.media.temporary('.wav')
        ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=440:duration=0.45', tone])
        recording = key(self.media.save('owner', tone))
        lines = [dict(text='Привет', original='Привет', language='ru', character=character, voice='Russian_ReliableMan',
                      emotion='neutral', start=start, end=start + .55, duration=.45, url=recording)
                 for character, start in [('narrator', .05), ('speaker', 1)]]
        track = render_voice(self.media, 'owner', lines, 3, lambda: None)

        def prepare(workspace):
            shot, later = workspace['projects'][0]['scenes']
            shot['source'] = dict(url=source, poster=self.still, duration=3, start=0)
            shot['script'] = 'Столик на веранде. Звенит посуда. ' * 30
            later.pop('source')
            later['script'] = 'Официант говорит: «Ваш заказ».'
            later['keys']['first'].update(image=self.still, chosen=True)

        self.modify(prepare)
        vault = self.app.state.vault
        vault.save('owner', {'falKey': 'fixture', 'viduKey': 'fixture'})
        engine = Providers(self.store, self.media, vault)
        worker = Worker(self.store, self.media, engine, vault)
        body = dict(kind='voiceover', operation='batch', projectId=project_id, targetLanguage='original',
                    ambience=True, lipSync=True)
        plan = self.api.post('/api/plan', json=body).json()
        self.assertEqual(plan['count'], 5)
        self.assertEqual([(r['sceneId'], r['reason'], r['afterVoice']) for r in plan['rows'] if r['stage'] == 'sync'],
                         [(first, '', True), (second, 'Нужно готовое видео', False)])
        self.assertEqual(self.api.post('/api/submit', json=dict(body, requestId=uid(), planToken='outdated')).status_code, 409)
        request = dict(body, requestId=uid(), planToken=plan['token'])
        receipt = self.submit(request)
        self.assertEqual(self.submit(request), receipt)
        voice_id, bed_id, sync_id, next_voice, next_bed = receipt['ids']
        self.assertEqual(self.store.job(next_voice)['value']['dependsOn'], [voice_id])
        self.assertEqual(self.store.job(sync_id)['value']['dependsOn'], [voice_id])
        self.assertEqual(self.store.job(sync_id)['value']['phase'], 'waiting_voice')

        video_job = self.submit(dict(kind='video', operation='single', projectId=project_id, sceneIds=[second],
                                     model='viduq3-turbo', useAudioReference=False, requestId=uid()))['ids'][0]
        self.assertEqual(self.store.claim('voice', images=False, lane='voice')['id'], voice_id)
        self.assertEqual(self.store.claim('normal', images=False, lane='general')['id'], video_job)
        for job_id in (bed_id, next_bed):
            bed = self.store.claim('sound', images=False, lane='sound')
            self.assertEqual(bed['id'], job_id)
            self.assertEqual(bed['value']['request']['model'], AMBIENCE_MODEL)
            prompt = engine.audio_body(bed['value']['request'], 'fal')['text']
            self.assertLessEqual(len(prompt), AMBIENCE_PROMPT_LIMIT)
            if job_id == bed_id:
                self.assertIn('Звенит посуда', prompt)
            self.store.finish(job_id, 'sound', dict(sound=dict(media=ref(recording), durationMs=450)))
        self.assertIsNone(self.store.claim('sound', images=False, lane='sound'))
        self.store.finish(voice_id, 'voice', dict(track=track, voiceover=dict(target='original', lines=lines, seconds=3)))
        sync = self.store.claim('sound', images=False, lane='sound')
        self.assertEqual(sync['id'], sync_id)
        self.assertEqual(self.store.claim('cast', images=False, lane='voice')['id'], next_voice)

        def rms_peak(path, at):
            data = ffmpeg(['-ss', at, '-i', path, '-t', .1, '-map', '0:a:0', '-ac', '1', '-f', 's16le', 'pipe:1'])
            return max(map(abs, array('h', data)), default=0)

        def upload(_, path, mime):
            if mime == 'audio/wav':
                self.assertEqual(rms_peak(path, .2), 0)
                self.assertGreater(rms_peak(path, 1.1), 1000)
            return 'https://fixture.invalid/' + path.suffix[1:]

        def returned_video(*_):
            output = self.media.temporary('.mp4')
            copyfile(self.media.path('owner', ref(source)), output)
            return output

        with patch.object(engine, 'fal_upload', side_effect=upload), patch.object(self.media, 'download', side_effect=returned_video), \
                patch('server.voice_sync.fal_step', return_value={'video': {'url': 'https://fixture.invalid/result.mp4'}}) as provider:
            result = generate_sync(sync, Context(worker, sync), engine)
        self.assertEqual(provider.call_args.args[4], ENDPOINT)
        self.store.finish(sync_id, 'sound', result)
        project, shot = self.store.scene('owner', project_id, first)
        self.assertEqual(shot['takeId'], sync_id)
        self.assertEqual(shot['takes'][0]['syncedVoice'], track)
        self.assertEqual(shot['mix']['ambience']['url'], recording)
        self.assertGreater(rms_peak(self.media.preview_audio('owner', project, shot, 'result', None), .2), 1000)
        self.assertTrue(inspect(self.media.path('owner', ref(shot['takes'][0]['url'])))['hasAudio'])
        rerun = self.api.post('/api/plan', json=dict(body, sceneIds=[first])).json()
        self.assertEqual(rerun['count'], 0)

    def test_stop_many_jobs_commits_before_requesting_provider_cancellation(self):
        from httpx import Response

        self.app.state.vault.save('owner', {'falKey': 'fixture', 'openaiKey': 'fixture'})
        scene_id = self.scenes[0]['id']
        voice, ambience, sync = self.submit(dict(kind='voiceover', operation='batch', projectId=self.project['id'],
                                                 sceneIds=[scene_id], requestId=uid()))['ids']
        self.assertEqual(self.store.claim('voice', lane='voice')['id'], voice)
        self.store.patch_job(voice, dict(submissionAttempted=True, submissionState='accepted', providerTaskId='remote-voice',
                                          falResponsePath='/openrouter/router/requests/remote-voice'))
        complete, waiting = self.submit(self.batch('image') | {'requestId': uid()})['ids'][:2]
        self.store.patch_job(complete, dict(status='done'))
        invalid = self.api.post('/api/jobs/stop', json={'jobIds': [voice, {}]})
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(self.store.job(voice)['state'], 'running')

        def cancel(method, url, **_):
            self.assertEqual(method, 'PUT')
            self.assertEqual(url, 'https://queue.fal.run/openrouter/router/requests/remote-voice/cancel')
            self.assertEqual([self.store.job(identifier)['state'] for identifier in (voice, ambience, sync)], ['cancelled'] * 3)
            self.assertEqual(self.store.job(voice)['value']['providerCancel'], 'pending')
            return Response(200, json={'status': 'OK'})

        body = {'jobIds': [voice, ambience, sync, complete, voice, uid()]}
        with patch('server.providers.Providers.request', side_effect=cancel) as remote:
            response = self.api.post('/api/jobs/stop', json=body)
            self.assertEqual(response.json(), {'count': 3})
            self.assertEqual(self.api.post('/api/jobs/stop', json=body).json(), {'count': 0})
            remote.assert_called_once()
        stopped = self.api.get('/api/jobs/' + voice).json()
        self.assertEqual(stopped['providerCancel'], 'confirmed')
        self.assertEqual(stopped['providerTaskId'], 'remote-voice')
        self.assertFalse(stopped['blocksGeneration'])
        self.assertEqual(self.api.post('/api/jobs/' + voice + '/resume', json={}).status_code, 409)
        self.assertEqual(self.store.job(complete)['state'], 'done')
        self.assertEqual(self.store.job(waiting)['state'], 'queued')

    def test_stop_many_jobs_keeps_recovery_when_provider_is_still_processing(self):
        from httpx import Response

        self.app.state.vault.save('owner', {'falKey': 'fixture'})
        voice, ambience = self.submit(dict(kind='voiceover', operation='batch', projectId=self.project['id'],
                                           sceneIds=[self.scenes[0]['id']], lipSync=False, requestId=uid()))['ids']
        self.store.patch_job(voice, dict(status='running', submissionAttempted=True, submissionState='attempted', stepRequestId=uid()))
        self.store.patch_job(ambience, dict(status='running', submissionAttempted=True, submissionState='accepted',
                                             providerTaskId='remote-ambience'))
        with patch('server.providers.Providers.request', return_value=Response(202, json={'status': 'CANCELLATION_REQUESTED'})) as remote:
            self.assertEqual(self.api.post('/api/jobs/stop', json={'jobIds': [voice, ambience]}).json(), {'count': 2})
            self.assertEqual(remote.call_args.args[:2], ('PUT', 'https://queue.fal.run/elevenlabs/sound-effects/requests/remote-ambience/cancel'))
            remote.assert_called_once()
        results = [self.api.get('/api/jobs/' + identifier).json() for identifier in (voice, ambience)]
        self.assertEqual([job['recovery'] for job in results], ['lookup', 'resume'])
        self.assertEqual([job.get('providerCancel') for job in results], [None, 'requested'])
        self.assertTrue(all(job['blocksGeneration'] for job in results))
        resumed = self.api.post('/api/jobs/' + ambience + '/resume', json={}).json()
        self.assertEqual(resumed['status'], 'queued')
        self.assertEqual(resumed['providerTaskId'], 'remote-ambience')
        self.assertNotIn('providerCancel', resumed)

    def test_stopped_runware_video_releases_the_scene_only_after_its_result_is_confirmed(self):
        from httpx import Response
        from server.providers import RUNWARE, Providers
        from server.worker import Worker

        vault = self.app.state.vault
        vault.save('owner', {'runwareKey': 'fixture'})
        provider = Providers(self.store, self.media, vault)
        worker = Worker(self.store, self.media, provider, vault)

        def prepare(workspace):
            project = workspace['projects'][0]
            project.update(workMode='photo-audio-prompt', aspectRatio='9:16')
            shot = project['scenes'][0]
            take = dict(shot['source'], id='selected', model='fixture')
            shot.update(takes=[take], takeId=take['id'])
            shot['keys']['first'].update(image=self.still, chosen=True)

        self.modify(prepare)
        scene_id = self.scenes[0]['id']
        body = self.batch('video') | dict(operation='single', model='alibaba:wan@3.0-refs',
                                         resolution='720p', sceneIds=[scene_id])
        identifier, = self.submit(body | dict(requestId=uid()))['ids']
        self.assertEqual(self.store.claim('stopped-video', lane='generation')['id'], identifier)
        remote = uid()
        self.store.patch_job(identifier, {'submissionAttempted': True, 'submissionState': 'attempted',
                                          'runwareTaskUUID': remote}, 'stopped-video')
        self.assertEqual(self.api.post('/api/jobs/stop', json={'jobIds': [identifier]}).json(), {'count': 1})
        self.assertEqual(self.plan(body)['rows'][0]['blockingJobId'], identifier)

        result_url = 'https://example.org/finished.mp4'
        replies = [
            Response(200, json={'data': [dict(taskType='videoInference', taskUUID=uid(), status='success', videoURL=result_url)],
                                'errors': [dict(taskType='getResponse', taskUUID=remote, code='taskNotFound', status='error')]}),
            Response(200, json={'data': [dict(taskType='videoInference', taskUUID=remote, status='processing')]}),
            Response(200, json={'data': [dict(taskType='videoInference', taskUUID=remote, status='success',
                                              videoURL=result_url, cost=.1509)]}),
        ]
        with patch.object(provider, 'request', side_effect=replies) as requests, patch.object(provider, 'download_result') as download:
            self.assertTrue(worker.check_stopped_runware())
            self.assertEqual(self.plan(body)['rows'][0]['blockingJobId'], identifier)
            self.assertFalse(worker.check_stopped_runware())
            self.store.patch_job(identifier, {'stopCheckedAt': 0})
            self.assertTrue(worker.check_stopped_runware())
            self.assertEqual(self.plan(body)['rows'][0]['blockingJobId'], identifier)
            self.assertEqual(self.store.job(identifier)['value']['submissionState'], 'accepted')
            self.store.patch_job(identifier, {'stopCheckedAt': 0})
            self.assertTrue(worker.check_stopped_runware())
            self.assertFalse(worker.check_stopped_runware())
            download.assert_not_called()
        self.assertEqual([call.args for call in requests.call_args_list], [('POST', RUNWARE)] * 3)
        self.assertEqual([call.kwargs['json'] for call in requests.call_args_list],
                         [[dict(taskType='getResponse', taskUUID=remote)]] * 3)
        job = self.api.get('/api/v1/jobs/' + identifier).json()
        self.assertEqual((job['status'], job['submissionState'], job['actualCost']), ('cancelled', 'completed', .1509))
        self.assertFalse(job['blocksGeneration'])
        self.assertEqual(self.store.job(identifier)['value']['outputUrl'], result_url)
        self.assertEqual(self.plan(body)['count'], 1)
        self.assertEqual(self.store.scene('owner', self.project['id'], scene_id)[1]['takeId'], 'selected')

    def test_stopped_runware_video_check_keeps_a_newer_decision_to_close_the_submission(self):
        identifier = self.submit(self.batch('video') | dict(requestId=uid()))['ids'][0]
        self.store.patch_job(identifier, {'status': 'cancelled', 'provider': 'runware', 'submissionAttempted': True,
                                           'submissionState': 'attempted', 'runwareTaskUUID': uid()})
        claimed = self.store.claim_stopped_runware_video()
        self.assertEqual(claimed['id'], identifier)
        self.api.post('/api/jobs/' + identifier + '/release', json={'confirm': True}).raise_for_status()
        self.store.save_stopped_runware_status(claimed, {'submissionState': 'completed',
                                                        'outputUrl': 'https://example.org/too-late.mp4'})
        job = self.store.job(identifier)['value']
        self.assertEqual(job['submissionState'], 'abandoned')
        self.assertNotIn('outputUrl', job)

    def test_soundtrack_retry_requeues_only_selected_failed_jobs_with_fresh_request_ids(self):
        self.app.state.vault.save('owner', {'falKey': 'fixture'})
        first, second = (shot['id'] for shot in self.scenes)
        batch = dict(kind='voiceover', operation='batch', projectId=self.project['id'], targetLanguage='ja')
        all_jobs = [self.store.job(identifier)['value'] for identifier in self.submit(dict(batch, requestId=uid()))['ids']]
        by_scene = {(job['sceneId'], job['kind']): job for job in all_jobs}
        voice, ambience = (by_scene[first, kind]['id'] for kind in ('voiceover', 'audio'))
        other = by_scene[second, 'audio']['id']
        sync = by_scene[first, 'video']['id']
        self.store.patch_job(sync, dict(status='done', progress='Нужна готовая озвучка в микшере.'))
        rejected = dict(status='error', phase='failed', submissionState='rejected', submissionAttempted=True,
                        error='Exhausted balance.', stepRequestId=uid())
        states = dict(voicePlans=[[]], voiceLines=[], voiceRetry=None)
        self.store.patch_job(voice, rejected | states)
        self.store.patch_job(ambience, rejected)
        self.store.patch_job(other, rejected)

        body = dict(kind='audio-retry', projectId=self.project['id'], sceneId=first, requestId=uid())
        for invalid in ([voice, other], [voice, sync], [voice, voice]):
            response = self.api.post('/api/submit', json=dict(body, jobIds=invalid))
            self.assertIn(response.status_code, (400, 409))
        self.assertEqual(len(self.store.workspace('owner')['workspace']['jobs']), len(all_jobs))

        body['jobIds'] = [voice, ambience]
        preview = self.api.post('/api/v1/jobs/plan', json={key: value for key, value in body.items() if key != 'requestId'})
        self.assertEqual(preview.status_code, 200, preview.text)
        body['planToken'] = preview.json()['token']
        response = self.api.post('/api/v1/jobs', json=body)
        self.assertEqual(response.status_code, 202, response.text)
        receipt = response.json()
        self.assertEqual(self.api.post('/api/v1/jobs', json=body).json(), receipt)
        self.assertEqual(receipt['count'], 2)
        self.assertEqual(len(self.store.workspace('owner')['workspace']['jobs']), len(all_jobs) + 2)
        for identifier, original in zip(receipt['ids'], body['jobIds']):
            retry = self.store.job(identifier)['value']
            previous = self.store.job(original)['value']
            self.assertNotEqual(identifier, original)
            self.assertEqual(retry['retryOf'], original)
            self.assertEqual(retry['status'], 'queued')
            self.assertEqual(retry['request'], previous['request'])
            self.assertEqual(retry['spec'], previous['spec'])
            self.assertEqual(previous['status'], 'error')
            self.assertFalse(any(key in retry for key in ('error', 'stepRequestId', 'providerTaskId', 'submissionAttempted')))
        retry_voice = self.store.job(receipt['ids'][0])['value']
        self.assertEqual(retry_voice['request']['target'], 'ja')
        self.assertEqual({key: retry_voice[key] for key in states}, states)
        self.assertEqual(self.store.job(sync)['state'], 'done')
        self.assertEqual(self.store.job(other)['state'], 'error')
        self.assertEqual(self.api.post('/api/submit', json=dict(body, requestId=uid())).status_code, 409)

    def test_soundtrack_retry_keeps_completed_audio_and_rejects_unconfirmed_or_changed_inputs(self):
        self.app.state.vault.save('owner', {'falKey': 'fixture'})
        scene_id = self.scenes[0]['id']
        voice, ambience = self.submit(dict(kind='voiceover', operation='batch', projectId=self.project['id'],
                                           sceneIds=[scene_id], lipSync=False, requestId=uid()))['ids']
        self.store.patch_job(voice, dict(status='done'))
        self.store.patch_job(ambience, dict(status='error', submissionAttempted=True, submissionState='uncertain'))
        body = dict(kind='audio-retry', projectId=self.project['id'], sceneId=scene_id, requestId=uid(), jobIds=[ambience])
        self.assertEqual(self.api.post('/api/submit', json=body).status_code, 409)
        self.store.patch_job(ambience, dict(submissionState='rejected'))
        self.modify(lambda w: w['projects'][0]['scenes'][0].update(audioReset=1))
        self.assertEqual(self.api.post('/api/submit', json=body).status_code, 409)
        self.modify(lambda w: w['projects'][0]['scenes'][0].update(audioReset=0))
        self.assertEqual(self.api.post('/api/submit', json=dict(body, jobIds=[ambience, voice])).status_code, 409)
        receipt = self.submit(body)
        self.assertEqual(receipt['count'], 1)
        self.assertEqual(self.store.job(receipt['ids'][0])['value']['kind'], 'audio')
        self.assertEqual(self.store.job(voice)['state'], 'done')

    def test_soundtrack_retry_can_switch_minimax_provider_without_losing_the_checkpoints(self):
        from server.voice_catalog import RUNWARE_SPEECH_MODEL, SPEECH_MODEL

        project_id = self.project['id']
        scene_id = self.scenes[0]['id']

        def prepare(workspace):
            project = workspace['projects'][0]
            project.update(mode='create', workMode='photo-audio-prompt')
            project['scenes'][0]['script'] = 'Лида — Идём.'

        self.modify(prepare)
        self.app.state.vault.save('owner', {'falKey': 'fixture', 'runwareKey': 'fixture'})
        body = dict(kind='voiceover', operation='batch', speechFirst=True, timelineAudio=True,
                    projectId=project_id, speech=True, ambience=False, music=False)
        missing_match = self.api.post('/api/v1/jobs/plan', json=dict(body, speechProvider='fal', speechModel=RUNWARE_SPEECH_MODEL))
        self.assertEqual(missing_match.status_code, 400)
        initial = self.submit(dict(body, speechProvider='fal', speechModel=SPEECH_MODEL, requestId=uid()))['ids'][0]
        plan = [[{'text': 'Идём.', 'character': 'Лида', 'voice': 'Russian_BrightHeroine', 'emotion': 'neutral', 'language': 'ru'}]]
        recorded = {'0': [[scene_id, dict(plan[0][0], url='srv:recording', duration=.8)]]}
        self.store.patch_job(initial, dict(status='error', phase='failed', submissionState='rejected',
                                           submissionAttempted=True, timelinePlan_0=plan, timelineSpeech=recorded))
        retry = dict(kind='audio-retry', projectId=project_id, sceneId=scene_id, jobIds=[initial],
                     speechProvider='runware', requestId=uid())
        response = self.api.post('/api/v1/jobs', json=retry).raise_for_status().json()
        job = self.store.job(response['ids'][0])['value']
        self.assertEqual(job['provider'], 'runware')
        self.assertEqual(job['retryOf'], initial)
        self.assertEqual(job['request']['children'][0]['request']['synthesis']['model'], RUNWARE_SPEECH_MODEL)
        self.assertEqual(job['timelinePlan_0'], plan)
        self.assertEqual(job['timelineSpeech'], recorded)
        self.assertFalse(job.get('submissionAttempted'))

    def test_soundtrack_batch_skips_sync_without_a_completed_voice_track(self):
        from server.providers import Providers
        from server.voice_sync import generate_sync
        from server.worker import Context, Worker

        scene_id = self.scenes[0]['id']
        vault = self.app.state.vault
        vault.save('owner', {'falKey': 'fixture'})
        engine = Providers(self.store, self.media, vault)
        worker = Worker(self.store, self.media, engine, vault)
        body = dict(kind='voiceover', operation='batch', projectId=self.project['id'], sceneIds=[scene_id],
                    ambience=False)
        voice, sync = self.submit(dict(body, requestId=uid()))['ids']
        self.assertEqual(self.store.claim('voice', lane='voice')['id'], voice)
        self.store.finish(voice, 'voice', dict(silent=True))
        row = self.store.claim('sound', lane='sound')
        self.assertEqual(row['id'], sync)
        with patch('server.voice_sync.fal_step') as provider:
            result = generate_sync(row, Context(worker, row), engine)
        provider.assert_not_called()
        self.store.finish(sync, 'sound', result)
        self.assertEqual(self.store.job(sync)['value']['phase'], 'skipped')
        self.assertIn('Нет реплик в кадре', self.store.job(sync)['value']['progress'])
        self.assertEqual(self.api.post('/api/plan', json=body).json()['count'], 0)

    def test_voice_sync_saves_new_take_and_uses_timed_voice_in_preview_and_export(self):
        from array import array
        from shutil import copyfile
        from server.media import ffmpeg, inspect
        from server.providers import Providers
        from server.studio import key, ref
        from server.voice_sync import ENDPOINT, generate_sync
        from server.worker import Context, Worker

        def peak(path, at):
            pcm = ffmpeg(['-ss', at, '-i', path, '-t', .15, '-map', '0:a:0', '-ac', '1', '-f', 's16le', 'pipe:1'])
            return max(map(abs, array('h', pcm)), default=0)

        source = self.media.temporary('.mp4')
        ffmpeg(['-f', 'lavfi', '-i', 'testsrc2=size=108x192:rate=24:duration=4',
                '-f', 'lavfi', '-i', 'sine=frequency=880:duration=4', '-c:v', 'libx264', '-c:a', 'aac', source])
        original = dict(id=uid(), url=key(self.media.save('owner', source)), poster=self.still,
                        model='viduq3-turbo', start=0, duration=4, version=1, hasAudio=True)
        recording = self.media.temporary('.wav')
        ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=440:duration=0.8', '-af', 'apad', '-t', 4, recording])
        track = key(self.media.save('owner', recording))
        line = dict(text='Здравствуйте', original='Здравствуйте', language='ru', character='speaker', voice='Russian_ReliableMan',
                    emotion='neutral', start=0, end=4, duration=.8, url=track)
        project_id, scene_id = self.project['id'], self.scenes[0]['id']

        def prepare(workspace):
            project = workspace['projects'][0]
            project['scenes'] = project['scenes'][:1]
            shot = project['scenes'][0]
            shot.pop('source', None)
            shot.update(takes=[original], takeId=original['id'], muteTake=False,
                        voiceover=dict(target='original', track=track, seconds=4, lines=[line]))
            shot['mix']['voice']['url'] = track

        self.modify(prepare)
        vault = self.app.state.vault
        vault.save('owner', {'falKey': 'fixture'})
        engine = Providers(self.store, self.media, vault)
        worker = Worker(self.store, self.media, engine, vault)
        body = dict(kind='video', operation='voiceover-sync', projectId=project_id, sceneId=scene_id,
                    takeId=original['id'], track=track, delayMs=1500, requestId=uid())
        self.assertEqual(self.api.post('/api/submit', json=dict(body, delayMs=3500)).status_code, 409)
        self.assertEqual(self.api.post('/api/submit', json=dict(body, takeId=uid())).status_code, 409)
        receipt = self.submit(body)
        self.assertEqual(self.submit(body), receipt)
        self.assertEqual(self.api.post('/api/submit', json=dict(body, requestId=uid())).status_code, 409)
        row = self.store.claim('voice-sync')
        payload = {}

        def upload(_, path, mime):
            if mime == 'video/mp4':
                self.assertFalse(inspect(path)['hasAudio'])
            else:
                self.assertEqual(mime, 'audio/wav')
                self.assertEqual(peak(path, 0), 0)
                self.assertGreater(peak(path, 1.6), 1000)
            return 'https://fixture.invalid/' + path.suffix[1:]

        def sync_call(_, __, ___, ____, endpoint, request):
            self.assertEqual(endpoint, ENDPOINT)
            payload.update(request)
            return dict(video=dict(url='https://fixture.invalid/output.mp4'))

        def download(*_):
            # Even if the provider includes an audio stream, use the approved voice.
            path = self.media.temporary('.mp4')
            copyfile(self.media.path('owner', ref(original['url'])), path)
            return path

        with patch.object(engine, 'fal_upload', side_effect=upload), patch.object(self.media, 'download', side_effect=download), \
                patch('server.voice_sync.fal_step', side_effect=sync_call):
            result = generate_sync(row, Context(worker, row), engine)
        self.assertEqual(payload, dict(video_url='https://fixture.invalid/mp4', audio_url='https://fixture.invalid/wav', sync_mode='silence'))
        self.store.finish(row['id'], 'voice-sync', result)
        project, shot = self.store.scene('owner', project_id, scene_id)
        synced = shot['takes'][-1]
        synced_voice = result['syncVoice']['track']
        self.assertEqual(shot['takeId'], synced['id'])
        self.assertNotIn('previewTakeId', shot)
        self.assertEqual((synced['version'], synced['parentTakeId'], synced['syncedVoice']), (2, original['id'], synced_voice))
        self.assertNotEqual(synced_voice, track)
        self.assertEqual(shot['mix']['voice']['url'], synced_voice)
        self.assertEqual(shot['voiceover']['lines'][0]['start'], 1.5)
        voice_version, = [job for job in self.store.workspace('owner')['workspace']['jobs'] if job['kind'] == 'voiceover']
        self.assertEqual(voice_version['output'], synced_voice)
        self.assertEqual(voice_version['recording'], shot['voiceover'])
        for path in (self.media.path('owner', ref(synced['url'])), self.media.path('owner', ref(synced_voice)),
                     self.media.preview_film('owner', project, shot)):
            self.assertLess(peak(path, 0), 300)
            self.assertGreater(peak(path, 1.6), 1000)

        args, filters = self.media.mix_audio('owner', shot, synced, {}, 4)
        self.assertEqual(args.count('-i'), 1)
        shot['mix']['voice']['muted'] = True
        self.assertEqual(self.media.mix_audio('owner', shot, synced, {}, 4)[0], [])
        shot['mix']['voice']['muted'] = False
        exported, info = self.media.render('owner', project)
        self.assertEqual(info['durationMs'], 4000)
        self.assertLess(peak(exported, 0), 300)
        self.assertGreater(peak(exported, 1.6), 1000)

        shot.update(audioReset=1, muteTake=False)
        shot['mix']['voice']['muted'] = True
        self.assertEqual(shot['takeId'], synced['id'])
        for path in (self.media.preview_audio('owner', project, shot, 'result', None),
                     self.media.render('owner', project)[0]):
            self.assertGreater(peak(path, 0), 1000)
        self.assertEqual(shot['mix']['voice']['url'], synced_voice)

    def test_soundtrack_batch_fits_generated_picture_to_recorded_speakers_and_checks_lip_edits(self):
        from array import array
        from shutil import copyfile
        from server.media import ffmpeg, inspect
        from server.providers import Providers
        from server.studio import key, ref
        from server.voice_picture import VISION
        from server.voice_sync import ENDPOINT, generate_sync, lip_edit_visible
        from server.voiceover import generate_voice
        from server.worker import Context, Worker

        base = self.media.temporary('.mp4')
        ffmpeg(['-f', 'lavfi', '-i', 'testsrc2=size=144x256:rate=24:duration=4', '-c:v', 'libx264', base])
        take = dict(id=uid(), url=key(self.media.save('owner', base)), poster=self.still,
                    start=0, duration=4, model='viduq3-turbo', hasAudio=False)
        recording = self.media.temporary('.mp3')
        ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=440:duration=0.5', recording])
        project_id, scene_id = self.project['id'], self.scenes[0]['id']

        def prepare(workspace):
            project = workspace['projects'][0]
            shot = project['scenes'][0]
            project['scenes'] = [shot]
            shot.pop('source')
            shot.update(takes=[take], takeId=take['id'], dialogue=dict(status='ready', language='ru', edited=True, cues=[
                dict(start=.05, end=.7, text='Привет!', kind='speech', speaker='on', character='София'),
                dict(start=.8, end=1.5, text='Здравствуй!', kind='speech', speaker='on', character='Алёна'),
            ]))

        self.modify(prepare)
        vault = self.app.state.vault
        vault.save('owner', {'falKey': 'fixture'})
        engine = Providers(self.store, self.media, vault)
        worker = Worker(self.store, self.media, engine, vault)
        body = dict(kind='voiceover', operation='batch', projectId=project_id, targetLanguage='ru', ambience=False)
        plan = self.api.post('/api/plan', json=body).json()
        voice_id, sync_id = self.submit(dict(body, requestId=uid(), planToken=plan['token']))['ids']
        row = self.store.claim('voice', lane='voice')
        calls = []

        def voice_provider(_, __, ___, ____, endpoint, payload):
            calls.append(endpoint)
            if endpoint == 'openrouter/router':
                return dict(output=json.dumps(dict(lines=[dict(index=i, language='ru', voice='Russian_BrightHeroine') for i in range(2)])))
            if endpoint == VISION:
                self.assertTrue(all(image.startswith('data:image/jpeg;base64,') for image in payload['image_urls']))
                return dict(output=json.dumps(dict(lines=[dict(index=0, tracks=[1]), dict(index=1, tracks=[2])])))
            return dict(audio=dict(url='https://fixture.invalid/voice.mp3'))

        def download_voice(*_):
            path = self.media.temporary('.mp3')
            copyfile(recording, path)
            return path

        faces = [dict(box=[.15, .3, .45, .7], point=[42/144, 120/256], mouth=[.21, .52, .38, .68]),
                 dict(box=[.55, .3, .85, .7], point=[102/144, 120/256], mouth=[.61, .52, .79, .68])]
        tracks = [[dict(face, frame=start + k) for k in (0, 6, 12, 17)] for start, face in zip((24, 60), faces)]
        paths = {face['frame']: self.media.path('owner', ref(self.still)) for track in tracks for face in track}
        with patch('server.speaker_coverage.face_tracks', return_value=(tracks, paths)), \
                patch('server.voiceover.fal_step', side_effect=voice_provider), patch.object(self.media, 'download', side_effect=download_voice):
            voice = generate_voice(row, Context(worker, row), engine)
        self.assertEqual((calls[0], calls[-1]), ('openrouter/router', VISION))
        self.assertEqual(len(calls), 4)
        self.assertEqual(voice['voiceover']['seconds'], 4)
        self.assertEqual([line['start'] for line in voice['voiceover']['lines']], [1, 2.5])
        length = voice['voiceover']['lines'][0]['end'] - 1
        self.assertAlmostEqual(length, voice['voiceover']['lines'][0]['duration'], delta=1/24)
        self.store.finish(voice_id, 'voice', voice)
        _, shot = self.store.scene('owner', project_id, scene_id)
        self.assertEqual(shot['takeId'], take['id'])
        self.assertFalse(shot['mix']['voice']['url'])
        sync = self.store.claim('sound', lane='sound')
        self.assertEqual(sync['id'], sync_id)
        uploaded = {}
        targets = []

        def upload(_, path, mime):
            uploaded[mime] = path
            return 'https://fixture.invalid/' + path.name

        def sync_provider(_, __, ___, ____, endpoint, payload):
            self.assertEqual(endpoint, ENDPOINT)
            target = payload['options']['active_speaker_detection']
            targets.append(target)
            self.assertAlmostEqual(inspect(uploaded['video/mp4'])['durationMs'], length * 1000, delta=2)
            return dict(video=dict(url='https://fixture.invalid/edited.mp4'))

        def unchanged_video(*_):
            path = self.media.temporary('.mp4')
            copyfile(uploaded['video/mp4'], path)
            return path

        with patch.object(engine, 'fal_upload', side_effect=upload), patch.object(self.media, 'download', side_effect=unchanged_video), \
                patch('server.voice_sync.fal_step', side_effect=sync_provider):
            with self.assertRaisesRegex(ValueError, 'не изменил область губ') as rejected:
                generate_sync(sync, Context(worker, sync), engine)
        self.assertTrue(self.store.job(sync_id)['value']['providerTerminalError'])
        self.store.patch_job(sync_id, dict(status='error', phase='failed', error=str(rejected.exception)), 'sound')
        _, shot = self.store.scene('owner', project_id, scene_id)
        self.assertEqual(shot['takeId'], take['id'])
        self.assertFalse(shot['mix']['voice']['url'])
        plan = self.api.post('/api/plan', json=body).json()
        self.assertEqual(plan['count'], 1)
        sync_id, = self.submit(dict(body, requestId=uid(), planToken=plan['token']))['ids']
        sync = self.store.claim('sound', lane='sound')
        self.assertEqual(sync['value']['request']['voiceJob'], voice_id)
        targets.clear()

        def download_edit(*_):
            path = self.media.temporary('.mp4')
            source = uploaded['video/mp4']
            self.assertFalse(lip_edit_visible(source, source, [.15, .3, .45, .7], lambda: None))
            x, _ = targets[-1]['coordinates']
            ffmpeg(['-i', source, '-vf', f'drawbox=x={x - 14}:y=140:w=28:h=36:color=white:t=fill', '-c:v', 'libx264', path])
            return path

        with patch.object(engine, 'fal_upload', side_effect=upload), patch.object(self.media, 'download', side_effect=download_edit), \
                patch('server.voice_sync.fal_step', side_effect=sync_provider):
            result = generate_sync(sync, Context(worker, sync), engine)
        self.assertEqual(targets, [dict(frame_number=6, coordinates=[42, 120]), dict(frame_number=6, coordinates=[102, 120])])
        self.store.finish(sync_id, 'sound', result)
        project, shot = self.store.scene('owner', project_id, scene_id)
        self.assertEqual(shot['takeId'], sync_id)
        self.assertTrue(shot['takes'][-1]['syncChecked'])
        self.assertNotEqual(shot['mix']['voice']['url'], voice['track'])
        self.assertEqual(shot['mix']['voice']['url'], result['syncVoice']['track'])
        self.assertEqual(shot['voiceover']['lines'], result['syncVoice']['lines'])

        def peak(path, at):
            pcm = ffmpeg(['-ss', at, '-i', path, '-t', .12, '-map', '0:a:0', '-ac', '1', '-f', 's16le', 'pipe:1'])
            return max(map(abs, array('h', pcm)), default=0)

        # With the matching track, the synced take contributes its voice at the recorded intervals.
        for path in (self.media.preview_audio('owner', project, shot, 'result', None), self.media.render('owner', project)[0]):
            self.assertLess(peak(path, .1), 300)
            self.assertGreater(peak(path, 1.1), 1000)
            self.assertGreater(peak(path, 2.6), 1000)

        # Choosing a different recording replaces the previous synced take's audio.
        shot['mix']['voice']['url'] = shot['voiceover']['track'] = key(self.media.save('owner', recording))
        for path in (self.media.preview_audio('owner', project, shot, 'result', None), self.media.render('owner', project)[0]):
            self.assertGreater(peak(path, .1), 1000)
            self.assertLess(peak(path, 1.1), 300)
        for audio_driven in (False, True):
            take = dict(shot['takes'][-1], audioDriven=audio_driven)
            args, _ = self.media.mix_audio('owner', shot, take, {}, take['duration'], solo='voice')
            self.assertIn(self.media.path('owner', ref(shot['voiceover']['track'])), args)
            self.assertNotIn(self.media.path('owner', ref(take['url'])), args)

    def test_short_speaker_shot_keeps_the_complete_recording_and_exact_frame_count(self):
        from server.media import ffmpeg, inspect
        from server.speaker_coverage import fit_coverage
        from server.voice_sync import conform_speaking_shots, picture_segments

        face = dict(box=[.5, .3, .8, .6], point=[.65, .5], mouth=[.59, .5, .73, .59])
        early, late = [[dict(face, frame=i) for i in frames] for frames in (range(0,33,4), [*range(172,216,4),215])]
        line = dict(character='София', text='Полная реплика', start=5.5, end=8.8, duration=3.24)
        lines = fit_coverage([line], {0:[early,late]}, 9)
        self.assertEqual(lines[0]['pictureFrames'], [172,216])
        self.assertEqual((lines[0]['start'],lines[0]['end']), (5.75,9))
        self.assertEqual(len(picture_segments(lines, 9)), 1)
        with self.assertRaisesRegex(ValueError, 'более длинный план'):
            fit_coverage([dict(line,duration=6.4)], {0:[early,late]}, 9)
        source, result = self.media.temporary('.mp4'), self.media.temporary('.mp4')
        ffmpeg(['-f','lavfi','-i','testsrc2=size=96x96:rate=24:duration=9','-c:v','libx264',source])
        conform_speaking_shots(source,lines,9,result,lambda:None)
        self.assertEqual(inspect(result)['durationMs'], 9000)
        pixels = ffmpeg(['-i',result,'-vf','scale=16:16','-pix_fmt','gray','-f','rawvideo','pipe:1'])
        self.assertEqual(len(pixels),216*256)
        self.assertGreater(len({pixels[i*256:(i+1)*256] for i in range(138,216)}), 60)

    def test_sync_review_preserves_recording_and_checks_corrected_lag(self):
        from server.media import ffmpeg, inspect
        from server.voice_review import review_timing
        clip = self.media.temporary('.mp4')
        ffmpeg(['-f','lavfi','-i','testsrc2=size=96x96:rate=24:duration=3','-c:v','libx264',clip])
        config = self.media.config
        config.runtime.update(syncCheckModel='fixture', syncCheckPython='fixture')
        before = dict(lag=2, confidence=6.8, distance=7.8, window=10)
        after = dict(before, lag=0)
        arguments = (config, clip, clip.with_suffix('.wav'), {}, 35, 72, clip.parent, lambda:None)
        with patch('server.voice_review.measure_lips', side_effect=[before,after]) as measured:
            result = review_timing(*arguments)
        self.assertEqual(measured.call_count, 2)
        self.assertEqual(result, dict(before=before,after=after))
        self.assertEqual(inspect(clip)['durationMs'],3000)
        accepted = clip.read_bytes()
        with patch('server.voice_review.measure_lips', return_value=dict(before,confidence=.4)):
            with self.assertRaisesRegex(ValueError,'не подтверждают'):
                review_timing(*arguments)
        self.assertEqual(clip.read_bytes(),accepted)

    def test_paired_voice_without_an_output_keeps_the_previous_mix_and_fails_its_sync(self):
        from server.providers import Providers
        from server.voice_sync import generate_sync
        from server.worker import Context, Worker
        vault=self.app.state.vault
        vault.save('owner', {'falKey':'fixture'})
        project_id, scene_id=self.project['id'],self.scenes[0]['id']
        take=dict(id=uid(), url='/media/s1-a.mp4', poster=self.still, start=0, duration=3, model='some-video-model')
        def prepare(w):
            s=w['projects'][0]['scenes'][0]
            s.update(takes=[take], takeId=take['id'], script='София: «Привет».')
            s.pop('source',None)
        self.modify(prepare)
        voice,sync=self.submit(dict(kind='voiceover',operation='batch',projectId=project_id,sceneIds=[scene_id],
                                    ambience=False,replaceVoice=True,requestId=uid()))['ids']
        self.store.claim('voice',lane='voice')
        _, original=self.store.scene('owner',project_id,scene_id)
        self.store.finish(voice,'voice',dict(track='',voiceover=dict(target='ru',seconds=3,lines=[
            dict(character='София',text='Привет',start=1,end=2,duration=2)])))
        self.assertEqual(self.store.job(voice)['state'],'error')
        _, shot=self.store.scene('owner',project_id,scene_id)
        self.assertEqual((shot['takeId'],shot['mix'],shot.get('voiceover')),
                         (original['takeId'],original['mix'],original.get('voiceover')))
        row=self.store.claim('sound',lane='sound')
        self.assertEqual(row['id'],sync)
        engine=Providers(self.store,self.media,vault)
        with patch('server.voice_sync.fal_step') as remote, self.assertRaisesRegex(ValueError,'Синхронизация не выполнена'):
            generate_sync(row,Context(Worker(self.store,self.media,engine,vault),row),engine)
        remote.assert_not_called()

    def test_picture_plan_requires_evidence_for_the_named_speaker(self):
        from server.voice_picture import parse_picture_plan

        lines = [dict(character='София', text='Привет!', start=.1, end=2)]
        raw = json.dumps(dict(lines=[dict(index=0, uncertain=True)]))
        with self.assertRaisesRegex(ValueError, 'София.*артикуляции'):
            parse_picture_plan(raw, lines, 4, 16, 6)
        raw = json.dumps(dict(lines=[dict(index=0, firstFrame=4, lastFrame=6, faceFrame=8, face=[.15, .3, .45, .7])]))
        with self.assertRaisesRegex(ValueError, 'читаемый интервал'):
            parse_picture_plan(raw, lines, 4, 16, 6)

    def test_russian_dubbing_checks_short_words_and_preserves_the_written_line(self):
        from server.voiceover import spoken_words_match
        text = 'Ну, Милана как всегда. Без внимания не может.'
        self.assertTrue(spoken_words_match(text, 'Ну, Милана, как всегда, без внимания не может.', 'ru'))
        self.assertFalse(spoken_words_match(text, 'Но у Милана, как всегда, без внимания не может.', 'ru'))
        self.assertFalse(spoken_words_match(text, 'Ну, Милана как всегда. Без внимания может.', 'ru'))
        self.assertTrue(spoken_words_match('Ещё чуть-чуть!', 'Еще чуть чуть.', 'ru'))

    def test_provider_poll_exposes_actual_progress_and_resumes_an_accepted_voice_step(self):
        import httpx
        from unittest.mock import Mock
        from server.providers import Providers
        from server.voiceover import fal_step
        from server.voice_catalog import SPEECH_MODEL
        from server.store import public_job
        state = dict(kind='video', providerTaskId='same', status='running')
        ctx = Mock()
        ctx.state.side_effect = lambda: dict(state)
        ctx.patch.side_effect = state.update
        ctx.sleep.side_effect = InterruptedError
        engine = Providers(self.store, self.media, self.app.state.vault)
        with patch.object(engine,'request') as get:
            get.return_value.json.return_value = dict(data=[dict(taskUUID='same', status='processing', progress=47)])
            with self.assertRaises(InterruptedError):
                engine.poll({},ctx,{'runwareKey':'fixture'},'runware',{'id':'test'})
        info = public_job(state)
        self.assertEqual(info['providerPercent'],47)
        self.assertGreater(info['providerCheckedAt'],0)
        self.app.state.vault.save('owner',{'falKey':'fixture'})
        state.update(falResponsePath='/fal-ai/minimax/requests/same',submissionAttempted=True,submissionState='accepted')
        ctx.sleep.reset_mock(side_effect=True)
        with patch.object(engine,'paid') as paid, patch.object(engine,'request') as get:
            complete = Mock(json=lambda: {'status': 'COMPLETED'})
            get.side_effect = [httpx.ConnectError('TLS failed during status'), complete,
                               httpx.ReadTimeout('result fetch interrupted'), complete,
                               Mock(json=lambda: {'audio': {'url': 'recording'}})]
            reply = fal_step(engine, {'id':uid(),'owner':'owner'}, ctx, 'line-0-0', SPEECH_MODEL, {})
            self.assertEqual(reply['audio']['url'],'recording')
            paid.assert_not_called()
            self.assertEqual({call.args[0] for call in get.call_args_list}, {'GET'})
            self.assertTrue(all('/requests/same' in call.args[1] for call in get.call_args_list))
        self.assertEqual(ctx.sleep.call_count, 2)
        self.assertEqual(state['providerTaskId'], 'same')
        self.assertEqual(state['submissionState'], 'completed')
        self.assertFalse(public_job(state | {'status': 'error'})['blocksGeneration'])

    def test_provider_download_retries_the_same_result_after_a_connect_or_read_failure(self):
        from contextlib import nullcontext
        from unittest.mock import Mock
        import httpx

        def interrupted(_chunk_size):
            yield b'partial body'
            raise httpx.ReadError('Connection lost during download')

        partial = Mock(iter_bytes=interrupted)
        complete = Mock(iter_bytes=lambda _chunk_size: iter([b'complete recording']))
        url = 'https://fixture.invalid/recording.mp3'
        with patch('socket.getaddrinfo', return_value=[(0, 0, 0, '', ('93.184.216.34', 443))]), \
             patch('server.media.httpx.stream', side_effect=[httpx.ConnectError('TLS failed'),
                                                            nullcontext(partial), nullcontext(complete)]) as stream, \
             patch('server.media.time.sleep'):
            path = self.media.download('owner', url, 'audio')
        self.assertEqual(path.read_bytes(), b'complete recording')
        self.assertEqual([call.args for call in stream.call_args_list], [('GET', url)] * 3)

    def test_runware_minimax_sends_native_turbo_settings_and_recovers_the_same_result(self):
        from unittest.mock import Mock
        import httpx
        from server.providers import Providers
        from server.voiceover import runware_speech_step

        state = {}
        context = Mock(state=lambda: dict(state), patch=state.update)
        self.app.state.vault.save('owner', {'runwareKey': 'fixture'})
        engine = Providers(self.store, self.media, self.app.state.vault)
        row = dict(id=uid(), owner='owner')

        def accepted(*_args, **_kwargs):
            state['submissionAttempted'] = True
            return {'data': [{'taskUUID': state['runwareTaskUUID'], 'status': 'queued'}]}

        def complete(*_args, **_kwargs):
            return Mock(json=lambda: {'data': [{'taskUUID': state['runwareTaskUUID'], 'audioURL': 'recording', 'cost': .01}]})

        with patch.object(engine, 'paid', side_effect=accepted) as paid, patch.object(engine, 'request') as get:
            get.side_effect = [httpx.ReadTimeout('Temporary connection failure'), complete(), complete()]
            for _ in range(2):
                result = runware_speech_step(engine, row, context, 'line-0-0', 'Идём.', 'Russian_BrightHeroine', 'ru')
                self.assertEqual(result['audio']['url'], 'recording')
            paid.assert_called_once()
            payload = paid.call_args.kwargs['json'][0]
            self.assertEqual(payload['model'], 'minimax:speech@2.8')
            self.assertEqual(payload['speech'], {'text': 'Идём.', 'voice': 'Russian_BrightHeroine'})
            self.assertEqual(payload['settings'], {'turbo': True, 'languageBoost': 'ru'})
            self.assertEqual([call.kwargs['json'] for call in get.call_args_list],
                             [[{'taskType': 'getResponse', 'taskUUID': payload['taskUUID']}]] * 3)
        self.assertEqual(state['runwareSpeechCosts'], {payload['taskUUID']: .01})

    def test_openai_image_import_failure_does_not_make_a_received_request_uncertain(self):
        from unittest.mock import Mock
        from PIL import UnidentifiedImageError
        from server.providers import Providers
        from server.store import public_job

        state = dict(kind='image', status='running', provider='openai', submissionAttempted=True,
                     request={'model': 'gpt-image-2', 'prompt': 'A cup on a table.'})
        context = Mock()
        context.state.side_effect = lambda: dict(state)
        context.patch.side_effect = state.update
        engine = Providers(self.store, self.media, self.app.state.vault)
        with patch.object(engine, 'paid', return_value={'data': [{'b64_json': 'YXJ0'}]}) as paid:
            with self.assertRaises(UnidentifiedImageError):
                engine.openai_image({'owner':'owner'}, context, {'openaiKey':'fixture'})
            paid.assert_called_once()
        job = public_job(state | {'status':'error'})
        self.assertEqual(job['submissionState'], 'completed')
        self.assertFalse(job['blocksGeneration'])
        self.assertNotIn('recovery', job)

    def test_provider_poll_records_vidu_audit_rejection(self):
        from unittest.mock import Mock
        from server.providers import Providers
        from server.store import public_job

        state = dict(kind='video', providerTaskId='same', providerState='created',
                     submissionAttempted=True, submissionState='accepted', status='error')
        ctx = Mock()
        ctx.state.side_effect = lambda: dict(state)
        ctx.patch.side_effect = state.update
        engine = Providers(self.store, self.media, self.app.state.vault)
        with patch.object(engine, 'request') as get:
            get.return_value.json.return_value = dict(
                id='same', state='failed', err_code='AuditSubmitIllegal',
                blocked_resources=[dict(content_type='text', index=0)],
            )
            with self.assertRaisesRegex(ValueError, 'AuditSubmitIllegal'):
                engine.poll({}, ctx, {'viduKey': 'fixture'}, 'vidu', {})
            get.assert_called_once()
        ctx.sleep.assert_not_called()
        info = public_job(state)
        self.assertEqual(info['providerState'], 'failed')
        self.assertGreater(info['providerCheckedAt'], 0)
        self.assertTrue(info['providerTerminalError'])
        self.assertEqual(info['providerBlockedInputs'], ['text'])
        self.assertFalse(info['blocksGeneration'])

    def test_vidu_recovers_a_lost_reply_by_matching_the_submission_payload(self):
        import httpx
        from server.providers import VIDU, Providers
        from server.worker import Context, Worker

        vault = self.app.state.vault
        provider = Providers(self.store, self.media, vault)
        worker = Worker(self.store, self.media, provider, vault)
        identifier = self.submit(self.batch('video') | dict(requestId=uid()))['ids'][0]
        row = self.store.claim('recover')
        context = Context(worker, row)
        native_model = row['value']['modelProfile']['nativeId']
        calls = []

        def transport(method, url, **kwargs):
            calls.append((method, url))
            if method == 'POST':
                self.assertEqual(kwargs['headers']['X-Request-ID'], identifier)
                self.assertEqual(kwargs['json']['payload'], identifier)
                raise httpx.RemoteProtocolError('Lost acknowledgement')
            if url == VIDU + '/ent/v2/tasks':
                params = kwargs['params']
                self.assertIn('created_at.from', params)
                self.assertIn('created_at.to', params)
                if params.get('pager.page_token') == 'next':
                    return httpx.Response(200, json={'tasks': [{'id': 'right', 'model': native_model}]})
                return httpx.Response(200, json={'tasks': [{'id': 'other', 'model': native_model}],
                                                 'next_page_token': 'next'})
            remote = url.split('/')[-2]
            payload = identifier if remote == 'right' else uid()
            return httpx.Response(200, json={'id': remote, 'payload': payload})

        with patch.object(provider, 'request', side_effect=transport), patch.object(provider, 'poll') as poll:
            provider.generate(row, context)
            self.assertEqual(context.state()['providerTaskId'], 'right')
            self.assertEqual(context.state()['submissionState'], 'accepted')
            poll.assert_called_once()
            self.assertEqual([method for method, _ in calls], ['POST', 'GET', 'GET', 'GET', 'GET'])

            self.store.patch_job(identifier, {'providerTaskId': None, 'submissionState': 'attempted'}, 'recover')
            calls.clear()
            provider.generate(row, context)
            self.assertEqual([method for method, _ in calls], ['GET', 'GET', 'GET', 'GET'])
            self.assertEqual(context.state()['providerTaskId'], 'right')

    def test_vidu_keeps_an_unmatched_submission_blocked_without_reposting(self):
        import httpx
        from server.providers import Providers
        from server.worker import Context, Worker

        vault = self.app.state.vault
        provider = Providers(self.store, self.media, vault)
        identifier = self.submit(self.batch('video') | dict(requestId=uid()))['ids'][0]
        row = self.store.claim('lost-reply')
        context = Context(Worker(self.store, self.media, provider, vault), row)
        history = httpx.Response(200, json={'tasks': []})
        network = [httpx.ReadTimeout('Lost acknowledgement'), history, history, history]
        with patch.object(provider, 'request', side_effect=network) as requests, patch.object(context, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, 'История Vidu не подтвердила') as error:
                provider.generate(row, context)
            self.assertEqual([call.args[0] for call in requests.call_args_list], ['POST', 'GET', 'GET', 'GET'])
        self.store.patch_job(identifier, {'status': 'error', 'error': str(error.exception)}, 'lost-reply')
        public = self.api.get('/api/v1/jobs/' + identifier).json()
        self.assertEqual((public['submissionState'], public['recovery']), ('uncertain', 'lookup'))
        self.assertNotIn('providerTaskId', public)
        self.assertTrue(public['blocksGeneration'])

    def test_vidu_retries_a_connection_failure_before_sending_the_request(self):
        import httpx
        from server.providers import Providers
        from server.worker import Context, Worker

        vault = self.app.state.vault
        provider = Providers(self.store, self.media, vault)
        identifier = self.submit(self.batch('video') | dict(requestId=uid()))['ids'][0]
        row = self.store.claim('before-send')
        context = Context(Worker(self.store, self.media, provider, vault), row)
        network = [httpx.ConnectTimeout('No connection'), httpx.Response(200, json={'task_id': 'received'})]
        with patch.object(provider, 'request', side_effect=network) as requests, \
             patch.object(provider, 'poll'), patch.object(context, 'sleep'):
            provider.generate(row, context)
        self.assertEqual([call.args[0] for call in requests.call_args_list], ['POST', 'POST'])
        self.assertEqual([call.kwargs['headers']['X-Request-ID'] for call in requests.call_args_list], [identifier] * 2)
        self.assertEqual(context.state()['providerTaskId'], 'received')

    def test_project_frame_reference_reaches_only_its_destination_and_ignores_legacy_links(self):
        from server.routes import plan
        from server.studio import key, native_request, plan_spec, ref, signature
        p = self.project
        left, right = p['scenes']
        donor, actor = (key(self.image()) for _ in range(2))
        left['keys']['last'].update(image=donor, chosen=True)
        right['keys']['first'].update(image=actor, chosen=True)
        right['keys']['last'].update(image='', chosen=False)
        right['script'] = 'Клоун вбегает в гараж и подходит к мастерам.'
        reference = dict(media=ref(donor))
        sides = ('first', 'last')
        baseline = {side: signature(p, right, 'image', side) for side in sides}
        right['continuityFrom'] = left['id']
        for target in (None, 'first', 'last', 'scene'):
            right['frameReferences'] = [dict(image=donor, label='Мастерская', target=target)] if target else []
            for side in sides:
                with self.subTest(target=target, side=side):
                    body = dict(self.batch('image'), operation='single', sceneIds=[right['id']], slot=side)
                    rows, jobs = plan(dict(jobs=[]), p, body, {'openaiKey':'fixture'}, self.media.config)
                    self.assertEqual(rows[0]['reason'], '')
                    request = jobs[0]['request']
                    applies = target in ('scene', side)
                    self.assertEqual(reference in request['images'], applies)
                    self.assertEqual('from this project' in request['prompt'], applies)
                    self.assertEqual(signature(p, right, 'image', side) != baseline[side], applies)
                    if side == 'last':
                        self.assertIn(dict(media=ref(actor)), request['images'])
                        self.assertIn('opening frame of this shot', request['prompt'])
            video = native_request(p, right, plan_spec(p, right, 'video', 'klingai:kling-video@4.0'))
            self.assertEqual(reference in video['visualReferences'], target == 'scene')
        right['frameReferences'][0]['target'] = 'last'
        right['script'] = ''
        right['keys']['first'].update(image='', chosen=False)
        rows, jobs = plan(dict(jobs=[]), p, self.batch('image') | dict(sceneIds=[right['id']]),
                          {'openaiKey':'fixture'}, self.media.config)
        self.assertIn('Добавьте описание', rows[0]['reason'])
        self.assertEqual([j['spec']['slot'] for j in jobs], ['last'])

    def test_portrait_export_dip_to_black_and_fixed_project_reference(self):
        from server.media import ffmpeg
        from server.studio import native_request, plan_spec, ref, signature
        p = self.project
        p.update(aspectRatio='9:16', fadeCuts=True, draft=True, resolution='360p')
        still = 'srv:' + self.image()['assetId']
        first,second = p['scenes']
        for s in p['scenes']:
            s.pop('source')
            s.update(seconds=1, frames=[])
            s['keys']['first'].update(image=still,chosen=True)
        first['keys']['last'].update(image=still,chosen=True)
        second['frameReferences'] = [dict(image=still, label='Образец', target='scene')]
        shot = plan_spec(p,second,'image','gpt-image-2','first')
        req = native_request(p,second,shot)
        self.assertEqual(req['images'], [dict(media=ref(still))])
        self.assertIn('image 1 from this project', req['prompt'])
        sig = signature(p,second,'image','first')
        output,info = self.media.render('owner',p)
        self.assertEqual((info['width'],info['height']),(360,640))
        self.assertAlmostEqual(info['durationMs']/1000,2,delta=.05)
        pixels = ffmpeg(['-i',output,'-vf','crop=2:2:(iw-2)/2:(ih-2)/2,scale=1:1','-pix_fmt','gray','-f','rawvideo','pipe:1'])
        self.assertGreater(pixels[0],90)
        # Limited-range H.264 uses code 16 for black.
        self.assertLessEqual(max(pixels[23:25]),17)
        self.assertGreater(pixels[22],pixels[23])
        self.assertGreater(pixels[25],pixels[24])
        self.assertGreater(pixels[-1],90)
        clip = self.media.save('owner',output,'portrait.mp4','video/mp4',info)
        first.update(takeId='cut',takes=[dict(id='cut',url='srv:'+clip['assetId'],poster=still,start=0,duration=1,model='fixture')])
        self.assertEqual(sig,signature(p,second,'image','first'))
        first.update(continuityFrom=second['id'], continuityTarget='first')
        self.modify(lambda w: w.update(projects=[p]))
        saved = self.api.get('/api/workspace').json()['workspace']['projects'][0]['scenes']
        self.assertNotIn('continuityFrom', saved[0])
        self.assertEqual(saved[1]['frameReferences'], second['frameReferences'])
        req = native_request(p,second,plan_spec(p,second,'video','klingai:kling-video@4.0'))
        self.assertEqual(req['visualReferences'][-1], dict(media=ref(still)))

    def test_all_transitions_render_in_place_with_separate_film_edges(self):
        from copy import deepcopy
        from PIL import Image
        from server.media import ffmpeg
        from server.transitions import KINDS
        p = self.project | dict(draft=True, resolution='360p',
                                introTransition={'type':'fade','frames':6}, outroTransition={'type':'fade','frames':6})
        colors = []
        for color in ('red', 'blue'):
            path = self.media.temporary('.png')
            Image.new('RGB', (160,90), color).save(path)
            colors.append('srv:' + self.media.save('owner', path)['assetId'])
        kinds = ['cut', *sorted(KINDS - {'cut'})]
        p['scenes'] = []
        for i, kind in enumerate(kinds):
            shot = deepcopy(self.scenes[0])
            shot.pop('source')
            shot.update(id=str(i), seconds=.75, transitionIn=dict(type=kind,frames=6))
            shot['keys']['first'].update(image=colors[i % 2], chosen=True)
            p['scenes'].append(shot)
        movie, info = self.media.render('owner', p)
        self.assertTrue(info['hasAudio'])
        self.assertAlmostEqual(info['durationMs'], 750 * len(kinds), delta=2)
        pixels = ffmpeg(['-i', movie, '-vf','scale=2:2','-pix_fmt','rgb24','-f','rawvideo','pipe:1'])
        frames = [pixels[i:i+12] for i in range(0,len(pixels),12)]
        self.assertEqual(len(frames), len(kinds) * 18)
        self.assertLess(max(frames[0]), 12)
        self.assertLess(max(frames[-1]), 12)
        for i, kind in enumerate(kinds[1:], 1):
            with self.subTest(kind=kind):
                start = 18 * i
                a, b = (2,0) if i % 2 == 0 else (0,2)
                self.assertGreater(frames[start][a], 220)
                self.assertGreater(frames[start+7][b], 220)
                middle = frames[start+3]
                if kind == 'fadeblack':
                    self.assertLess(max(middle), 15)
                elif kind == 'fadewhite':
                    self.assertGreater(min(middle), 230)
                else:
                    self.assertGreater(max(middle[a::3]), 45)
                    self.assertGreater(max(middle[b::3]), 45)

    def test_scene_edge_transitions_fade_without_using_neighboring_frames(self):
        from copy import deepcopy
        from PIL import Image
        from server.media import ffmpeg
        from server.timeline_edits import split_scene

        colors = {}
        for color in ('red', 'blue'):
            path = self.media.temporary('.png')
            Image.new('RGB', (160, 90), color).save(path)
            colors[color] = 'srv:' + self.media.save('owner', path)['assetId']
        scenes = []
        for color, effect in (('red', None), ('blue', 'fadeblack'), ('blue', 'fadewhite'), ('red', None)):
            shot = deepcopy(self.scenes[0])
            shot.pop('source')
            shot.update(id=uid(), seconds=1, frames=[])
            shot['keys']['first'].update(image=colors[color], chosen=True)
            if effect:
                shot.update(transitionStart=dict(type=effect, frames=6), transitionEnd=dict(type=effect, frames=6))
            scenes.append(shot)
        self.modify(lambda w: w['projects'][0].update(scenes=scenes, resolution='360p'))
        self.submit(dict(kind='export', draft=True, projectId=self.project['id'], requestId=uid()))
        row = self.store.claim('export', lane='export')
        snapshot = row['value']['request']['project']
        output, info = self.media.render('owner', snapshot)
        self.assertTrue(info['hasAudio'])
        self.assertAlmostEqual(info['durationMs'], 4000, delta=2)
        pixels = ffmpeg(['-i', output, '-vf', 'scale=1:1', '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1'])
        frames = [pixels[i:i+3] for i in range(0, len(pixels), 3)]
        self.assertEqual(len(frames), 96)
        self.assertLess(max(frames[24]), 12)
        self.assertTrue(80 < frames[27][2] < 175)
        self.assertGreater(frames[30][2], 220)
        self.assertTrue(80 < frames[44][2] < 175)
        self.assertLess(max(frames[47]), 12)
        self.assertGreater(min(frames[48]), 235)
        self.assertTrue(80 < frames[51][0] < 175)
        self.assertGreater(frames[55][2], 220)
        self.assertGreater(min(frames[71]), 235)
        for index in (0, 23, 72, 95):
            self.assertGreater(frames[index][0], 220)

        left, right = split_scene(snapshot['scenes'][1], .5)
        self.assertEqual(left['transitionStart']['type'], 'fadeblack')
        self.assertNotIn('transitionEnd', left)
        self.assertNotIn('transitionStart', right)
        self.assertEqual(right['transitionEnd']['type'], 'fadeblack')

    def test_sparse_vidu_routes_and_last_image_in_encoded_result(self):
        from PIL import Image
        from server.media import ffmpeg, inspect
        from server.providers import Providers, fal_frame_payload, fal_video_endpoint
        from server.routes import plan
        from server.video_models import BY_ID
        engine = Providers(self.store, self.media, self.app.state.vault)
        shot = self.scenes[0]
        body = dict(self.batch('video'), operation='single', sceneIds=[shot['id']], audio=True)
        class Context:
            def state(self): return job
            def check(self): pass
            def patch(self, data): job.update(data)
        for sides, route in [([], 'text2video'), (['first'], 'img2video'), (['last'], 'reference2video'), (['first','last'], 'start-end2video')]:
            for k in shot['keys']:
                shot['keys'][k].update(image=self.still, chosen=k in sides)
            rows,jobs = plan({'jobs':[]}, self.project, body, {'viduKey':'fixture'}, self.store.config)
            self.assertFalse(rows[0]['reason'])
            job=jobs[0]
            with patch.object(engine,'paid',return_value={'task_id':'fixture'}) as send, patch.object(engine,'poll'), patch.object(engine,'request',side_effect=AssertionError('network')):
                engine.generate({'id':'fixture','owner':'owner'}, Context())
            self.assertTrue(send.call_args.args[3].endswith('/'+route))
            payload = send.call_args.kwargs['json']
            self.assertEqual(len(payload.get('images', [])), len(sides))
            self.assertEqual(payload['prompt'], job['request']['prompt'])
            self.assertTrue(payload['audio'])
            if route == 'img2video':
                self.assertIs(payload['is_rec'], False)
            else:
                self.assertNotIn('is_rec', payload)
            model = BY_ID['minimax/h3-max/image-to-video']
            req = job['request']
            fal = fal_frame_payload(model, req, sides)
            self.assertEqual(fal.get('image_url'), 'first' if 'first' in sides else None)
            self.assertEqual(fal.get('end_image_url'), 'last' if 'last' in sides else None)
            self.assertTrue(fal_video_endpoint(model,req).endswith('image-to-video' if sides else 'text-to-video'))
        path = self.media.temporary('.png')
        Image.new('RGB',(160,90),'red').save(path)
        closing = self.media.save('owner',path)
        movie = self.media.temporary('.mp4')
        ffmpeg(['-f','lavfi','-i','color=blue:s=160x90:r=24:d=1','-f','lavfi','-i','sine=d=1',
                '-c:v','libx264','-c:a','aac',movie])
        output,info = self.media.anchor_ending('owner',movie,inspect(movie),closing,lambda:None)
        self.assertTrue(info['hasAudio'])
        rgb = ffmpeg(['-i',output,'-vf','scale=1:1','-pix_fmt','rgb24','-f','rawvideo','pipe:1'])
        self.assertEqual(len(rgb),24*3)
        self.assertGreater(rgb[2],220)
        self.assertGreater(rgb[-3],220)

    def test_motion_reference_uses_selected_previous_take_and_preserves_endpoint_roles(self):
        from server.routes import plan
        from server.providers import runware_video_payload
        from server.video_models import BY_ID
        a,b = self.scenes
        a['script'] = 'Актёр вбегает и говорит «Привет».'
        a['keys']['last'].update(image=self.still, chosen=True)
        b['keys']['first'].update(image=self.still, chosen=True)
        a.update(takeId='cut', takes=[dict(id='cut', start=2, duration=4, url='/media/s1-a.mp4')])
        body = dict(self.batch('video'), model='klingai:kling-video@4.0', operation='single',
                    sceneIds=[b['id']], motionReference=True)
        def prepare():
            return plan({'jobs':[]}, self.project, body, {'runwareKey':'test'}, self.store.config)
        rows, jobs = prepare()
        self.assertFalse(rows[0]['reason'])
        req = jobs[0]['request']
        self.assertEqual(req['motionSource'], dict(video={'publicPath':'media/s1-a.mp4'},startMs=3000,endMs=6000))
        self.assertIn('Актёр вбегает', req['prompt'])
        self.assertNotIn('Привет', req['prompt'])
        wire = runware_video_payload(BY_ID[body['model']], req, ['opening'], motion_id='video')
        self.assertEqual(wire['inputs'], {'referenceVideos':['video'], 'frameImages':[{'frame':'first','image':'opening'}]})
        self.assertIn('duration', wire)
        self.project['scenes'].reverse()
        self.assertTrue(prepare()[0][0]['reason'])

    def test_atomic_import_and_incremental_workspace(self):
        from server.worker import Worker,Context
        from server.pipeline import analyze
        source=self.media.config.root/'public/media/s1-a.mp4'
        with source.open('rb') as stream:
            uploaded=self.api.post('/api/media',files={'file':('input.mp4',stream,'video/mp4')}).json()['media']['assetId']
        project_id=uid()
        request=dict(requestId=uid(),projectId=project_id,kind='analyze',split=False,describe=False,
                     source='srv:'+uploaded,newProject=dict(id=project_id,name='Загруженный фильм',mode='edit'))
        job=self.submit(request)['ids'][0]
        self.assertFalse(self.store.job(job)['value']['request']['transcribe'])
        self.assertEqual(self.submit(request)['ids'],[job])
        snapshot=self.api.get('/api/workspace').json()
        self.assertEqual(self.api.get('/api/workspace',params={'since':snapshot['stamp']}).json(),{'stamp':snapshot['stamp']})
        row=self.store.claim('import')
        context=Context(Worker(self.store,self.media,None,self.app.state.vault),row)
        self.store.finish(row['id'],'import',analyze(row,context,self.media))
        snapshot=self.api.get('/api/workspace',params={'since':snapshot['stamp']}).json()
        project=next(p for p in snapshot['workspace']['projects'] if p['id']==project_id)
        self.assertEqual(len(project['scenes']),1)
        self.assertEqual(project['scenes'][0]['source']['url'],'srv:'+uploaded)

    def test_multiple_import_is_atomic_and_keeps_file_order(self):
        from server.pipeline import analyze
        from server.worker import Context, Worker

        folder = dict(id=uid(), name='Сериал 1')
        self.modify(lambda w: w.update(projectFolders=[folder]))
        sources = []
        for filename, label in [('s2-a.mp4', 'Последний.mp4'), ('s1-a.mp4', 'Первый.mp4')]:
            with (self.media.config.root / 'public/media' / filename).open('rb') as stream:
                response = self.api.post('/api/media', files={'file': (label, stream, 'video/mp4')})
            self.assertEqual(response.status_code, 200, response.text)
            sources.append(dict(source='srv:' + response.json()['media']['assetId'], name=label))

        project_id = uid()
        request = dict(requestId=uid(), projectId=project_id, kind='analyze', sources=sources,
                       newProject=dict(id=project_id, name='Несколько роликов', mode='edit', folderId=folder['id'],
                                       videoModel='vidu-s2-editing'))
        broken = dict(source='srv:' + uid(), name='Недоступный.mp4')
        self.assertEqual(self.api.post('/api/submit', json=dict(request, sources=sources + [broken])).status_code, 404)
        self.assertFalse(any(p['id'] == project_id for p in self.store.workspace('owner')['workspace']['projects']))

        receipt = self.submit(request)
        self.assertEqual(receipt['count'], 1)
        self.assertEqual(self.submit(request), receipt)
        row = self.store.claim('import')
        self.assertEqual([row['id']], receipt['ids'])
        context = Context(Worker(self.store, self.media, None, self.app.state.vault), row)
        result = analyze(row, context, self.media)
        before = self.store.workspace('owner')['workspace']
        self.assertEqual(next(p for p in before['projects'] if p['id'] == project_id)['scenes'], [])
        self.store.finish(row['id'], 'import', result)
        workspace = self.store.workspace('owner')['workspace']
        project = next(p for p in workspace['projects'] if p['id'] == project_id)
        self.assertEqual(project['folderId'], folder['id'])
        self.assertEqual(project['videoModel'], 'vidu-s2-editing')
        self.assertEqual([(s['name'], s['source']['url']) for s in project['scenes']],
                         [(item['name'], item['source']) for item in sources])
        self.assertTrue(all(s['source']['start'] == 0 and s['seconds'] > 0 for s in project['scenes']))

    def test_video_reference_roles_survive_the_planner_and_provider_payload(self):
        from server.providers import Providers, runware_video_payload
        from server.worker import Worker, Context
        self.app.state.vault.save('owner', dict(viduKey='fixture', runwareKey='fixture'))
        head, tail, look, style = ['srv:' + self.image()['assetId'] for _ in range(4)]
        def prepare(w):
            project = w['projects'][0]
            project.update(style='ink', customStyles=[dict(id='ink',name='Ink wash',image=style)])
            project['visuals'] = [dict(id='actor', name='Pilot', kind='Персонаж',
                                       looks=[dict(id='flight', name='Flight suit', image=look)])]
            s = project['scenes'][0]
            s.update(keys={key:dict(image=asset, sketch='', chosen=True) for key,asset in [('first',head),('last',tail)]},
                     bindings={'actor':'flight'})
        self.modify(prepare)
        body = dict(self.batch('video'), operation='single', sceneIds=[self.scenes[0]['id']], audio=True)
        q4 = self.submit(dict(body, model='viduq4-preview', requestId=uid()))['ids'][0]
        engine = Providers(self.store, self.media, self.app.state.vault)
        row = self.store.claim('ref-check')
        self.assertEqual(row['id'], q4)
        ctx = Context(Worker(self.store, self.media, engine, self.app.state.vault), row)
        with patch.object(engine, 'image_uri', side_effect=lambda owner, ref: ref['assetId']), \
             patch.object(engine, 'paid', side_effect=RuntimeError('captured offline')) as paid:
            with self.assertRaisesRegex(RuntimeError, 'captured offline'):
                engine.generate(row, ctx)
        self.assertTrue(paid.call_args.args[3].endswith('/reference2video'))
        sent = paid.call_args.kwargs['json']
        self.assertEqual(sent['images'], [asset[4:] for asset in [head, tail, look, style]])
        self.assertTrue(sent['audio'])
        for name in ('@1', '@2', '@3', '@4 for visual style only', 'Pilot', 'Flight suit', 'Ink wash'):
            self.assertIn(name, sent['prompt'])
        from server.routes import plan
        w = self.store.workspace('owner')['workspace']
        w['jobs'] = []
        rows, jobs = plan(w, w['projects'][0], body | dict(model='google:3@2'), {'runwareKey':'fixture'}, self.store.config)
        self.assertFalse(jobs)
        self.assertTrue(rows[0]['needsVisualKeyframe'])
        for model in ['klingai:kling-video@4.0', 'prunaai:p-video@2-pro']:
            rows,jobs = plan(w, w['projects'][0], body | dict(model=model), {'runwareKey':'fixture'}, self.store.config)
            self.assertEqual(rows[0]['reason'], '')
            request = jobs[0]['request']
            model_spec = next(m for m in self.api.get('/api/providers').json()['catalog']['video'] if m['id']==model)
            markers = ['srv:' + i['media']['assetId'] for i in request.get('visualReferences', [])]
            wire = runware_video_payload(model_spec, request, [head,tail], visual_refs=markers)
            self.assertEqual(wire['inputs']['frameImages'], [dict(image=head,frame='first'),dict(image=tail,frame='last')])
            self.assertEqual(wire['inputs']['referenceImages'], [look, style])
            self.assertIn('Pilot', wire['positivePrompt'])
            if model == 'prunaai:p-video@2-pro':
                self.assertEqual(wire['settings']['mode'], 'speed')
        rows, jobs = plan(w, w['projects'][0], body | dict(kind='image',model='gpt-image-2',slot='first'),
                          {'openaiKey':'fixture'}, self.store.config)
        self.assertEqual(rows[0]['reason'], '')
        self.assertEqual([i['media']['assetId'] for i in jobs[0]['request']['images']], [head[4:],look[4:],style[4:]])
        self.assertIn('Image 3 for visual style only', jobs[0]['request']['prompt'])
        # A rendered key can carry the same inputs into a model with only first/last frame fields.
        frame = jobs[0]
        rendered = 'srv:' + self.image()['assetId']
        w['jobs'] = [dict(frame, id=uid(), output=rendered, status='done')]
        shot = w['projects'][0]['scenes'][0]
        shot['keys']['first']['image'] = rendered
        rows, jobs = plan(w, w['projects'][0], body | dict(model='google:3@2'), {'runwareKey':'fixture'}, self.store.config)
        self.assertEqual((rows[0]['reason'], rows[0]['visualDelivery']), ('', 'keyframes'))
        self.assertEqual(jobs[0]['request']['images'][0]['media']['assetId'], rendered[4:])
        shot['keys']['first']['image'] = head
        rows, jobs = plan(w, w['projects'][0], body | dict(model='google:3@2'), {'runwareKey':'fixture'}, self.store.config)
        self.assertFalse(jobs)

    def test_checked_frames_reach_single_batch_and_native_video_inputs(self):
        from server.providers import Providers, runware_video_payload
        from server.routes import plan
        from server.video_models import BY_ID
        from server.worker import Context, Worker
        images = ['srv:' + self.image()['assetId'] for _ in range(8)]
        keys = [dict(image=image, sketch='', chosen=True, at=i/4, sourceIndex=i*5) for i,image in enumerate(images)]
        def select(w):
            s = w['projects'][0]['scenes'][0]
            s.update(keys=dict(first=keys[0], last=keys[-1]), middleKeys=keys[1:-1], style='model-default')
        self.modify(select)
        body = dict(self.batch('video'), model='viduq4-preview', sceneIds=[self.scenes[0]['id']])
        w = self.store.workspace('owner')['workspace']
        p = w['projects'][0]
        for op in ('single', 'batch'):
            rows, jobs = plan(w, p, body | dict(operation=op), {'viduKey':'fixture'}, self.store.config)
            self.assertEqual(rows[0]['reason'], '')
            self.assertEqual(jobs[0]['spec']['frameImages'], images)
            self.assertNotIn('Photorealistic', jobs[0]['request']['prompt'])
            self.assertIn('@8', jobs[0]['request']['prompt'])
            self.assertEqual(self.plan(body | dict(operation=op, model='viduq3-turbo'))['count'], 0)
        rows, jobs = plan(w,p,body | dict(model='klingai:kling-video@4.0'),{'runwareKey':'fixture'},self.store.config)
        native = jobs[0]['request']
        refs = lambda entries: ['srv:'+item['media']['assetId'] for item in entries]
        wire = runware_video_payload(BY_ID['klingai:kling-video@4.0'], native, refs(native['images']), visual_refs=refs(native['visualReferences']))
        self.assertEqual(wire['inputs']['referenceImages'], images[1:-1])
        self.assertEqual([f['image'] for f in wire['inputs']['frameImages']], [images[0],images[-1]])
        self.submit(body | dict(requestId=uid()))
        engine = Providers(self.store, self.media, self.app.state.vault)
        row = self.store.claim('keys')
        ctx = Context(Worker(self.store,self.media,engine,self.app.state.vault), row)
        with patch.object(engine,'image_uri',side_effect=lambda owner,ref: 'srv:'+ref['assetId']), patch.object(engine,'paid',side_effect=RuntimeError('offline')) as paid:
            with self.assertRaisesRegex(RuntimeError,'offline'): engine.generate(row,ctx)
        self.assertEqual(paid.call_args.kwargs['json']['images'], images)
        self.modify(lambda w: w['projects'][0]['scenes'][0].update(middleKeys=[]))
        self.store.finish(row['id'],'keys',{'take':dict(video=self.image(),poster=self.image(),durationMs=3000)})
        self.assertEqual(self.store.job(row['id'])['state'],'stale')

    def test_middle_image_job_cannot_replace_a_different_key_after_removal(self):
        middle=dict(id='carriage', chosen=True, at=1, sourceIndex=24, image=self.still, sketch='', prompt='Красный вагон')
        self.modify(lambda w: w['projects'][0]['scenes'][0].update(middleKeys=[middle],style='model-default'))
        body=dict(self.batch('image'), operation='single',slot='middle:carriage',sceneIds=[self.scenes[0]['id']])
        job_id=self.submit(body | dict(requestId=uid()))['ids'][0]
        row=self.store.claim('middle')
        self.assertEqual(row['id'],job_id)
        self.assertIn('Красный вагон',row['value']['request']['prompt'])
        self.assertNotIn('Photorealistic',row['value']['request']['prompt'])
        self.modify(lambda w: w['projects'][0]['scenes'][0].update(middleKeys=[dict(middle,id='other')]))
        self.store.finish(job_id,'middle',dict(image=self.image()))
        job=self.store.job(job_id)
        self.assertEqual(job['state'],'stale')
        self.assertEqual(self.store.workspace('owner')['workspace']['projects'][0]['scenes'][0]['middleKeys'][0]['image'],self.still)

    def test_exact_key_references_are_saved_and_sent_only_for_that_key(self):
        from server.studio import frame_references, key, native_request, plan_spec, ref, signature
        source = key(self.image())
        reference = dict(image=source, label='Мастерская')
        shot = self.scenes[0]
        shot['middleKeys'] = [dict(id='one', at=.75, image=self.still, sketch=''),
                              dict(at=1.0 / 24, image=self.still, sketch='')]
        middle = 'middle:at-0.041666666666666664'
        slots = ['first', 'middle:one', middle, 'last']
        baseline = [signature(self.project, shot, 'image', side) for side in slots]
        video_signature = signature(self.project, shot, 'video', frame_slots=['first', 'last'])
        shot['middleKeys'][1]['references'] = [reference]
        self.modify(lambda w: w['projects'][0]['scenes'].__setitem__(0, shot))
        project = self.api.get('/api/workspace').json()['workspace']['projects'][0]
        saved = project['scenes'][0]
        for i, side in enumerate(slots):
            with self.subTest(slot=side):
                spec = plan_spec(project, saved, 'image', 'gpt-image-2', side)
                request = native_request(project, saved, spec)
                self.assertEqual(dict(media=ref(source)) in request['images'], side == middle)
                self.assertEqual(signature(project, saved, 'image', side) != baseline[i], side == middle)
        self.assertEqual(signature(project, saved, 'video', frame_slots=['first', 'last']), video_signature)
        self.assertEqual(plan_spec(project, saved, 'video', 'klingai:kling-video@4.0')['refs'], [])
        body = dict(self.batch('image'), operation='single', slot=middle, sceneIds=[saved['id']])
        job_id = self.submit(body | dict(requestId=uid()))['ids'][0]
        row = self.store.claim('exact-frame')
        self.assertEqual(row['id'], job_id)
        self.assertIn(dict(media=ref(source)), row['value']['request']['images'])
        self.store.finish(job_id, 'exact-frame', dict(image=self.image()))
        updated = self.api.get('/api/workspace').json()['workspace']['projects'][0]['scenes'][0]
        self.assertEqual(self.store.job(job_id)['state'], 'done')
        self.assertEqual(frame_references(updated, middle), [source])
        self.assertEqual(updated['middleKeys'][1]['id'], middle[len('middle:'):])

    def test_visual_generation_saves_only_the_requested_look(self):
        from server.providers import Providers
        from server.worker import Context, Worker
        import base64
        image = self.image()
        uploaded = 'srv:' + image['assetId']
        data = self.media.path('owner', image).read_bytes()
        engine = Providers(self.store, self.media, self.app.state.vault)
        self.modify(lambda w: w['projects'][0].update(style='cinematic-drama'))
        scene_id = self.scenes[0]['id']
        body = dict(kind='image',operation='look',projectId=self.project['id'],sceneId=scene_id,
                    objectName='Маяк',objectKind='Реквизит',lookName='Дневной',description='Белая башня',
                    model='gpt-image-2')
        for n, reference in enumerate(('', uploaded, uploaded)):
            request = body | dict(requestId=uid(),reference=reference,lookName=str(n))
            receipt = self.submit(request)
            self.assertEqual(self.submit(request), receipt)
            row = self.store.claim('look')
            self.assertEqual(row['id'], receipt['ids'][0])
            ctx = Context(Worker(self.store,self.media,engine,self.app.state.vault), row)
            native = row['value']['request']
            self.assertEqual(native['images'], [dict(media=image)] if reference else [])
            self.assertIn('Белая башня', native['prompt'])
            self.assertIn('Prop: Маяк', native['prompt'])
            self.assertIn('one complete instance of the named prop', native['prompt'])
            self.assertIn('pure white background', native['prompt'])
            self.assertIn('Exclude hands, people, supporting objects, scenery', native['prompt'])
            self.assertIn('Cinematic drama with rich color and expressive lighting', native['prompt'])
            self.assertNotIn('Кинодрама', native['prompt'])
            with patch.object(engine, 'paid', return_value=dict(data=[dict(b64_json=base64.b64encode(data).decode())])) as paid:
                result = engine.generate(row, ctx)
            self.assertTrue(paid.call_args.args[3].endswith('/images/edits' if reference else '/images/generations'))
            self.store.finish(row['id'], 'look', result)
            project = self.store.workspace('owner')['workspace']['projects'][0]
            v = project['visuals'][0]
            body['visualId'] = v['id']
            self.assertEqual(len(project['visuals']), 1)
            self.assertEqual(len(v['looks']), n+1)
            self.assertEqual(project['scenes'][0]['bindings'][v['id']], v['looks'][-1]['id'])
            self.assertEqual(project['scenes'][0]['keys'], self.scenes[0]['keys'])

    def test_sunburst_generates_one_character_reference_for_video(self):
        import base64
        from server.providers import Providers
        from server.worker import Context, Worker

        model = 'gpt-image-2.5-sunburst'
        catalog = self.api.get('/api/providers').json()['catalog']['image']
        self.assertEqual([m['id'] for m in catalog if m['configured']], ['gpt-image-2', model])
        source = self.image()
        scene_id = self.scenes[0]['id']
        receipt = self.submit(dict(kind='image', operation='look', projectId=self.project['id'], sceneId=scene_id,
                                   objectName='Граф', objectKind='Персонаж', lookName='Основной образ',
                                   description='Человек в синем пальто', reference='srv:' + source['assetId'],
                                   model=model, requestId=uid()))
        self.assertEqual(receipt['count'], 1)
        row = self.store.claim('look')
        self.assertEqual(row['id'], receipt['ids'][0])
        engine = Providers(self.store, self.media, self.app.state.vault)
        context = Context(Worker(self.store, self.media, engine, self.app.state.vault), row)
        image_data = base64.b64encode(self.media.path('owner', source).read_bytes()).decode()
        with patch.object(engine, 'paid', return_value=dict(data=[dict(b64_json=image_data)])) as paid:
            result = engine.generate(row, context)
        paid.assert_called_once()
        self.assertTrue(paid.call_args.args[3].endswith('/images/edits'))
        self.assertEqual(len(paid.call_args.kwargs['files']), 1)
        form = paid.call_args.kwargs['data']
        self.assertEqual((form['model'], form['n']), (model, '1'))
        for part in ('standing', 'front, three-quarter, and side profile', 'head to toe', 'pure white background',
                     'Человек в синем пальто'):
            self.assertIn(part, form['prompt'])
        self.assertNotEqual(source, result['image'])
        self.store.finish(row['id'], 'look', result)

        video = self.submit(dict(self.batch('video'), operation='single', model='viduq4-preview',
                                 sceneIds=[scene_id], requestId=uid()))
        native = self.store.job(video['ids'][0])['value']['request']
        self.assertEqual(native['visualReferences'], [dict(media=result['image'])])
        self.assertIn('different views of each character reference', native['prompt'])
        self.assertIn('Follow the shot directions for pose, action and setting.', native['prompt'])

    def test_english_prompts_cover_the_style_catalog_and_keep_author_text(self):
        from server.studio import STYLE_PROMPTS, style_text

        styles = self.store.config.styles
        self.assertEqual(set(STYLE_PROMPTS), {style['id'] for style in styles})
        self.assertEqual(style_text(styles, 'model-default'), '')
        for style in styles:
            if style['id'] != 'model-default':
                with self.subTest(style=style['id']):
                    text = style_text(styles, style['id'])
                    self.assertTrue(text.isascii() and any(c.isalpha() for c in text))
        custom = dict(id='author-style', name='Синий вечер', subtitle='Чёткие силуэты')
        self.assertEqual(style_text(styles + [custom], custom['id']), 'Синий вечер. Чёткие силуэты')

        action = 'Граф поднимает бокал.'
        direction = 'Ракурс со стороны окна.'
        line = 'Привет, Мио!'

        def prepare(workspace):
            project = workspace['projects'][0]
            project['style'] = 'watercolor'
            project['visuals'] = [
                dict(id='count', kind='Персонаж', name='Граф', looks=[dict(id='main', name='Основной образ', image=self.still)]),
                dict(id='street', kind='Фон', name='Улица', looks=[dict(id='rain', name='В дождь', image=self.still)]),
            ]
            scene = project['scenes'][0]
            scene['keys']['first'].update(image=self.still, chosen=True, prompt=direction)
            scene.update(script=action, bindings={'count': 'main', 'street': 'rain'},
                         dialogue=dict(status='ready', language='ru', cues=[
                             dict(kind='speech', text=line, language='ru', speaker='on', start=.5, end=1.8)
                         ]))

        self.modify(prepare)
        for kind, author_text in [('image', direction), ('video', line)]:
            body = dict(self.batch(kind), operation='single', sceneIds=[self.scenes[0]['id']], requestId=uid())
            identifier = self.submit(body)['ids'][0]
            prompt = self.store.job(identifier)['value']['request']['prompt']
            self.assertIn('Watercolor on light paper with transparent washes and soft light', prompt)
            self.assertIn('Character: Граф (Primary look)', prompt)
            self.assertIn('Background: Улица (В дождь)', prompt)
            self.assertIn(action, prompt)
            self.assertIn(author_text, prompt)
            self.assertNotIn('Основной образ', prompt)
            self.assertNotIn('Акварель', prompt)

    def test_regenerating_a_reference_retains_bindings_and_respects_intervening_edits(self):
        look = dict(id='old', name='Дневной', image=self.still)
        visual = dict(id='one', name='Гараж', kind='Фон', looks=[look, dict(look, id='other')])
        def prepare(w):
            p = w['projects'][0]
            p['visuals'] = [visual, dict(visual, id='two')]
            for scene in p['scenes']:
                scene['bindings']['one'] = 'old'
        self.modify(prepare)
        body = dict(kind='image', operation='look', projectId=self.project['id'], sceneId=self.scenes[0]['id'],
                    model='gpt-image-2', visualId='one', replaceLookId='old', objectName='Мастерская',
                    objectKind='Фон', lookName='Дневной', description='У ворот', expected=dict(name='Гараж', kind='Фон', look=look))
        def start():
            job_id = self.submit(body | dict(requestId=uid()))['ids'][0]
            public = next(j for j in self.api.get('/api/workspace').json()['workspace']['jobs'] if j['id'] == job_id)
            self.assertEqual(public['lookTarget']['sceneId'], body['sceneId'])
            self.assertEqual(public['sceneId'], '')
            claimed = self.store.claim('test')
            self.assertEqual(claimed['id'], job_id)
            self.assertIn('single clean location plate', claimed['value']['request']['prompt'])
            self.assertIn('Remove all people, animals, and unrelated objects', claimed['value']['request']['prompt'])
            return job_id
        result = dict(image=self.image())
        self.store.finish(start(), 'test', result)
        p = self.store.workspace('owner')['workspace']['projects'][0]
        self.assertEqual([v['name'] for v in p['visuals']], ['Мастерская', 'Гараж'])
        saved, alternate = p['visuals'][0]['looks']
        self.assertEqual((saved['id'], saved['description'], alternate['id']), ('old', 'У ворот', 'other'))
        self.assertEqual([s['bindings']['one'] for s in p['scenes']], ['old', 'old'])
        self.assertEqual(self.api.post('/api/submit', json=body | dict(requestId=uid())).status_code, 409)
        body['expected'] = dict(name='Мастерская', kind='Фон', look=saved)
        pending = start()
        self.modify(lambda w: w['projects'][0]['scenes'][0]['bindings'].pop('one'))
        self.store.finish(pending, 'test', result)
        self.assertEqual(self.store.job(pending)['value']['status'], 'stale')
        body.pop('sceneId')
        pending = self.submit(body | dict(requestId=uid()))['ids'][0]
        self.store.claim('test')
        def remove(w):
            p = w['projects'][0]
            p['visuals'].pop(0)
            for s in p['scenes']: s['bindings'].pop('one', None)
        self.modify(remove)
        self.store.finish(pending, 'test', result)
        self.assertEqual(self.store.job(pending)['value']['status'], 'stale')
        self.assertEqual([v['id'] for v in self.store.workspace('owner')['workspace']['projects'][0]['visuals']], ['two'])

    def test_shared_visual_survives_source_project_deletion_and_uses_saved_edits(self):
        from copy import deepcopy
        from server.studio import key, ref

        origin_id = self.project['id']
        consumer_id = uid()
        folder = dict(id=uid(), name='Сериал 1')
        image = key(self.image())
        original = dict(id='actor', name='Граф', kind='Персонаж', looks=[dict(id='coat', name='Пальто', image=image)])
        source = dict(projectId=origin_id, visualId=original['id'])

        def set_up(workspace):
            workspace['projectFolders'] = [folder]
            origin = workspace['projects'][0]
            origin.update(folderId=folder['id'], visuals=[original])
            consumer = deepcopy(origin) | dict(id=consumer_id, name='Эпизод 02', visuals=[dict(original, id='linked', sharedFrom=source)])
            consumer['scenes'][0]['bindings']['linked'] = 'coat'
            workspace['projects'].append(consumer)

        self.modify(set_up)
        scene_id = self.scenes[0]['id']
        before, shot = self.store.scene('owner', consumer_id, scene_id)
        self.assertEqual(before['folderId'], folder['id'])
        revised = key(self.image())
        self.modify(lambda w: w['projects'][0]['visuals'][0]['looks'][0].update(image=revised))
        after, updated = self.store.scene('owner', consumer_id, scene_id)
        self.assertEqual(after['visuals'][0]['looks'][0]['image'], revised)
        self.assertEqual(updated['revision'], shot['revision'] + 1)
        receipt = self.submit(dict(kind='image', operation='single', model='gpt-image-2', projectId=consumer_id,
                                   sceneIds=[scene_id], requestId=uid()))
        request = self.store.job(receipt['ids'][0])['value']['request']
        self.assertIn(dict(media=ref(revised)), request['images'])
        self.assertNotIn(dict(media=ref(image)), request['images'])

        route = '/api/projects/' + origin_id
        preview = self.api.get(route + '/deletion').json()
        self.assertGreaterEqual(preview['shared'], 1)
        self.assertEqual(self.api.request('DELETE', route, json=dict(token=preview['token'])).status_code, 200)
        survivor, scene = self.store.scene('owner', consumer_id, scene_id)
        self.assertEqual(scene['bindings'], {'linked': 'coat'})
        self.assertNotIn('sharedFrom', survivor['visuals'][0])
        self.assertEqual(survivor['visuals'][0]['looks'][0]['image'], revised)
        self.assertEqual(self.api.get('/api/media/' + ref(revised)['assetId']).status_code, 200)

    def test_folder_library_migrates_saved_episodes_and_survives_their_deletion(self):
        from copy import deepcopy
        from server.studio import key, ref

        folder_id = uid()
        first_id, second_id = self.project['id'], uid()
        young, older = key(self.image()), key(self.image())
        state = self.api.get('/api/workspace').json()
        workspace = state['workspace']
        first = workspace['projects'][0]
        first.update(folderId=folder_id, name='Серия 1', visuals=[
            dict(id='young-actor', name='Милана', kind='Персонаж', looks=[dict(id='young', name='Молодая', image=young)])])
        first['scenes'][0]['bindings'] = {'young-actor': 'young'}
        second = deepcopy(first) | dict(id=second_id, name='Серия 2', visuals=[
            dict(id='older-actor', name='Милана', kind='Персонаж', looks=[dict(id='older', name='Пенсионерка', image=older)])])
        second['scenes'][0]['bindings'] = {'older-actor': 'older'}
        workspace.update(projectFolders=[dict(id=folder_id, name='Приключения Софи')], projects=[first, second])
        with self.store.transaction() as db:
            db.execute("UPDATE workspaces SET document=? WHERE owner='owner'",
                       (json.dumps(workspace, ensure_ascii=False),))

        snapshot = self.api.get('/api/workspace').raise_for_status().json()
        actor, = snapshot['workspace']['projectFolders'][0]['content']['visuals']
        self.assertEqual({look['id'] for look in actor['looks']}, {'young', 'older'})
        self.api.put('/api/workspace', json=snapshot).raise_for_status()
        for project_id, binding in ((first_id, {'young-actor': 'young'}), (second_id, {'older-actor': 'older'})):
            p, scene = self.store.scene('owner', project_id, self.scenes[0]['id'])
            self.assertEqual(scene['bindings'], binding)
            self.assertEqual(p['visuals'][0]['folderVisualId'], actor['id'])
            route = '/api/projects/' + project_id
            deletion = self.api.get(route + '/deletion').raise_for_status().json()
            self.api.request('DELETE', route, json={'token': deletion['token']}).raise_for_status()

        library = self.api.get(f'/api/v1/folders/{folder_id}/library').raise_for_status().json()
        self.assertEqual([look['image'] for look in library['visuals'][0]['looks']], [young, older])
        for image in (young, older):
            self.api.get('/api/media/' + ref(image)['assetId']).raise_for_status()

    def test_new_import_uses_the_workspace_default_and_package_styles(self):
        default = dict(id='cobalt',name='Кобальт',category='custom',subtitle='Тонкая линия',image=self.still)
        self.modify(lambda w: w['prefs'].update(defaultStyle=default))
        pid=uid()
        self.submit(dict(requestId=uid(),kind='analyze',projectId=pid,newProject=dict(id=pid,name='Импорт',mode='adapt'),
                         source='/media/s1-a.mp4',split=False,describe=False))
        imported = self.store.workspace('owner')['workspace']['projects'][-1]
        self.assertEqual((imported['style'], imported['customStyles']), ('cobalt', [default]))
        self.assertEqual(imported['workMode'], 'photo-audio-prompt')

    def test_work_modes_use_the_voice_lane_and_separate_video_references(self):
        from shutil import copyfile
        from server.media import ffmpeg, inspect
        from server.providers import Providers, fal_audio_video_payload, runware_video_payload
        from server.studio import key, ref
        from server.video_models import BY_ID

        self.app.state.vault.save('owner', {'viduKey': 'fixture', 'falKey': 'fixture', 'runwareKey': 'fixture'})
        project = self.project['id']
        shot = self.scenes[0]['id']
        def work_mode(value):
            self.modify(lambda w: w['projects'][0].update(workMode=value))

        self.modify(lambda w: w['projects'][0]['scenes'][0]['keys']['first'].update(image=self.still, chosen=True))
        body = dict(projectId=project, sceneIds=[shot], kind='video', operation='single')
        work_mode('photo-prompt')
        self.assertEqual(self.plan(body | {'model': 'viduq3-turbo', 'speechFirst': True})['count'], 1)
        self.assertEqual(self.api.post('/api/plan', json=body | {
            'model': 'fal-ai/kling-video/v1/pro/ai-avatar', 'inputMode': 'voice',
        }).status_code, 400)

        model = 'fal-ai/kling-video/v1/pro/ai-avatar'
        self.modify(lambda w: w['projects'][0].pop('workMode'))
        legacy = self.plan(body | dict(model=model, inputMode='voice'))
        self.assertEqual(legacy['rows'][0]['speechDelivery'], 'recording')

        work_mode('photo-audio')
        missing = self.plan(body | {'model': model})
        self.assertEqual(missing['count'], 0)
        self.assertIn('«Речь»', missing['rows'][0]['reason'])
        path = self.media.temporary('.wav')
        ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=430:duration=3', path])
        voice_track = key(self.media.save('owner', path))
        self.modify(lambda w: w['projects'][0]['scenes'][0]['mix']['voice'].update(url=voice_track))
        preview = self.plan(body | {'model': model})
        self.assertEqual(preview['rows'][0]['speechDelivery'], 'recording')
        queued = self.submit(body | {'model': model, 'planToken': preview['token'], 'requestId': uid()})
        job = self.store.job(queued['ids'][0])['value']
        driving = job['request']['speechAudio']
        self.assertEqual(driving['audio'], ref(voice_track))
        self.assertEqual((driving['startMs'], driving['endMs']), (0, 3000))
        wav = self.media.source_audio('owner', driving)
        try:
            self.assertEqual(inspect(wav)['durationMs'], 3000)
        finally:
            wav.unlink(missing_ok=True)
        payload = fal_audio_video_payload(BY_ID[model], job['request'], ['photo'], 'recording')
        self.assertEqual(payload, {'image_url': 'photo', 'audio_url': 'recording'})
        from server.routes import plan
        workspace = self.store.workspace('owner')['workspace']
        workspace['jobs'] = []
        styled = workspace['projects'][0]
        styled['style'] = 'watercolor'
        args = dict(body, model=model)
        rows, jobs = plan(workspace, styled, args, {'falKey':'fixture'}, self.store.config, audio_length=lambda _: 5)
        self.assertEqual(rows[0]['speechDelivery'], 'recording')
        self.assertIn('Watercolor', jobs[0]['request']['prompt'])
        self.assertNotIn(styled['scenes'][0]['script'], jobs[0]['request']['prompt'])
        args['model'] = 'minimax/h3-max/lip-sync/image-to-video'
        rows, jobs = plan(workspace, styled, args, {'falKey':'fixture'}, self.store.config, audio_length=lambda _: 5)
        self.assertFalse(jobs)
        self.assertTrue(rows[0]['needsVisualKeyframe'])
        styled['scenes'][0]['keys']['first']['appearance'] = dict(image=self.still, refs=[], style='watercolor')
        rows, jobs = plan(workspace, styled, args, {'falKey':'fixture'}, self.store.config, audio_length=lambda _: 5)
        self.assertEqual(rows[0]['reason'], '')
        self.assertEqual(jobs[0]['request']['prompt'], '')
        def edit_effects(w):
            project = w['projects'][0]
            project['audioMuted'] = {'effects': True}
            shot = project['scenes'][0]
            shot['mix']['origin']['muted'] = True
            shot['mix']['music']['url'] = '/media/s1-a.mp4'
        self.modify(edit_effects)
        engine = Providers(self.store, self.media, self.app.state.vault)
        engine.check_video_speech('owner', job)
        self.api.post('/api/jobs/' + job['id'] + '/cancel', json={})

        work_mode('photo-audio-prompt')
        self.assertEqual(self.plan(body | {'model': 'viduq4-preview-audio'})['count'], 1)
        work_mode('photo-video-prompt')
        video_only = self.plan(body | {'model': 'fal-ai/wan/v2.7/reference-to-video'})
        self.assertEqual(video_only['count'], 1)
        self.assertNotIn('speechDelivery', video_only['rows'][0])

        work_mode('photo-audio-video-prompt')
        model = 'bytedance/seedance-2.0/fast/reference-to-video'
        preview = self.plan(body | {'model': model, 'seconds': 5, 'audio': False})
        self.assertEqual(preview['rows'][0]['seconds'], 5)
        self.assertEqual(preview['rows'][0]['speechDelivery'], 'reference')
        self.assertEqual(preview['count'], 1)
        queued = self.submit(body | {'model': model, 'seconds': 5, 'audio': False,
                                     'planToken': preview['token'], 'requestId': uid()})
        request = self.store.job(queued['ids'][0])['value']['request']
        self.assertEqual(request['referenceAudio'], driving)
        self.assertEqual(request['referenceVideo'], dict(video=ref('/media/s1-a.mp4'), startMs=0, endMs=3000))
        self.assertNotIn('speechAudio', request)
        payload = fal_audio_video_payload(BY_ID[model], request, ['photo'], 'recording', 'clip')
        self.assertIs(payload['generate_audio'], False)
        self.assertEqual((payload['image_urls'], payload['audio_urls'], payload['video_urls'], payload['duration']),
                         (['photo'], ['recording'], ['clip'], '5'))
        self.assertIn('@Audio1', payload['prompt'])
        runware = runware_video_payload(BY_ID['bytedance:seedance@2.0-fast-refs'], request, ['photo'],
                                        audio_id='recording', video_id='clip')
        self.assertEqual(runware['inputs'], {'referenceImages': ['photo'], 'referenceVideos': ['clip'],
                                             'referenceAudios': ['recording']})
        self.assertEqual(runware['duration'], 5)
        self.api.post('/api/jobs/' + queued['ids'][0] + '/cancel', json={})

        work_mode('photo-audio-prompt')
        def remove_voice(w):
            clip = w['projects'][0]['scenes'][0]
            clip['mix']['voice']['url'] = ''
            clip['dialogue'] = dict(status='no_speech', language='ru', edited=True, cues=[])
        self.modify(remove_voice)
        silent = self.plan(body | {'model': model, 'seconds': 5})
        self.assertEqual(silent['count'], 1)
        no_voice = self.submit(body | {'model': model, 'seconds': 5, 'planToken': silent['token'], 'requestId': uid()})
        silent_row = self.store.claim('picture')
        self.assertEqual(silent_row['id'], no_voice['ids'][0])
        self.assertNotIn('referenceAudio', silent_row['value']['request'])
        path = self.media.temporary('.mp4')
        copyfile(self.media.config.root / 'public/media/s1-a.mp4', path)
        self.store.finish(silent_row['id'], 'picture', {'take': {
            'video': self.media.save('owner', path), 'poster': self.image(), 'durationMs': 5000, 'hasAudio': True,
        }})
        _, fresh = self.store.scene('owner', project, shot)
        self.assertFalse(fresh.get('muteTake', False))

    def test_runware_reference_dimensions_and_duration_match_photo_audio_prompt(self):
        from server.providers import runware_video_payload
        from server.routes import plan
        from server.video_models import BY_ID

        project = self.project | {'workMode': 'photo-audio-prompt', 'aspectRatio': '9:16', 'resolution': '768p'}
        shot = project['scenes'][0]
        shot.update(script='Лида — Подожди меня.', seconds=6)
        shot['keys']['first'].update(image=self.still, chosen=True)
        shot['mix']['voice']['url'] = 'srv:' + uid()
        workspace = {'jobs': []}
        settings = {'runwareKey': 'fixture'}
        body = dict(kind='video', operation='single', sceneIds=[shot['id']], model='minimax:h3@max-refs')
        rows, jobs = plan(workspace, project, body, settings, self.store.config, audio_length=lambda _: 6)
        self.assertEqual(rows[0]['speechDelivery'], 'reference')
        request = jobs[0]['request']
        self.assertEqual(request['referenceAudio']['endMs'], 6000)
        model = BY_ID[body['model']]
        for size, ratio, dims in [('768p', '9:16', (768, 1344)), ('480p', '16:9', (832, 480))]:
            payload = runware_video_payload(model, request | {'resolution': size, 'aspectRatio': ratio},
                                            ['photo'], audio_id='speech')
            self.assertNotIn('resolution', payload)
            self.assertEqual((payload['width'], payload['height']), dims)
            self.assertEqual(payload['inputs'], {'referenceImages': ['photo'], 'referenceAudios': ['speech']})

        shot['seconds'] = 16
        rows, jobs = plan(workspace, project, body | {'model': 'heygen:video@1.0-refs'}, settings, self.store.config,
                          audio_length=lambda _: 6)
        self.assertEqual(rows[0]['maxSeconds'], 15)
        self.assertIn('максимум 15 с', rows[0]['reason'])
        self.assertFalse(jobs)
        self.assertEqual(BY_ID['heygen:video@1.0']['maxSeconds'], 30)

    def test_runware_wan_uses_supported_frame_sizes_with_both_input_contracts(self):
        from server.providers import runware_video_payload
        from server.video_models import BY_ID

        presets = {'480p': (832, 480), '720p': (1280, 720), '1080p': (1920, 1080)}
        for provider_id in ('alibaba:wan@3.0', 'alibaba:wan@3.0-prime'):
            for mode in ('text-to-video', 'frames-to-video', 'reference-to-video'):
                reference = mode == 'reference-to-video'
                model = BY_ID[provider_id + ('-refs' if reference else '')]
                for resolution, landscape in presets.items():
                    for ratio, dimensions in (('16:9', landscape), ('9:16', landscape[::-1])):
                        with self.subTest(model=provider_id, mode=mode, resolution=resolution, ratio=ratio):
                            request = dict(prompt='Keep the requested dialogue.', resolution=resolution,
                                           aspectRatio=ratio, mode=mode, durationMs=4000)
                            images = [] if mode == 'text-to-video' else ['photo']
                            body = runware_video_payload(model, request, images, audio_id='speech' if reference else None)
                            self.assertEqual(body['model'], provider_id)
                            self.assertEqual((body['width'], body['height']), dimensions)
                            self.assertNotIn('resolution', body)
                            self.assertEqual(body['positivePrompt'], request['prompt'])
                            if reference:
                                self.assertEqual(body['inputs'], {'referenceImages': ['photo'], 'referenceAudios': ['speech']})

    def test_native_portrait_presets_follow_runware_input_modes(self):
        from server.providers import runware_video_payload
        from server.video_models import BY_ID

        request = dict(prompt='Keep the original direction.', durationMs=6000, aspectRatio='9:16')
        cases = [
            ('bfl:flux@3-video', 'text-to-video', '720p', (704, 1280)),
            ('prunaai:p-video@2', 'text-to-video', '1080p', (1088, 1920)),
            ('lightricks:ltx@2.3', 'text-to-video', '1080p', (1088, 1920)),
            ('xai:grok-imagine@video-1.5', 'text-to-video', '1080p', (1072, 1904)),
            ('bytedance:seedance@2.0-fast-refs', 'reference-to-video', '480p', (496, 864)),
            ('bytedance:seedance@2.5-refs', 'reference-to-video', '480p', (480, 854)),
            ('prunaai:p-video@2-pro-refs', 'reference-to-video', '768p', (768, 1344)),
            ('heygen:video@1.0-refs', 'reference-to-video', '1440p', (1632, 2856)),
        ]
        for model, mode, resolution, size in cases:
            with self.subTest(model=model):
                images = ['photo'] if mode == 'reference-to-video' else []
                native = runware_video_payload(BY_ID[model], request | dict(mode=mode, resolution=resolution), images)
                self.assertEqual((native['width'], native['height']), size)
                self.assertNotIn('resolution', native)
                self.assertEqual(native['positivePrompt'], request['prompt'])
        for model in ('bytedance:seedance@2.5', 'minimax:h3@max', 'prunaai:p-video@2-pro', 'google:3@2'):
            with self.subTest(model=model):
                resolution = BY_ID[model]['resolutions'][0]
                native = runware_video_payload(BY_ID[model], request | dict(mode='frames-to-video', resolution=resolution), ['photo'])
                self.assertNotIn('width', native)
                self.assertEqual(native['resolution'], resolution)

    def test_fal_veo_sends_aspect_ratio_to_text_single_and_paired_endpoints(self):
        from server.providers import fal_frame_payload, fal_video_endpoint
        from server.video_models import BY_ID

        for root in ('fal-ai/veo3.1', 'fal-ai/veo3.1/fast'):
            model = BY_ID[root + '/first-last-frame-to-video']
            for frame_urls, path, fields in (([], '', {}),
                                             (['first'], '/image-to-video', {'image_url': 'first'}),
                                             (['first', 'last'], '/first-last-frame-to-video',
                                              {'first_frame_url': 'first', 'last_frame_url': 'last'})):
                with self.subTest(model=root, inputs=frame_urls):
                    request = dict(prompt='Original.', resolution='2160p', durationMs=8000, images=frame_urls,
                                   mode='frames-to-video' if frame_urls else 'text-to-video', aspectRatio='9:16')
                    self.assertEqual(fal_video_endpoint(model, request), root + path)
                    self.assertEqual(fal_frame_payload(model, request, frame_urls),
                                     dict(prompt='Original.', aspect_ratio='9:16', resolution='4k', duration='8s', **fields))

    def test_vidu_frame_and_reference_parameters_follow_the_selected_endpoint(self):
        from server.providers import vidu_video_payload
        from server.video_models import BY_ID

        q3 = BY_ID['viduq3-turbo']
        self.assertNotIn('text-to-video', BY_ID['viduq3-pro-fast']['modes'])
        request = dict(prompt='Original.', resolution='720p', durationMs=2000, mode='frames-to-video', aspectRatio='9:16')
        route, native = vidu_video_payload(q3, request, ['start'], 'job')
        self.assertEqual((route, native['is_rec'], native['duration']), ('img2video', False, 2))
        self.assertNotIn('aspect_ratio', native)
        route, native = vidu_video_payload(q3, request, ['start', 'end'], 'job')
        self.assertEqual((route, native['images']), ('start-end2video', ['start', 'end']))
        route, native = vidu_video_payload(q3, request | {'endOnly': True}, ['end'], 'job')
        self.assertEqual((route, native['duration'], native['aspect_ratio']), ('reference2video', 3, '9:16'))
        route, native = vidu_video_payload(BY_ID['viduq4-preview-audio'], request | dict(mode='reference-to-video', durationMs=5000),
                                          ['photo'], 'job', ['speech.mp3'])
        self.assertEqual((route, native['images'], native['sounds'], native['audio'], native['aspect_ratio']),
                         ('reference2video', ['photo'], ['speech.mp3'], True, '9:16'))

    def test_model_audio_in_single_and_batch_video_plans(self):
        from server.routes import plan, plan_token

        self.project.update(workMode='photo-prompt')
        for shot in self.scenes:
            shot['keys']['first'].update(image=self.still, chosen=True)
            shot['script'] = 'The runners cross the puddle. Their footsteps splash.'
        settings = {'viduKey': 'fixture', 'runwareKey': 'fixture'}
        for operation in ('single', 'batch'):
            body = self.batch('video') | dict(model='viduq4-preview', operation=operation)
            if operation == 'single':
                body['sceneIds'] = [self.scenes[0]['id']]
            tokens = set()
            for choice, expected in (({}, True), ({'audio': False}, False), ({'audio': True}, True)):
                with self.subTest(operation=operation, audio=choice):
                    rows, jobs = plan({'jobs': []}, self.project, body | choice, settings, self.store.config)
                    self.assertEqual(len(jobs), 1 if operation == 'single' else 2, rows)
                    self.assertTrue(all(job['request']['audio'] is expected and job['spec']['audio'] is expected for job in jobs))
                    self.assertTrue(all('footsteps splash' in job['request']['prompt'] for job in jobs))
                    tokens.add(plan_token(rows, jobs))
            self.assertEqual(len(tokens), 2)

    def test_model_audio_uses_provider_fields_and_matching_prices(self):
        from server.providers import fal_frame_payload, quote, runware_video_payload, vidu_video_payload
        from server.video_models import BY_ID

        request = dict(prompt='Steps and splashes', resolution='720p', durationMs=4000, mode='frames-to-video')
        for enabled in (False, True):
            native = request | {'audio': enabled}
            veo = BY_ID['google:3@3']
            payload = runware_video_payload(veo, native, ['photo'])
            self.assertIs(payload['providerSettings']['google']['generateAudio'], enabled)
            price = quote('video', native | {'model': veo['id'], 'images': ['photo']}, {'runwareKey': 'fixture'})
            self.assertEqual(price['amount'], .40 if enabled else .32)
            fal = BY_ID['fal-ai/veo3.1/first-last-frame-to-video']
            self.assertIs(fal_frame_payload(fal, native, ['first', 'last'])['generate_audio'], enabled)
            kling = BY_ID['klingai:kling-video@3-pro']
            payload = runware_video_payload(kling, native | {'resolution': '1080p'}, ['photo'])
            self.assertIs(payload['providerSettings']['klingai']['sound'], enabled)
            seedance = BY_ID['bytedance:seedance@2.5-refs'] | {'runwareSettings': {'keep': True}}
            payload = runware_video_payload(seedance, native | {'mode': 'reference-to-video'}, ['photo'], audio_id='voice')
            self.assertEqual(payload['settings'], {'keep': True, 'audio': enabled})
            self.assertEqual(payload['inputs']['referenceAudios'], ['voice'])
            self.assertEqual(seedance['runwareSettings'], {'keep': True})
            self.assertIs(vidu_video_payload(BY_ID['viduq4-preview'], native, ['photo'], 'job')[1]['audio'], enabled)
        motion = BY_ID['klingai:kling-video@3-pro-refs']
        payload = runware_video_payload(motion, request | {'audio': True, 'mode': 'reference-to-video'}, ['photo'], video_id='clip')
        self.assertEqual(payload['providerSettings']['klingai'], {'characterOrientation': 'video', 'keepOriginalSound': False})

    def test_model_audio_off_saves_provider_video_without_audio_or_picture_changes(self):
        from unittest.mock import Mock
        from server.media import ffmpeg, inspect
        from server.providers import Providers

        path = self.media.temporary('.mp4')
        ffmpeg(['-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=24', '-f', 'lavfi', '-i', 'sine=frequency=440',
                '-t', 1, '-c:v', 'libx264', '-c:a', 'aac', path])
        hashes = ffmpeg(['-i', path, '-map', '0:v:0', '-f', 'framemd5', 'pipe:1'])
        self.assertTrue(inspect(path)['hasAudio'])
        provider = Providers(self.store, self.media, self.app.state.vault)
        context = Mock()
        context.state.return_value = dict(provider='runware', revision=1,
                                          request=dict(model='minimax:h3@max', durationMs=1000, audio=False))
        take = provider.video_result({'id': 'fixture', 'owner': 'owner'}, context, path)['take']
        saved = self.media.path('owner', take['video'])
        self.assertFalse(take['hasAudio'])
        self.assertFalse(inspect(saved)['hasAudio'])
        self.assertEqual(take['durationMs'], 1000)
        self.assertEqual(ffmpeg(['-i', saved, '-map', '0:v:0', '-f', 'framemd5', 'pipe:1']), hashes)

    def test_vidu_mp3_limit_trims_only_silence_before_a_paid_video_request(self):
        import base64
        import httpx
        from server.media import VIDU_MP3_FRAME_MS, ffmpeg, inspect, mp3_packet_duration_ms
        from server.providers import Providers
        from server.studio import key
        from server.worker import Context, Worker

        def recording(seconds):
            path = self.media.temporary('.wav')
            ffmpeg(['-f', 'lavfi', '-i', f'sine=sample_rate=48000:duration={seconds}', '-af', 'apad', '-t', 12, path])
            return self.media.save('owner', path)

        silent_tail, audible_tail = recording(11.5), recording(12)

        def prepare(workspace):
            project = workspace['projects'][0]
            project.update(aspectRatio='9:16', workMode='photo-audio-prompt')
            for shot, track in zip(project['scenes'], (silent_tail, audible_tail)):
                shot.update(seconds=12, script='Лида — Подожди меня.')
                shot['keys']['first'].update(image=self.still, chosen=True)
                shot['mix']['voice']['url'] = key(track)

        self.modify(prepare)
        vault = self.app.state.vault
        provider = Providers(self.store, self.media, vault)
        worker = Worker(self.store, self.media, provider, vault)
        body = self.batch('video') | dict(operation='single', model='viduq4-preview-audio', resolution='540p')
        invalid = self.submit(body | dict(sceneIds=[self.scenes[1]['id']], requestId=uid()))['ids'][0]
        row = self.store.claim('audible')
        with patch.object(provider, 'request') as paid:
            with self.assertRaisesRegex(ValueError, 'В конце записи есть звук') as error:
                provider.generate(row, Context(worker, row))
            paid.assert_not_called()
        self.store.patch_job(invalid, {'status': 'error', 'error': str(error.exception)}, 'audible')
        self.assertFalse(self.api.get('/api/v1/jobs/' + invalid).json()['blocksGeneration'])

        valid = self.submit(body | dict(sceneIds=[self.scenes[0]['id']], requestId=uid()))['ids'][0]
        row = self.store.claim('silent')
        acknowledgement = httpx.Response(200, json={'task_id': 'accepted'})
        with patch.object(provider, 'request', return_value=acknowledgement) as paid, patch.object(provider, 'poll'):
            provider.generate(row, Context(worker, row))
        paid.assert_called_once()
        sent = paid.call_args.kwargs['json']
        self.assertEqual((sent['duration'], sent['payload']), (12, valid))
        (sound,) = sent['sounds']
        self.assertTrue(sound.startswith('data:video/mp3;base64,'))
        encoded = self.media.temporary('.mp3')
        encoded.write_bytes(base64.b64decode(sound.split(',', 1)[1]))
        packet_ms = mp3_packet_duration_ms(encoded)
        self.assertLessEqual(packet_ms + VIDU_MP3_FRAME_MS, 12000)
        self.assertGreaterEqual(packet_ms, 11900)
        self.assertEqual(inspect(self.media.path('owner', silent_tail))['durationMs'], 12000)
        self.assertEqual(self.store.scene('owner', self.project['id'], self.scenes[0]['id'])[1]['seconds'], 12)

    def test_runware_wan_rejects_the_wrong_aspect_ratio_before_mounting_the_take(self):
        import httpx
        from server.media import ffmpeg
        from server.providers import RUNWARE, Providers
        from server.studio import key
        from server.worker import Context, Worker

        vault = self.app.state.vault
        vault.save('owner', {'runwareKey': 'fixture'})
        speech = self.media.temporary('.wav')
        ffmpeg(['-f', 'lavfi', '-i', 'sine=duration=4', speech])
        track = key(self.media.save('owner', speech))

        def prepare(workspace):
            project = workspace['projects'][0]
            project.update(aspectRatio='9:16', workMode='photo-audio-prompt')
            shot = project['scenes'][0]
            shot.update(seconds=4, script='Лида — Подожди меня.')
            shot['keys']['first'].update(image=self.still, chosen=True)
            shot['mix']['voice']['url'] = track

        self.modify(prepare)
        body = dict(kind='video', operation='single', projectId=self.project['id'], sceneIds=[self.scenes[0]['id']],
                    model='alibaba:wan@3.0-refs', resolution='480p', requestId=uid())
        job_id = self.submit(body)['ids'][0]
        provider = Providers(self.store, self.media, vault)
        row = self.store.claim('wan')
        context = Context(Worker(self.store, self.media, provider, vault), row)
        horizontal = self.media.temporary('.mp4')
        ffmpeg(['-f', 'lavfi', '-i', 'color=s=854x480:d=0.2:r=25', '-c:v', 'libx264', horizontal])

        def generate(method, url, *, json, **kwargs):
            self.assertEqual((method, url), ('POST', RUNWARE))
            native, = json
            self.assertEqual(native['taskType'], 'videoInference')
            self.assertEqual((native['width'], native['height']), (480, 832))
            self.assertNotIn('resolution', native)
            self.assertEqual(context.state()['expectedVideoSize'], [480, 832])
            return httpx.Response(200, json={'data': [{'taskUUID': native['taskUUID'], 'videoURL': 'https://example.invalid/horizontal.mp4'}]})

        with patch.object(provider, 'request', side_effect=generate) as sent, \
             patch.object(provider, 'runware_upload', return_value=uid()), \
             patch.object(self.media, 'download', return_value=horizontal):
            with self.assertRaisesRegex(ValueError, '854×480.*480×832') as error:
                provider.generate(row, context)
            sent.assert_called_once()
        self.store.patch_job(job_id, {'status': 'error', 'error': str(error.exception)}, 'wan')
        job = self.api.get('/api/jobs/' + job_id).json()
        self.assertTrue(job['resultRejected'])
        self.assertFalse(job['blocksGeneration'])
        self.assertEqual(self.store.scene('owner', self.project['id'], self.scenes[0]['id'])[1]['takes'], [])

    def test_h3_max_labels_reference_roles_and_anchors_fal_opening(self):
        from server.providers import fal_audio_video_payload, runware_video_payload
        from server.routes import plan
        from server.studio import ref
        from server.video_models import BY_ID

        character = dict(id=uid(), kind='Персонаж', name='Лида', looks=[dict(id=uid(), name='Летний образ', image='srv:' + uid())])
        location = dict(id=uid(), kind='Фон', name='Причал', looks=[dict(id=uid(), name='Вечер', image='srv:' + uid())])
        project = self.project | dict(workMode='photo-audio-prompt', visuals=[character, location])
        shot = project['scenes'][0]
        text = 'Лида оборачивается к подруге.\nЛида — Подожди меня.'
        shot.update(script=text, seconds=5, bindings={v['id']: v['looks'][0]['id'] for v in project['visuals']})
        shot['keys']['first'].update(image=self.still, chosen=True)
        shot['mix']['voice']['url'] = 'srv:' + uid()
        body = dict(kind='video', operation='single', sceneIds=[shot['id']], resolution='480p')
        settings = {'runwareKey': 'fixture', 'falKey': 'fixture'}

        def request(model):
            rows, jobs = plan({'jobs': []}, project, body | {'model': model}, settings, self.store.config,
                              audio_length=lambda _: 4)
            self.assertEqual(rows[0]['speechDelivery'], 'reference')
            self.assertEqual(len(jobs), 1, rows[0]['reason'])
            self.assertEqual(jobs[0]['spec']['script'], text)
            native = jobs[0]['request']
            self.assertTrue(native['prompt'].endswith(text))
            self.assertEqual(native['referenceAudio']['endMs'], 4000)
            self.assertEqual(native['images'], [{'media': ref(self.still)}])
            return native

        model = 'minimax:h3@max-refs'
        native = request(model)
        self.assertIn('Use Image 1 for the opening composition', native['prompt'])
        self.assertIn('Use Image 2 for the identity and wardrobe of Лида.', native['prompt'])
        self.assertIn('Use Image 3 for the location and background of Причал.', native['prompt'])
        self.assertIn('Keep the specified location throughout the shot', native['prompt'])
        self.assertNotIn('anchorOpening', native)
        payload = runware_video_payload(BY_ID[model], native, ['opening'], visual_refs=['character', 'location'],
                                        audio_id='speech')
        self.assertEqual(payload['inputs'], {'referenceImages': ['opening', 'character', 'location'],
                                             'referenceAudios': ['speech']})

        model = 'minimax/h3-max/reference-to-video'
        native = request(model)
        self.assertIn('Open on the supplied first frame', native['prompt'])
        self.assertIn('Use Image 1 for the identity and wardrobe of Лида.', native['prompt'])
        self.assertIn('Use Image 2 for the location and background of Причал.', native['prompt'])
        payload = fal_audio_video_payload(BY_ID[model], native, ['opening', 'character', 'location'], 'speech')
        self.assertEqual(payload['image_url'], 'opening')
        self.assertEqual(payload['reference_image_urls'], ['character', 'location'])
        self.assertEqual(payload['reference_audio_urls'], ['speech'])
        self.assertEqual(payload['prompt_expansion_mode'], 'disabled')

        shot['bindings'] = {}
        native = request(model)
        self.assertNotIn('anchorOpening', native)
        payload = fal_audio_video_payload(BY_ID[model], native, ['opening'], 'speech')
        self.assertEqual(payload['reference_image_urls'], ['opening'])
        self.assertNotIn('image_url', payload)

    def test_h3_video_modes_keep_picture_speech_source_and_dialogue_in_their_fields(self):
        from server.routes import plan
        from server.studio import ref
        project, shot = self.project, self.scenes[0]
        shot.update(script='Дождь идёт.', scriptFormat='action', seconds=6,
                    dialogue=dict(edited=True, language='ru', cues=[dict(kind='speech', speaker='off', character='Лида',
                                  text='Слышишь?', start=1, end=2, language='ru')]))
        shot['keys']['first'].update(image=self.still, chosen=True)
        shot['mix']['voice'].update(url='/media/station.wav', offset=.5)
        body = dict(kind='video', operation='single', sceneIds=[shot['id']])
        settings = dict(runwareKey='test', falKey='test')
        for mode, model, audio_field in [
                ('photo-prompt', 'minimax:h3@max-refs', None),
                ('photo-audio', 'minimax/h3-max/lip-sync/image-to-video', 'speechAudio'),
                ('photo-audio-prompt', 'minimax/h3-max/reference-to-video', 'referenceAudio'),
                ('photo-video-prompt', 'minimax:h3@max-refs', None),
                ('photo-audio-video-prompt', 'minimax/h3-max/reference-to-video', 'referenceAudio')]:
            with self.subTest(mode=mode):
                project['workMode'] = mode
                rows, jobs = plan({'jobs': []}, project, body | dict(model=model), settings, self.store.config, audio_length=lambda _: 6)
                self.assertEqual(rows[0]['reason'], '')
                request = jobs[0]['request']
                self.assertEqual(request['images'], [dict(media=ref(self.still))])
                self.assertEqual(bool(request.get('referenceVideo')), 'video' in mode)
                self.assertEqual(set(request) & {'speechAudio', 'referenceAudio'}, {audio_field} if audio_field else set())
                if audio_field:
                    self.assertEqual(request[audio_field], dict(audio=ref('/media/station.wav'), startMs=500, endMs=6000))
                self.assertEqual('Слышишь?' in request['prompt'], audio_field is None)
                if audio_field == 'referenceAudio':
                    self.assertIn('words and pauses in the supplied recording', request['prompt'])
                    rows, jobs = plan({'jobs': []}, project | dict(audioMuted={'voice': True}), body | dict(model=model),
                                      settings, self.store.config, audio_length=lambda _: 6)
                    self.assertEqual(rows[0]['reason'], '')
                    self.assertNotIn('referenceAudio', jobs[0]['request'])
                    self.assertIn('Слышишь?', jobs[0]['request']['prompt'])

    def test_h3_hosted_keyframes_reference_numbers_and_capacity(self):
        from server.providers import fal_audio_video_payload, runware_video_payload
        from server.routes import plan
        from server.studio import key
        from server.video_models import BY_ID
        project, shot = self.project, self.scenes[0]
        project['workMode'] = 'photo-prompt'
        shot.update(script='Look out the window.', seconds=6)
        shot['keys']['first'].update(image='/media/first.webp', chosen=True)
        shot['keys']['last'].update(image='/media/last.webp', chosen=True)
        shot['middleKeys'] = [dict(id=uid(), at=2.5, image='/media/middle.webp',
                                   references=[dict(image='/media/glass.webp', label='стекло')])]
        shot['frameReferences'] = [dict(target='last', image='/media/light.webp', label='блик')]
        settings = {'falKey': 'test', 'runwareKey': 'test'}

        def planned(model, resolution):
            body = dict(kind='video', operation='single', model=model, sceneIds=[shot['id']], resolution=resolution)
            return plan({'jobs': []}, project, body, settings, self.store.config)

        fal = 'minimax/h3-max/reference-to-video'
        for resolution in ('480p', '1080p'):
            rows, jobs = planned(fal, resolution)
            self.assertEqual(rows[0]['reason'], '')
            req = jobs[0]['request']
            images = [key(item['media']) for item in req['images'] + req['visualReferences']]
            wire = fal_audio_video_payload(BY_ID[fal], req, images)
            self.assertEqual((wire['image_url'], wire['end_image_url']), ('/media/first.webp','/media/last.webp'))
            if resolution == '480p':
                self.assertEqual((wire['middle_image_url'],wire['middle_frame_time']), ('/media/middle.webp',2.5))
                self.assertEqual(wire['reference_image_urls'], ['/media/light.webp','/media/glass.webp'])
                self.assertIn('At 2.5s use Image 2 for стекло', req['prompt'])
            else:
                self.assertNotIn('middle_image_url', wire)
                self.assertEqual(wire['reference_image_urls'], ['/media/middle.webp','/media/light.webp','/media/glass.webp'])
                self.assertIn('At 6s use Image 2 for блик', req['prompt'])
        for i in range(7):
            shot['frameReferences'].append(dict(target='scene', image=f'/media/extra-{i}.webp', label=str(i)))
        self.assertEqual(len(planned(fal, '480p')[1]), 1)
        self.assertTrue(planned(fal, '1080p')[0][0]['reason'])
        shot['middleKeys'] = []
        shot['keys']['last'].update(chosen=False, image='')
        for model, resolution in [('minimax:h3@0-refs','768p'), ('minimax:h3@max-refs','480p')]:
            rows, jobs = planned(model, resolution)
            self.assertEqual(rows[0]['reason'], '')
            req = jobs[0]['request']
            wire = runware_video_payload(BY_ID[model], req, ['first'], visual_refs=[key(item['media']) for item in req['visualReferences']])
            self.assertEqual(len(wire['inputs']['referenceImages']), 9)
            self.assertIn('At 6s use Image 9 for блик', req['prompt'])
            shot['frameReferences'].append(dict(target='last', image='/media/extra.webp', label='края'))
            self.assertTrue(planned(model, resolution)[0][0]['reason'])
            shot['frameReferences'].pop()

    def test_h3_base_alignment_end_frame_and_authored_sound(self):
        from server.runpod_video import workflow
        from server.studio import native_request, plan_spec
        from server.video_models import RUNPOD_H3
        project, shot = self.project, self.scenes[0]
        project['workMode'] = 'photo-prompt'
        project['resolution'] = '480p'
        shot.update(seconds=6, scriptFormat='action', script='Motion: Go left. Sound: silence. Camera: Hold.\nMusic:\nSolo piano.')
        for first, last in [(False, False), (True, False), (False, True), (True, True)]:
            with self.subTest(first=first, last=last):
                for side, chosen in [('first', first), ('last', last)]:
                    shot['keys'][side].update(image=self.still if chosen else '', chosen=chosen)
                spec = plan_spec(project, shot, 'video', RUNPOD_H3, mode='frames')
                request = native_request(project, shot, spec)
                prompt = request['prompt']
                header = prompt.splitlines()[0]
                if last:
                    self.assertTrue(header.startswith('How the reference pictures align'))
                    self.assertIn('6.00-second mark', header)
                elif first:
                    self.assertTrue(header.startswith('For the target video, at 0.00 seconds'))
                else:
                    self.assertTrue(header.startswith('integrated_multimodal_description:'))
                self.assertIn('Camera: Hold.', prompt)
                self.assertIn('overall_soundscape: silence.', prompt)
                self.assertIn('non_diegetic_music: Solo piano.', prompt)
                graph, _ = workflow(request, ['first.jpg'] * int(first) + ['last.jpg'] * int(last))
                if last:
                    guide = graph[graph['7']['inputs']['conditioning'][0]]
                    self.assertEqual(guide['inputs']['frame_idx'], 143)
                    self.assertEqual(graph[guide['inputs']['image'][0]]['inputs']['image'], 'last.jpg')

    def test_directors_receive_attached_sound_and_model_scoped_prompt(self):
        from unittest.mock import Mock
        from server.prompts import prompt_text
        from server.sound_design import score_story, story_snapshot
        project, shot = self.project, self.scenes[0]
        shot['folderSounds'] = [dict(name='Шаг на гравии', role='effect', at=1, url='/media/station.wav')]
        story = story_snapshot(project)
        context, engine = Mock(), Mock()
        context.state.return_value = {}
        engine.vault.read.return_value = {}
        def observe(*args, **kwargs):
            data = json.loads(args[-1]['prompt'])
            self.assertEqual(data['shots'][0]['providedSounds'], [dict(name='Шаг на гравии', role='effect', at=1)])
            self.assertEqual(data['shots'][1]['providedSounds'], [])
            raise LookupError('observed')
        with patch('server.sound_design.director_call', side_effect=observe), self.assertRaisesRegex(LookupError, 'observed'):
            score_story({'owner':'owner'}, context, engine, {'story':story})
        settings = dict(_studio={'models': {'copy': {'nativeId':'native'}}},
                        promptOverrides={'look-character': {'native':'native text', '':'global text'}})
        self.assertEqual(prompt_text(settings, 'look-character', 'default', 'copy'), 'native text')
        settings['promptOverrides']['look-character']['copy'] = 'profile text'
        self.assertEqual(prompt_text(settings, 'look-character', 'default', 'copy'), 'profile text')

    def test_effects_only_ignore_speech_settings_and_keep_project_language(self):
        def setup(w):
            p = w['projects'][0]
            p.update(workMode='photo-prompt', voiceLanguage='ja')
            p['scenes'][0]['script'] = 'Стучит дождь.'
        self.modify(setup)
        self.app.state.vault.save('owner', {'falKey': 'test'})
        body = dict(kind='voiceover', operation='batch', projectId=self.project['id'], sceneIds=[self.scenes[0]['id']],
                    speech=False, ambience=True, music=False, speechSource='mounted', speechModel='unused-profile',
                    speechCharacter='unused', targetLanguage='en', ambiencePrompt='Rain on glass')
        plan = self.plan(body)
        self.assertEqual([row['stage'] for row in plan['rows']], ['ambience'])
        receipt = self.submit(body | dict(requestId=uid(), planToken=plan['token']))
        job = self.store.job(receipt['ids'][0])['value']
        self.assertEqual(job['request']['prompt'], 'Rain on glass')
        self.assertNotIn('synthesis', job['request'])
        self.assertEqual(self.api.get('/api/workspace').json()['workspace']['projects'][0]['voiceLanguage'], 'ja')

    def test_runware_audio_plan_covers_speech_with_supported_frames_and_limits(self):
        import wave
        from server.media import ffmpeg
        from server.providers import runware_video_payload
        from server.routes import plan
        from server.studio import key
        from server.video_models import BY_ID, LTX_AUDIO_MODEL

        project = self.project | {'workMode': 'photo-audio-prompt'}
        shot = project['scenes'][0]
        shot.update(script='Лида говорит у окна.', seconds=4)
        shot['keys']['first'].update(image=self.still, chosen=True)
        path = self.media.temporary('.wav')
        ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=430:duration=5', path])
        shot['mix']['voice'].update(url=key(self.media.save('owner', path)), offset=.5)
        body = dict(kind='video', operation='single', sceneIds=[shot['id']], model=LTX_AUDIO_MODEL, resolution='720p')
        settings = {'runwareKey': 'fixture'}

        rows, jobs = plan({'jobs': []}, project, body, settings, self.store.config, audio_length=lambda _: 4.5)
        self.assertEqual((rows[0]['seconds'], rows[0]['voiceSeconds'], rows[0]['quote']['amount']), (4.201, 4, .168))
        request = jobs[0]['request']
        self.assertEqual((request['durationMs'], request['minSpeechMs']), (4000, 4000))
        model = BY_ID[LTX_AUDIO_MODEL]
        for ms, frames in [(1000, 25), (3880, 97), (4000, 105), (4520, 113), (19880, 497)]:
            payload = runware_video_payload(model, request | {'durationMs': ms}, ['photo'],
                                            audio_id='speech', image_size=(720, 1280))
            self.assertEqual(payload['fps'], 25)
            self.assertEqual(int(payload['duration'] * payload['fps']), frames)
            self.assertGreaterEqual(frames * 40, ms)
            self.assertLessEqual(payload['duration'], 20)
            self.assertEqual(payload['inputs']['audio'], 'speech')

        speech = request['speechAudio']
        exact = self.media.source_audio('owner', speech)
        padded = self.media.source_audio('owner', speech, pad_to_ms=4201)
        try:
            with wave.open(str(exact)) as original, wave.open(str(padded)) as upload:
                self.assertEqual(upload.getnframes(), 4201 * 48)
                self.assertEqual(upload.readframes(4000 * 48), original.readframes(4000 * 48))
                self.assertEqual(upload.readframes(201 * 48), bytes(201 * 48 * 4))
        finally:
            exact.unlink(missing_ok=True)
            padded.unlink(missing_ok=True)

        avatar = body | {'model': 'prunaai:p-video@2-pro-avatar', 'resolution': '2160p'}
        for resolution, seconds, allowed in [('2160p', 125, True), ('2160p', 125.001, False), ('1440p', 180, True)]:
            with self.subTest(resolution=resolution, seconds=seconds):
                rows, jobs = plan({'jobs': []}, project, avatar | {'resolution': resolution}, settings,
                                  self.store.config, audio_length=lambda _: seconds + .5)
                self.assertEqual(bool(jobs), allowed)
                if not allowed:
                    self.assertIn('125 с', rows[0]['reason'])

    def test_received_short_video_allows_a_new_model_without_releasing_an_unknown_request(self):
        from unittest.mock import Mock
        from server.media import ffmpeg
        from server.providers import Providers
        from server.store import SHORT_VIDEO_RESULT, public_job
        from server.studio import key
        from server.video_models import BY_ID, LTX_AUDIO_MODEL

        speech = self.media.temporary('.wav')
        ffmpeg(['-f', 'lavfi', '-i', 'sine=duration=4', speech])
        voice = key(self.media.save('owner', speech))

        def prepare(workspace):
            project = workspace['projects'][0]
            project['workMode'] = 'photo-audio-prompt'
            shot = project['scenes'][0]
            shot.update(seconds=4, script='Лида — Подожди меня.')
            shot['keys']['first'].update(image=self.still, chosen=True)
            shot['mix']['voice']['url'] = voice

        self.modify(prepare)
        self.app.state.vault.save('owner', {'runwareKey': 'fixture'})
        body = dict(kind='video', operation='single', projectId=self.project['id'],
                    sceneIds=[self.scenes[0]['id']], model=LTX_AUDIO_MODEL, resolution='720p')
        job_id = self.submit(body | {'requestId': uid()})['ids'][0]
        task = '/api/jobs/' + job_id
        alternative = body | {'model': 'alibaba:wan@3.0-refs'}
        self.store.patch_job(job_id, dict(status='error', submissionAttempted=True, submissionState='accepted',
                                          providerTaskId='already-paid', error='Соединение потеряно'))
        blocked = self.plan(alternative)
        self.assertEqual(blocked['count'], 0)
        self.assertEqual(blocked['rows'][0]['job']['id'], job_id)
        self.assertNotIn('alternatives', blocked['rows'][0])
        self.assertEqual(self.api.get(task).json()['recovery'], 'resume')

        result_url = 'https://example.invalid/received.mp4'
        self.store.patch_job(job_id, dict(outputUrl=result_url, providerState='success', error='Не удалось скачать результат'))
        resumed = self.api.post(task + '/resume', json={}).raise_for_status().json()
        self.assertEqual((resumed['providerTaskId'], resumed['submissionState']), ('already-paid', 'completed'))
        self.store.patch_job(job_id, dict(status='error', error='Провайдер временно недоступен'))
        self.assertFalse(self.api.get(task).json()['blocksGeneration'])

        # The legacy record keeps its paid receipt and validation error, allowing a different model.
        self.store.patch_job(job_id, dict(submissionState='accepted', outputUrl=result_url, error=SHORT_VIDEO_RESULT))
        old = self.api.get(task).json()
        self.assertTrue(old['resultRejected'])
        self.assertEqual(old['submissionState'], 'completed')
        self.assertEqual(old['providerTaskId'], 'already-paid')
        self.assertFalse(old['blocksGeneration'])
        self.assertNotIn('recovery', old)
        self.assertEqual(self.api.post(task + '/resume', json={}).status_code, 409)
        plan = self.plan(alternative)
        self.assertEqual(plan['count'], 1)
        self.assertEqual(self.submit(alternative | dict(requestId=uid(), planToken=plan['token']))['count'], 1)

        state = self.store.job(job_id)['value'] | {'status': 'running', 'error': None}
        context = Mock()
        context.state.side_effect = lambda: dict(state)
        context.patch.side_effect = state.update
        video = self.media.temporary('.mp4')
        ffmpeg(['-f', 'lavfi', '-i', 'color=s=160x90:d=3.88:r=25', '-c:v', 'libx264', video])
        engine = Providers(self.store, self.media, self.app.state.vault)
        with patch.object(self.media, 'download', return_value=video), patch.object(engine, 'request') as provider:
            with self.assertRaisesRegex(ValueError, SHORT_VIDEO_RESULT):
                engine.poll({'id': job_id, 'owner': 'owner'}, context, {}, 'runware', BY_ID[LTX_AUDIO_MODEL])
            provider.assert_not_called()
        self.assertEqual(state['submissionState'], 'completed')
        self.assertEqual(state['providerDurationMs'], 3880)
        self.assertTrue(state['resultRejected'])
        self.assertFalse(public_job(state | {'status': 'error'})['blocksGeneration'])

    def test_workspace_snapshot_refreshes_job_flags_after_server_restart(self):
        from server.store import Store

        stamp = self.store.snapshot('owner')['stamp']
        self.assertEqual(self.store.snapshot('owner', stamp), {'stamp': stamp})
        reopened = Store(self.store.config).snapshot('owner', stamp)
        self.assertIn('workspace', reopened)
        self.assertNotEqual(reopened['stamp'], stamp)

    def test_three_short_cuts_and_project_mutes_in_preview_and_export(self):
        import array
        import math
        from copy import deepcopy
        from server.media import ffmpeg, process
        source = self.media.temporary('.mp4')
        segments = [7/24, 6/24, 2/24]
        tones = [400, 700, 1100]
        inputs = [arg for hz, length in zip(tones, segments) for arg in
                  ('-f','lavfi','-i', f'sine=frequency={hz}:sample_rate=48000:duration={length}')]
        ffmpeg(['-f','lavfi','-i','color=c=blue:s=160x90:r=24', *inputs, '-filter_complex',
                '[1:a][2:a][3:a]concat=n=3:v=0:a=1[a]', '-map','0:v', '-map','[a]', '-t',sum(segments),
                '-c:v','libx264','-c:a','aac',source])
        origin = 'srv:' + self.media.save('owner',source)['assetId']
        generated = self.media.temporary('.mp4')
        ffmpeg(['-f','lavfi','-i','color=c=green:s=160x90:r=24','-f','lavfi','-i','sine=frequency=1600:sample_rate=48000',
                '-t',1,'-c:v','libx264','-c:a','aac',generated])
        result = 'srv:' + self.media.save('owner',generated)['assetId']
        cuts=[]
        for i, duration in enumerate(segments):
            cut=scene(str(i),sum(segments[:i]),duration,origin,[dict(at=0,image=self.still)],'')
            cut.update(takes=[dict(id='take',url=result,poster=self.still,start=0,duration=1,model='fixture')],takeId='take')
            cuts.append(cut)
        project = dict(deepcopy(self.project),scenes=cuts)
        def samples(path):
            return array.array('h',process(['ffmpeg','-v','error','-i',str(path),'-map','0:a:0','-ac','1','-ar','8000','-f','s16le','-']))
        def power(values, hz):
            angle = 2 * math.pi * hz / 8000
            return abs(sum(v*complex(math.cos(angle*i),math.sin(angle*i)) for i,v in enumerate(values)))
        for muted, expected in [({'scene':True},[0]*3),({'source':True},[1600]*3),({'source':True,'scene':True},[0]*3)]:
            project['audioMuted'] = muted
            movie,_ = self.media.render('owner',project)
            film = samples(movie)
            for i, cut in enumerate(cuts):
                preview = samples(self.media.preview_audio('owner',project,cut,'result',''))
                for clip in (preview, film[i*8000:(i+1)*8000]):
                    part = clip[500:3200]
                    if expected[i]:
                        self.assertGreater(power(part, expected[i]), 5 * max(power(part, hz) for hz in [*tones,1600] if hz!=expected[i]))
                    else:
                        self.assertLessEqual(max(abs(v) for v in part), 1)

    def test_separate_audio_lanes_in_scene_film_and_export(self):
        import numpy as np
        from server.media import ffmpeg, process
        from server.studio import key

        def track(frequency):
            path = self.media.temporary('.wav')
            ffmpeg(['-f', 'lavfi', '-i', f'sine=frequency={frequency}:sample_rate=48000:duration=3',
                    '-af', 'volume=3', path])
            return key(self.media.save('owner', path))

        speech, ambience, music = [track(hz) for hz in (400, 800, 1500)]
        path = self.media.temporary('.mp4')
        ffmpeg(['-f', 'lavfi', '-i', 'color=s=128x72:r=24:d=3', '-f', 'lavfi', '-i',
                'sine=frequency=1900:sample_rate=48000:duration=3', '-af', 'volume=3', '-shortest',
                '-c:v', 'libx264', '-c:a', 'aac', path])
        native = key(self.media.save('owner', path))
        project_id, scene_id = self.project['id'], self.scenes[0]['id']

        def mount(w):
            project = w['projects'][0]
            shot = project['scenes'][0]
            shot.pop('source', None)
            shot['takes'] = [dict(id='take', url=native, poster=self.still, start=0, duration=3,
                                  model='fixture', hasAudio=True)]
            shot['takeId'] = 'take'
            for role, asset in zip(('voice', 'ambience', 'music'), (speech, ambience, music)):
                shot['mix'][role].update(url=asset, gain=1)
            project['scenes'] = [shot]
        self.modify(mount)

        def assert_tones(path, present):
            raw = process(['ffmpeg', '-v', 'error', '-i', str(path), '-map', '0:a:0', '-ss', '0.5', '-t', '1',
                           '-ac', '1', '-ar', '8000', '-f', 's16le', '-'])
            spectrum = abs(np.fft.rfft(np.frombuffer(raw, dtype='<i2'))) / 4000
            self.assertEqual(len(spectrum), 4001)
            for hz in (400, 800, 1500, 1900):
                if hz in present:
                    self.assertGreater(spectrum[hz], 900)
                else:
                    self.assertLess(spectrum[hz], 20)

        base = f'/api/v1/projects/{project_id}'
        for suffix in ('/audio', f'/scenes/{scene_id}/audio'):
            for lane, tones in [('voice', [400]), ('effects', [800, 1500]), ('model', [1900])]:
                result = self.api.get(base + suffix, params={'basis': 'result', 'group': lane})
                self.assertEqual(result.status_code, 200)
                output = self.media.temporary('.m4a')
                output.write_bytes(result.content)
                assert_tones(output, tones)
            guide_mix = self.api.get(base + suffix, params={'motion': 'true'})
            guide_mix.raise_for_status()
            output = self.media.temporary('.m4a')
            output.write_bytes(guide_mix.content)
            assert_tones(output, [400, 800, 1500])

        for muted, tones in [({'voice': True}, [800, 1500, 1900]), ({'effects': True}, [1900]),
                             ({'model': True}, []), ({'voice': False}, [400]),
                             ({'voice': True, 'scene': True}, []), ({'voice': False}, [400])]:
            project, _ = self.store.scene('owner', project_id, scene_id)
            saved = self.api.post('/api/v1/actions/update_project', json={
                'projectId': project_id, 'updatedAt': project['updatedAt'], 'audioMuted': muted,
            })
            self.assertEqual(saved.status_code, 200, saved.text)
            project, shot = self.store.scene('owner', project_id, scene_id)
            assert_tones(self.media.preview_audio('owner', project, shot, 'result', ''), tones)
            assert_tones(self.media.soundtrack_preview('owner', project), tones)
            assert_tones(self.media.render('owner', project)[0], tones)

    def test_film_music_mp3_offsets_and_scene_faders_in_preview_and_export(self):
        from copy import deepcopy
        import numpy as np
        from server.media import ffmpeg, process
        from server.studio import key

        path = self.media.temporary('.mp3')
        ffmpeg([*(arg for hz in (300, 500, 700) for arg in
                  ('-f', 'lavfi', '-i', f'sine=frequency={hz}:sample_rate=48000:duration=2')),
                '-filter_complex', '[0:a][1:a][2:a]concat=n=3:v=0:a=1', '-c:a', 'libmp3lame', path])
        project_id = self.project['id']
        upload = self.api.post(f'/api/media?project={project_id}', files={'file': ('music.mp3', path.read_bytes(), 'audio/mpeg')})
        upload.raise_for_status()
        music = upload.json()
        self.assertTrue(music['hasAudio'])

        def tone(frequency):
            source = self.media.temporary('.wav')
            ffmpeg(['-f', 'lavfi', '-i', f'sine=frequency={frequency}:sample_rate=48000:duration=2', source])
            return key(self.media.save('owner', source))

        def fader(gain=1, fade_in=0, fade_out=0, muted=False):
            return dict(gain=gain, fadeIn=fade_in, fadeOut=fade_out, muted=muted)

        voice, effect = tone(900), tone(1100)
        def mount(w):
            film = w['projects'][0]
            film['resolution'] = '360p'
            film['scenes'].append(dict(deepcopy(film['scenes'][1]), id=uid()))
            for i, shot in enumerate(film['scenes']):
                shot.pop('source', None)
                shot.update(seconds=2, takeId='film-take', takes=[dict(id='film-take', url='/media/s1-a.mp4',
                            poster=self.still, start=0, duration=2, model='fixture', hasAudio=False)])
                shot['mix']['voice'].update(url=voice, gain=.5)
                shot['mix']['ambience'].update(url=effect, gain=.5)
                if i == 1:
                    shot['audioLanes'] = dict(voice=fader(.5, .5, .5), effects=fader(muted=True), music=fader(.25, .5, .5))
            film['scenes'][0]['audioLanes'] = dict(voice=fader(muted=True))
        self.modify(mount)
        base = f'/api/v1/projects/{project_id}'
        project = self.store.workspace('owner')['workspace']['projects'][0]
        installed = self.api.post('/api/v1/actions/update_project', json={
            'projectId': project_id, 'updatedAt': project['updatedAt'],
            'musicBed': dict(url=music['reference'], name='music.mp3', duration=music['durationMs'] / 1000,
                             gain=.8, fadeIn=.4, fadeOut=.4),
        })
        installed.raise_for_status()
        project = self.store.workspace('owner')['workspace']['projects'][0]
        middle = project['scenes'][1]

        def samples(item):
            return np.frombuffer(process(['ffmpeg', '-v', 'error', '-i', str(item), '-map', '0:a:0',
                                          '-ac', '1', '-ar', '8000', '-f', 'f32le', '-']), dtype='<f4')

        def level(pcm, at, hz):
            segment = pcm[round(at * 8000):round((at + .1) * 8000)]
            self.assertEqual(len(segment), 800)
            return abs(np.fft.rfft(segment)[hz // 10]) / 400

        def read_audio(path, lane):
            response = self.api.get(base + path, params={'basis': 'result', 'group': lane})
            response.raise_for_status()
            result = self.media.temporary('.m4a')
            result.write_bytes(response.content)
            return samples(result)

        isolated = read_audio('/audio', 'music')
        middle_music = read_audio('/scenes/' + middle['id'] + '/audio', 'music')
        expanded = samples(self.media.preview_film('owner', project, middle))
        exported = samples(self.media.render('owner', project)[0])
        for audio in (isolated, exported):
            reference = level(audio, 1, 300)
            self.assertGreater(reference, .06)
            self.assertLess(level(audio, .03, 300), reference * .4)
            self.assertGreater(level(audio, 2.02, 500), level(audio, 2.8, 500) * 2)
            self.assertGreater(level(audio, 3.85, 500), level(audio, 2.8, 500) * 2)
            self.assertAlmostEqual(level(audio, 2.8, 500) / reference, .25, delta=.025)
            self.assertGreater(level(audio, 4.5, 700), reference * .9)
            self.assertLess(level(audio, 5.88, 700), reference * .4)
        for audio in (middle_music, expanded):
            self.assertAlmostEqual(level(audio, .8, 500), level(exported, 2.8, 500), delta=.004)
            self.assertLess(level(audio, .8, 300), .005)
        self.assertLess(level(exported, 1, 900), .005)
        self.assertGreater(level(exported, 2.8, 900), .015)
        self.assertLess(level(exported, 2.03, 900), level(exported, 2.8, 900) * .4)
        self.assertLess(level(exported, 3.85, 900), level(exported, 2.8, 900) * .5)
        self.assertLess(level(exported, 2.8, 1100), .005)
        self.assertGreater(level(exported, 4.5, 1100), .015)

        last = project['scenes'][-1]
        scene_edit = dict(projectId=project_id, sceneId=last['id'], revision=last['revision'], updatedAt=project['updatedAt'])
        mute = self.api.post('/api/v1/actions/update_scene', json=scene_edit | {'audioLanes': {'music': fader(muted=True)}})
        self.assertEqual(mute.raise_for_status().json()['scenes'][0]['revision'], last['revision'])
        stale = self.api.post('/api/v1/actions/update_scene', json=scene_edit | {'audioLanes': {}})
        self.assertEqual(stale.status_code, 409, stale.text)
        muted = read_audio('/audio', 'music')
        self.assertLess(level(muted, 4.5, 700), .005)
        self.assertGreater(level(muted, 1, 300), .06)

    def test_waveform_and_one_extra_provider_frame(self):
        from server.media import ffmpeg,inspect
        source=self.media.temporary('.mp4')
        ffmpeg(['-f','lavfi','-i','color=c=blue:s=160x90:r=24','-f','lavfi','-i','sine=frequency=500',
                '-t',73/24,'-c:v','libx264','-c:a','aac','-pix_fmt','yuv420p',source])
        source_ref=self.media.save('owner',source)
        response=self.api.get('/api/media/'+source_ref['assetId']+'/waveform')
        self.assertEqual(response.status_code,200)
        self.assertGreater(max(response.json()['values']),.01)
        self.assertAlmostEqual(response.json()['seconds'],73/24,delta=.012)
        path=self.media.path('owner',source_ref)
        conformed,info,raw=self.media.conform_video('owner',path,inspect(path),3000)
        self.assertTrue(path.is_file() and conformed.is_file())
        self.assertEqual(info['durationMs'],3000)
        self.assertTrue(3039<=raw<=3044)

    def test_padded_provider_video_trims_to_the_target_frame_count(self):
        from server.media import ffmpeg, inspect

        source = self.media.temporary('.mp4')
        ffmpeg(['-f', 'lavfi', '-i', 'color=c=blue:s=160x90:r=24', '-t', 5, '-c:v', 'libx264', source])
        output, info, raw = self.media.conform_video('owner', source, inspect(source), 3680,
                                                     max_extra_ms=2200, snap_to_frame=True)
        self.assertNotEqual(output, source)
        self.assertEqual(info['durationMs'], 3667)
        self.assertEqual(raw, 5000)

    def test_single_video_goes_to_front_of_queued_batch_without_interrupting_running_job(self):
        def prepare(workspace):
            scenes = workspace['projects'][0]['scenes']
            for i, shot in enumerate(scenes):
                take = dict(shot['source'], id=f'ready-{i}', model='fixture')
                shot.update(takes=[take], takeId=take['id'])
            scenes.extend(dict(scenes[0], id=uid(), name=f'План {i}', takes=[], takeId='') for i in range(3))

        self.modify(prepare)
        batch = self.submit(self.batch('video') | dict(requestId=uid()))['ids']
        self.assertEqual(len(batch), 3)
        self.assertEqual(self.store.claim('video', lane='general')['id'], batch[0])
        singles = []
        for shot in self.scenes:
            request = self.batch('video') | dict(operation='single', sceneIds=[shot['id']], requestId=uid())
            receipt = self.submit(request)
            self.assertEqual(self.submit(request), receipt)
            singles.append(receipt['ids'][0])

        self.assertEqual(self.store.job(batch[0])['state'], 'running')
        self.store.patch_job(batch[0], {'status': 'done'}, 'video')
        for job_id in [*reversed(singles), *batch[1:]]:
            self.assertEqual(self.store.claim('video', lane='general')['id'], job_id)
            self.store.patch_job(job_id, {'status': 'done'}, 'video')
        self.assertIsNone(self.store.claim('video', lane='general'))

    def test_vidu_queue_limits_concurrency_and_sends_one_request_at_a_time(self):
        self.modify(lambda w: w['projects'][0]['scenes'].extend(
            dict(self.scenes[0], id=uid(), name=f'Дополнительный план {i}') for i in range(2)))
        videos = self.submit(self.batch('video') | dict(requestId=uid()))['ids']
        self.assertEqual(len(videos), 4)
        self.assertEqual(self.store.claim('vidu-one', lane='generation')['id'], videos[0])
        self.assertIsNone(self.store.claim('vidu-two', lane='generation'))
        photo = self.submit(self.batch('image') | dict(operation='single', slot='first',
                            sceneIds=[self.scenes[0]['id']], requestId=uid()))['ids'][0]
        self.assertEqual(self.store.claim('image', lane='generation')['id'], photo)
        self.store.patch_job(videos[0], {'providerTaskId': 'first'}, 'vidu-one')
        self.assertEqual(self.store.claim('vidu-two', lane='generation')['id'], videos[1])
        self.store.patch_job(videos[1], {'providerTaskId': 'second'}, 'vidu-two')
        self.assertEqual(self.store.claim('vidu-three', lane='generation')['id'], videos[2])
        self.store.patch_job(videos[2], {'providerTaskId': 'third'}, 'vidu-three')
        self.assertIsNone(self.store.claim('vidu-four', lane='generation'))
        self.assertEqual(self.store.job(videos[3])['state'], 'queued')
        self.store.patch_job(videos[0], {'status': 'done'}, 'vidu-one')
        self.assertEqual(self.store.claim('vidu-four', lane='generation')['id'], videos[3])

    def test_generation_pool_runs_ten_videos_and_refills_with_sound(self):
        import threading
        from shutil import copyfile
        from time import monotonic, sleep
        from types import SimpleNamespace
        from server.studio import key
        from server.worker import Worker

        extra_scenes = [dict(self.scenes[0], id=uid(), name=f'План {i}') for i in range(9)]
        sound_scene = extra_scenes[-1]['id']
        self.modify(lambda w: w['projects'][0]['scenes'].extend(extra_scenes))
        scene_ids = [shot['id'] for shot in self.scenes + extra_scenes[:-1]]
        self.app.state.vault.save('owner', {'falKey': 'fixture'})
        videos = self.submit(self.batch('video') | dict(model='kling/v4/image-to-video', sceneIds=scene_ids,
                                                       requestId=uid()))['ids']
        self.assertEqual(len(videos), 10)
        audio = dict(kind='voiceover', operation='batch', projectId=self.project['id'], sceneIds=[sound_scene],
                     speechFirst=True, speech=False, ambience=True, ambiencePrompt='Тихий ветер', requestId=uid())
        sound, = self.submit(audio)['ids']

        materials = self.media.config.root / 'public/media'
        movie = self.media.save('owner', copyfile(materials / 's1-a.mp4', self.media.temporary('.mp4')))
        recording = self.media.save('owner', copyfile(materials / 'station.wav', self.media.temporary('.wav')))
        poster = self.image()
        videos_started, sound_started = threading.Event(), threading.Event()
        release_first, release_rest = threading.Event(), threading.Event()
        together = threading.Barrier(10, action=videos_started.set)

        def generate(row, context):
            if row['id'] == sound:
                sound_started.set()
                self.assertTrue(release_rest.wait(timeout=10))
                return dict(sound=dict(media=recording, durationMs=3000))
            together.wait(timeout=10)
            release = release_first if row['id'] == videos[0] else release_rest
            self.assertTrue(release.wait(timeout=10))
            return dict(take=dict(video=movie, poster=poster, durationMs=3000))

        worker = Worker(self.store, self.media, SimpleNamespace(generate=generate), self.app.state.vault)
        worker.start()
        try:
            self.assertTrue(videos_started.wait(timeout=10))
            self.assertEqual([self.store.job(i)['state'] for i in videos], ['running'] * 10)
            self.assertEqual(self.store.job(sound)['state'], 'queued')
            release_first.set()
            self.assertTrue(sound_started.wait(timeout=10), self.store.job(sound)['value'].get('error'))
            self.assertEqual([self.store.job(i)['state'] for i in videos], ['done'] + ['running'] * 9)
            self.assertEqual(self.store.job(sound)['state'], 'running')
            release_rest.set()
            ids = videos + [sound]
            deadline = monotonic() + 10
            while monotonic() < deadline and any(self.store.job(i)['state'] in ('queued', 'running') for i in ids):
                sleep(.05)
            self.assertEqual([self.store.job(i)['state'] for i in ids], ['done'] * 11)
            project = self.store.workspace('owner')['workspace']['projects'][0]
            self.assertEqual([shot['takeId'] for shot in project['scenes'][:-1]], videos)
            self.assertEqual(project['scenes'][-1]['mix']['ambience']['url'], key(recording))
        finally:
            release_first.set()
            release_rest.set()
            worker.stop()

    def test_draft_export_finishes_while_video_is_generating(self):
        import threading
        import time
        from array import array
        from types import SimpleNamespace
        from server.media import ffmpeg
        from server.studio import ref
        from server.worker import Worker

        still = 'srv:' + self.image()['assetId']
        tone = self.media.temporary('.wav')
        ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=660:duration=1', tone])
        voice = 'srv:' + self.media.save('owner', tone)['assetId']

        def prepare(workspace):
            project = workspace['projects'][0]
            ready, pending = project['scenes']
            ready.update(takeId='selected', takes=[dict(ready['source'], id='selected', duration=1, model='fixture')])
            pending.pop('source')
            pending.update(seconds=1, frames=[])
            pending['keys']['first'].update(image=still, chosen=True)
            blank = scene('Пустой план', 0, 1, '', [dict(at=0, image=still)], '')
            blank.pop('source')
            blank['frames'] = []
            blank['mix']['voice']['url'] = voice
            project.update(scenes=[ready, pending, blank], resolution='360p')

        self.modify(prepare)
        body = dict(kind='export', projectId=self.project['id'], requestId=uid())
        self.assertEqual(self.api.post('/api/submit', json=body).status_code, 400)
        video_id = self.submit(self.batch('video') | dict(operation='single', sceneIds=[self.scenes[1]['id']],
                                                         requestId=uid()))['ids'][0]
        entered, release = threading.Event(), threading.Event()

        def generate(_, context):
            entered.set()
            while not release.wait(.1):
                context.check()
            raise InterruptedError

        worker = Worker(self.store, self.media, SimpleNamespace(generate=generate), self.app.state.vault)
        worker.start()
        try:
            self.assertTrue(entered.wait(8))
            export_id = self.submit(dict(body, draft=True))['ids'][0]
            deadline = time.monotonic() + 12
            result = self.store.job(export_id)['value']
            while result['status'] in ('queued', 'running') and time.monotonic() < deadline:
                time.sleep(.05)
                result = self.store.job(export_id)['value']
            self.assertEqual(result['status'], 'done', result.get('error'))
            self.assertEqual(self.store.job(video_id)['state'], 'running')
            self.assertAlmostEqual(result['duration'], 3, delta=.05)

            output = self.media.path('owner', ref(result['output']))
            pixels = ffmpeg(['-i', output, '-vf', 'crop=2:2:(iw-2)/2:(ih-2)/2,scale=1:1',
                             '-pix_fmt', 'gray', '-f', 'rawvideo', 'pipe:1'])
            self.assertEqual(len(pixels), 72)
            self.assertGreater(min(pixels[24:48]), 100)
            self.assertLessEqual(max(pixels[48:]), 17)
            audio = ffmpeg(['-ss', 2.2, '-i', output, '-t', .2, '-map', '0:a:0', '-ac', 1, '-f', 's16le', 'pipe:1'])
            self.assertGreater(max(map(abs, array('h', audio))), 100)
        finally:
            release.set()
            worker.stop()

    def test_draft_export_uses_the_preview_take_for_an_unmounted_scene(self):
        from array import array
        from server.media import ffmpeg

        clip = self.media.temporary('.mp4')
        ffmpeg(['-f', 'lavfi', '-i', 'color=c=red:s=64x64:r=24:d=1.5',
                '-f', 'lavfi', '-i', 'sine=frequency=660:duration=1.5',
                '-c:v', 'libx264', '-c:a', 'aac', clip])
        video = 'srv:' + self.media.save('owner', clip)['assetId']
        still = 'srv:' + self.image()['assetId']

        def prepare(workspace):
            project = workspace['projects'][0]
            project['resolution'] = '360p'
            shot = project['scenes'][1]
            source = shot.pop('source')
            shot['keys']['first']['image'] = still
            shot.update(previewTakeId='preview', takes=[
                dict(id='preview', url=video, poster=still, start=0, duration=1.5, model='fixture'),
                dict(source, id='other', start=0, model='fixture'),
            ])

        self.modify(prepare)
        self.submit(dict(kind='export', draft=True, projectId=self.project['id'], requestId=uid()))
        job = self.store.claim('renderer')['value']
        output, info = self.media.render('owner', job['request']['project'])
        self.assertAlmostEqual(info['durationMs'], 4500, delta=45)
        red, green, blue = ffmpeg(['-ss', 3.25, '-i', output, '-vf', 'crop=2:2:(iw-2)/2:(ih-2)/2,scale=1:1',
                                   '-frames:v', 1, '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1'])
        self.assertGreater(red, 200)
        self.assertLess(max(green, blue), 50)
        audio = ffmpeg(['-ss', 3.25, '-i', output, '-t', .2, '-map', '0:a:0', '-ac', 1,
                        '-f', 's16le', 'pipe:1'])
        self.assertGreater(max(map(abs, array('h', audio))), 100)

    def test_upload_range_export_and_reopen(self):
        from server.media import process
        clip=self.media.config.root/'public/media/s1-a.mp4'
        with clip.open('rb') as f:
            result=self.api.post('/api/media',files={'file':('one.mp4',f,'video/mp4')})
        self.assertEqual(result.status_code,200,result.text)
        asset=result.json()['media']['assetId']
        download=self.api.get('/api/media/'+asset,headers={'Range':'bytes=0-15'})
        self.assertEqual(download.status_code,206)
        self.assertEqual(len(download.content),16)
        self.modify(lambda w:w['projects'][0].update(scenes=[w['projects'][0]['scenes'][0]]))
        result=self.submit(dict(kind='export',draft=True,projectId=self.project['id'],requestId=uid()))
        row=self.store.claim('renderer')
        project=row['value']['request']['project']
        output,info=self.media.render('owner',project)
        self.assertAlmostEqual(info['durationMs']/1000,3,delta=.05)
        self.assertTrue(info['hasAudio'])
        streams = json.loads(process(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(output)]))['streams']
        video, audio = streams
        self.assertEqual((video['codec_name'], video['profile'], video['pix_fmt']), ('h264', 'High', 'yuv420p'))
        self.assertEqual((video['r_frame_rate'], video['sample_aspect_ratio']), ('24/1', '1:1'))
        self.assertEqual((audio['codec_name'], audio['profile'], audio['sample_rate'], audio['channels']), ('aac', 'LC', '48000', 2))
        movie = output.read_bytes()
        self.assertLess(movie.index(b'moov'), movie.index(b'mdat'))
        self.store.finish(row['id'],'renderer',dict(export=dict(video=self.media.save('owner',output),poster=self.image(),**info)))
        ws=self.api.get('/api/workspace').json()['workspace']
        self.assertTrue(ws['jobs'][0]['output']);self.assertNotIn('request',ws['jobs'][0])
        reopened=create_app(Config(data=Path(self.temp.name),worker=False))
        with TestClient(reopened) as browser:
            browser.post('/api/session',json={})
            self.assertEqual(browser.get('/api/workspace').json()['workspace']['active'],self.project['id'])

    def test_project_package_export_is_downloadable_from_the_queue(self):
        import base64
        import time
        import wave
        from server.studio import key, ref
        from server.worker import Worker

        path = self.media.temporary('.wav')
        with wave.open(str(path), 'wb') as recording:
            recording.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
            recording.writeframes(b'\x10\x04\x18\x05' * (48000 * 5))
        voice = key(self.media.save('owner', path, 'Речь.wav', 'audio/wav'))
        original = self.media.path('owner', ref(voice)).read_bytes()
        folder = dict(id=uid(), name='Папка сериала')
        script = 'srv:' + uid()

        def prepare(workspace):
            workspace['projectFolders'] = [folder]
            project = workspace['projects'][0]
            project['folderId'] = folder['id']
            first = project['scenes'][0]
            first['script'] = script
            first['mix']['voice']['url'] = voice

        self.modify(prepare)
        body = dict(kind='export', exportFormat='package', projectId=self.project['id'], requestId=uid())
        job_id, = self.submit(body)['ids']
        self.assertEqual(self.submit(body)['ids'], [job_id])
        worker = Worker(self.store, self.media, None, self.app.state.vault)
        worker.start()
        try:
            deadline = time.monotonic() + 8
            while (job := self.store.job(job_id)['value'])['status'] in ('queued', 'running') and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertEqual(job['status'], 'done', job.get('error'))
        finally:
            worker.stop()

        self.assertEqual(job['spec']['exportFormat'], 'package')
        download = self.api.get('/api/media/' + job['output'][4:] + '?download=1')
        self.assertEqual(download.status_code, 200)
        self.assertIn('.kontrplan.json', download.headers['content-disposition'])
        package = download.json()
        self.assertEqual(package['format'], 'kontrplan/1')
        self.assertNotIn('folderId', package['project'])
        self.assertEqual(package['project']['scenes'][0]['script'], script)
        self.assertEqual(set(package['assets']), {voice})
        self.assertEqual(base64.b64decode(package['assets'][voice].split(',', 1)[1], validate=True), original)

if __name__=='__main__':
    unittest.main()
