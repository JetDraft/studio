import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

import numpy as np
from fastapi import HTTPException
from fastapi.testclient import TestClient

from server.app import create_app
from server.config import Config
from server.directing import direction_text, validate_directing, voice_filters
from server.media import audio_cuts, dialogue_subtitles, ffmpeg, inspect, process
from server.production import SceneInput, blank_scene, edit_scene
from server.review import inspect_cut, scan
from server.store import uid
from server.studio import apply_result, key, native_request, plan_spec, ref, signature
from server.timeline_edits import split_scene


class DirectorTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.app = create_app(Config(data=Path(temp.name), worker=False))
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.store = self.app.state.store
        self.media = self.app.state.media
        self.client.post('/api/session', json={}).raise_for_status()
        self.scene = blank_scene(SceneInput(name='Взгляд', seconds=2, script='A glance at the door.').model_dump(exclude_none=True))
        self.project = dict(id=uid(), name='Проба', style='', mode='create', resolution='360p', visuals=[],
                            customStyles=[], scenes=[self.scene])
        self.route = '/api/projects/' + self.project['id'] + '/scenes/' + self.scene['id']

    def clip(self, color, frequency):
        path = self.media.temporary('.mp4')
        ffmpeg(['-f', 'lavfi', '-i', f'color=c={color}:s=160x90:r=24:d=2', '-f', 'lavfi', '-i',
                f'sine=frequency={frequency}:sample_rate=48000:duration=2', '-c:v', 'libx264', '-c:a', 'aac', path])
        poster = key(self.media.poster('owner', path))
        url = key(self.media.save('owner', path, metadata=inspect(path)))
        return dict(id=uid(), url=url, poster=poster, duration=2, start=0, hasAudio=True, model='fixture')

    def save(self):
        state = self.client.get('/api/workspace').json()
        state['workspace'].update(projects=[self.project], active=self.project['id'])
        result = self.client.put('/api/workspace', json=state)
        self.assertEqual(result.status_code, 200, result.text)

    def test_notes_reach_prompts_and_follow_scene_clock(self):
        s, p = self.scene, self.project
        s['keys']['first']['image'] = '/media/s1-a.webp'
        original = signature(p,s,'video')
        s.update(direction=dict(gaze='Door on her right', at=1.25, beat='Knock', sound='Brass handle'), title='Первый день')
        self.assertNotEqual(original, signature(p,s,'video'))
        self.assertNotIn('Knock',direction_text(s,'image'))
        prompt = native_request(p,s,plan_spec(p,s,'video','viduq3-turbo',seconds=4))['prompt']
        self.assertIn('Door on her right',prompt)
        self.assertIn('Beat at 1.25s: Knock',prompt)
        first, second = split_scene(s,1)
        self.assertNotIn('at',first['direction'])
        self.assertEqual(second['direction']['at'],.25)
        self.assertNotIn('title',second)
        self.assertEqual(s['direction']['at'],1.25)
        s['voiceShift'] = float('nan')
        with self.assertRaises(ValueError):
            validate_directing(p)

    def test_approved_video_stays_selected_when_paid_result_arrives(self):
        s,p = self.scene,self.project
        s.update(takes=[dict(id='first')],takeId='first',takeLocked=True)
        job = dict(id='next',status='done',kind='video',projectId=p['id'],sceneId=s['id'],spec=dict(model='test',selection='first'),
                   request={},inputSignature=signature(p,s,'video'))
        apply_result(dict(projects=[p], jobs=[]),job,dict(take=dict(video=dict(assetId=uid()),poster=dict(assetId=uid()),durationMs=2000)))
        self.assertEqual((s['takeId'],len(s['takes'])),('first',2))
        self.assertNotIn('previewTakeId',s)
        self.assertIn('Утверждённый',job['progress'])
        with self.assertRaises(HTTPException):
            edit_scene(s,dict(takeId='next'))
        edit_scene(s,dict(takeLocked=False,takeId='next'))
        self.assertEqual(s['takeId'],'next')

    def test_balance_pauses_only_unsent_jobs_in_same_batch_and_account(self):
        with self.store.transaction() as db:
            for i, extra in enumerate(({}, {}, dict(provider='fal'), dict(providerTaskId='accepted'),
                                       dict(batchId='another'), dict(submissionAttempted=True), dict(providerId='other'))):
                job = dict(id=str(i), provider='runware', providerId='main', batchId='batch', phase='queued',
                           kind='video', spec={'kind':'video'}, status='queued', projectId=self.project['id']) | extra
                db.execute('INSERT INTO jobs(id,owner,state,document,created) VALUES(?,?,?,?,?)',
                           (str(i),'owner','queued',json.dumps(job),i))
        def status(i):
            return self.store.job(str(i))['value']
        self.store.patch_job('0',dict(status='error',error='HTTP 400. Insufficient available balance.'))
        self.assertEqual(status(1)['phase'],'balance-hold')
        for i in range(2,7):
            self.assertEqual(status(i)['phase'],'queued')
        self.assertEqual(self.store.claim('lease')['id'],'2')
        res = self.client.post('/api/jobs/1/continue-batch',json={})
        self.assertEqual(res.json(),{'count':1})
        self.assertEqual(self.store.claim('second')['id'],'1')
        self.assertEqual(status(0)['status'],'error')
        self.assertEqual(self.client.post('/api/jobs/1/continue-batch',json={}).status_code,409)

    def test_real_cut_keeps_audio_frame_boundaries_and_current_selection(self):
        s = self.scene
        self.project['intent'] = dict(preserve='Солнце слева')
        self.project['visuals'] = [dict(id='hero', kind='Персонаж', name='Лена',
                                        looks=[dict(id='portrait', name='У окна', image='/media/s1-a.webp')])]
        s.update(direction=dict(costumes={'hero': 'Белая рубашка'}), bindings={'hero': 'portrait'})
        s['keys']['last']['prompt'] = 'Смотрит влево'
        base, insert = self.clip('red',550), self.clip('blue',1200)
        s.update(takes=[base,insert],takeId=base['id'],takeLocked=True)
        self.save()
        req = dict(kind='insert',takeId=base['id'],revision=1,start=.5,end=1.5,sourceStart=.25,
                   sourceProject=self.project['id'],sourceScene=s['id'],sourceTake=insert['id'])
        post = lambda body: self.client.post(self.route+'/edit-take',json=body)
        self.assertEqual(post(req | dict(sourceStart=1.25)).status_code,422)
        self.assertEqual(post(req | dict(revision=0)).status_code,409)
        self.assertEqual(post(req | dict(sourceProject='missing')).status_code,404)
        response = post(req)
        self.assertEqual(response.status_code,200,response.text)
        edit = response.json()['take']
        p, updated = self.store.scene('owner',self.project['id'],s['id'])
        self.assertEqual(updated['takeId'],base['id'])
        self.assertEqual(len(updated['takes']),3)
        self.assertEqual(edit['version'],3)
        video = self.media.path('owner',ref(edit['url']))
        rgb = ffmpeg(['-i',video,'-vf','scale=1:1,format=rgb24','-an','-f','rawvideo','-'])
        colors = np.frombuffer(rgb,np.uint8).reshape(-1,3)
        self.assertEqual(len(colors),48)
        self.assertEqual(np.flatnonzero(colors[:,2] > colors[:,0]).tolist(),list(range(12,36)))
        def audio(t):
            preview = self.media.preview_film('owner',p,dict(updated,previewTakeId=t['id']))
            return ffmpeg(['-i',preview,'-vn','-ar',48000,'-f','s16le','-'])
        self.assertTrue(audio(base)==audio(edit))
        retimed = post(dict(kind='retime',takeId=edit['id'],revision=1,start=.5,target=1,end=1.75))
        self.assertEqual(retimed.status_code,200,retimed.text)
        self.assertEqual(retimed.json()['take']['duration'],2)
        report = self.client.get(self.route+'/review',params={'takeId':edit['id']})
        self.assertEqual(report.status_code,200,report.text)
        self.assertTrue(report.json()['levels'])
        images = {}
        context = SimpleNamespace(projectId=p['id'],sceneId=s['id'],takeId=edit['id'],at=1)
        result = inspect_cut(self, 'owner',context,images)
        self.assertEqual(result['intent'], self.project['intent'])
        self.assertEqual(result['closing'], 'Смотрит влево')
        self.assertEqual(result['references'][0]['costume'], 'Белая рубашка')
        self.assertEqual(result['references'][0]['asset'], '/media/s1-a.webp')
        self.assertGreater(len(result['images']),5)
        self.assertTrue(all(v['image_url'].startswith('data:image/jpeg') for v in images.values()))
        from server.production_api import CutReview
        auth = self.client.post('/api/production-tokens', json={'name': 'Дубль'}).raise_for_status().json()
        self.client.cookies.clear()
        response = self.client.post('/api/v1/actions/inspect_cut', json=vars(context),
                                    headers={'Authorization': 'Bearer ' + auth['token']}).raise_for_status()
        inspected = CutReview.model_validate(response.json())
        self.assertEqual(inspected.references[0].costume, 'Белая рубашка')
        self.assertEqual(inspected.intent.preserve, 'Солнце слева')
        self.assertTrue(any(sample.at == 1 and sample.position == 'focus' and sample.takeId == edit['id']
                            for sample in inspected.images))
        self.assertTrue(all(sample.dataUrl == images[sample.asset]['image_url'] for sample in inspected.images))

    def test_film_finish_and_timed_subtitles(self):
        s, p = self.scene, self.project
        take = self.clip('green', 550)
        s.update(takes=[take],takeId=take['id'],title='Титр',voiceShift=.1,effectsShift=-.1,acoustics='auto',
                 script='Через домофон', dialogue=dict(cues=[dict(text='Открой',start=.5,end=2,character='Нина')]))
        s['mix']['voice']['url'] = take['url']
        s['mix']['ambience']['url'] = take['url']
        p.update(finish=dict(ambience=s['id'], normalize=True,duck=True,subtitles=True,grade='warm'))
        self.assertIn('lowpass=f=3300',voice_filters(s))
        self.assertIn('00:00:00,600 --> 00:00:02,000',dialogue_subtitles(p,[2]))
        self.assertIn('Титр',dialogue_subtitles(p,[2]))
        p2 = dict(p,scenes=[s,dict(s,id=uid())])
        self.assertEqual(audio_cuts(p2)[1][0]['_room']['offset'],2)
        movie, info = self.media.render('owner',p)
        self.assertAlmostEqual(info['durationMs'],2000,delta=50)
        data = process(['ffprobe','-v','error','-show_entries','stream=codec_name','-of','csv',str(movie)])
        self.assertIn(b'mov_text',data)
        self.assertIn(b'aac',data)

    def test_burn_subtitles_local_optional_and_timed(self):
        from server.caption_overlay import burn_script
        s, p = self.scene, self.project
        take = self.clip('black', 550)
        person = uid()
        s.update(takes=[take], takeId=take['id'], voiceShift=.15,
                 dialogue=dict(cues=[dict(text='Я здесь!', start=.45, end=1.4, character=person)]))
        p.update(visuals=[dict(id=person, name='Нина')], aspectRatio='9:16', finish=dict(burnSubtitles=True))
        validate_directing(p)
        self.assertIn('Нина: Я здесь!', dialogue_subtitles(p, [2]))
        ass = burn_script(p, [2], 360, 640)
        self.assertNotIn(person, ass)
        self.assertIn('0:00:00.60,0:00:01.55', ass)
        movie, info = self.media.render('owner', p)
        self.assertAlmostEqual(info['durationMs'], 2000, delta=50)
        streams = process(['ffprobe','-v','error','-show_entries','stream=codec_name','-of','csv',str(movie)])
        self.assertNotIn(b'mov_text', streams)
        self.assertIn(b'aac', streams)

        def pixels(path, moment):
            a = ffmpeg(['-ss', moment, '-i', path, '-frames:v', 1, '-vf', 'scale=180:320,format=gray', '-f', 'rawvideo', '-'])
            return np.frombuffer(a, dtype=np.uint8).reshape(320,180)
        self.assertLess(pixels(movie, .2).max(), 20)
        self.assertGreater(pixels(movie, 1)[180:270].max(), 160)
        self.assertLess(pixels(movie, 1.8).max(), 20)
        p['finish']['burnSubtitles'] = False
        clean, _ = self.media.render('owner', p)
        self.assertLess(pixels(clean, 1).max(), 20)
        self.assertEqual(s['takeId'], take['id'])
        from server.caption_copy import caption_copy
        before = clean.read_bytes()
        copy = caption_copy(p, clean)
        self.assertEqual(before, clean.read_bytes())
        self.assertGreater(pixels(copy, 1)[180:270].max(), 160)
        self.assertLess(pixels(copy, 1.8).max(), 20)
        def audio(path):
            return ffmpeg(['-i', path, '-map', '0:a:0', '-c:a', 'copy', '-f', 'adts', '-'])
        self.assertEqual(audio(clean), audio(copy))
        with self.assertRaises(FileExistsError):
            caption_copy(p, clean)

    def test_silence_and_black_frames_are_measured(self):
        path = self.media.temporary('.mp4')
        ffmpeg(['-f','lavfi','-i','color=c=black:s=96x54:r=24:d=2','-f','lavfi','-i','anullsrc=r=48000:cl=stereo',
                '-t',2,'-c:v','libx264','-c:a','aac',path])
        report = scan(path,2,scene=dict(direction=dict(at=1.5,beat='Звонок')))
        self.assertTrue(any(p['kind']=='sound' and p['end']>=1.9 for p in report['points']))
        self.assertTrue(any(p['kind']=='picture' and p['at']==0 for p in report['points']))
        self.assertTrue(any(p['kind']=='timing' and p['at']==1.5 for p in report['points']))
