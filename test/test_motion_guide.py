import json
import subprocess
import tempfile
import threading
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from server.app import create_app
from server.config import Config
from server.media import inspect
from server.motion_guide import Stage, apply, generate, guide_status, preview_project, retain_set
from server.pipeline import scene
from server.project_files import export_project_package
from server.store import uid
from server.studio import key
from server.worker import Context


STAGE = dict(location='Hall', description='Closed door', objects=[
    dict(id='wall', kind='box', position=[0, 1, 3], size=[3, 2, .1], fixed=True),
    dict(id='lever', kind='cylinder', position=[0, 1, 2.8], size=[.2, .03, .03]),
], camera=[dict(at=0, eye=[0, 1, 0], target=[0, 1, 3])],
   tracks=[dict(target='lever', keys=[dict(at=0, rotation=[0, 0, 0]), dict(at=1, rotation=[0, 0, 25])])])


class MotionGuideTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.app = create_app(Config(data=Path(temp.name), worker=False))
        self.api = TestClient(self.app)
        self.addCleanup(self.api.close)
        self.api.post('/api/session', json={}).raise_for_status()
        self.store, self.media = self.app.state.store, self.app.state.media
        self.app.state.vault.save('owner', {'openaiKey': 'fixture', 'falKey': 'fixture'})
        still = '/media/' + next((self.media.config.root / 'public/media').glob('*.webp')).name
        self.project = dict(id=uid(), name='Motion test', mode='create', style='', resolution='768p',
                            aspectRatio='9:16', visuals=[], customStyles=[],
                            scenes=[scene(name, 0, 5, '/media/s1-a.mp4', [dict(at=0, image=still)], 'Door moves')
                                    for name in ('Wide', 'Close')])
        with self.store.transaction() as db:
            workspace = self.store.workspace('owner', db)['workspace']
            workspace.update(projects=[self.project], active=self.project['id'])
            self.store.write_workspace('owner', workspace, db)

    def sample_media(self):
        path = self.media.temporary('.mp4')
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                        'color=white:s=108x192:r=24:d=5', '-an', '-c:v', 'libx264', str(path)], check=True)
        clip = dict(url=key(self.media.save('owner', path, 'guide.mp4', 'video/mp4', inspect(path))),
                    hasAudio=False, start=0, duration=5)
        return dict(outline=clip, clay=deepcopy(clip))

    def test_checkpoint_resume_and_stale_edit(self):
        body = dict(kind='motion', projectId=self.project['id'])
        response = self.api.post('/api/v1/jobs/plan', json=body)
        self.assertEqual(response.status_code, 200, response.text)
        plan = response.json()
        self.assertEqual(len(plan['rows']), 2)
        receipt = self.api.post('/api/v1/jobs', json={**body, 'planToken': plan['token'], 'requestId': uid()})
        self.assertEqual(receipt.status_code, 202, receipt.text)
        row = self.store.claim('test-lease', lane='analysis')
        self.assertEqual(row['id'], receipt.json()['ids'][0])
        context = Context(SimpleNamespace(store=self.store, stopped=threading.Event()), row)
        engine = SimpleNamespace(media=self.media)
        sample = self.sample_media()
        stage = Stage.model_validate(STAGE).model_dump(mode='json', exclude_none=True)
        with patch('server.motion_render.renderer_available'), patch('server.motion_guide.direct', return_value=stage) as director, \
                patch('server.motion_render.render', side_effect=[sample, RuntimeError('interrupted encode'), sample]):
            with self.assertRaisesRegex(RuntimeError, 'interrupted encode'):
                generate(row, context, engine)
            first, second = self.project['scenes']
            self.assertIn('motionGuide', self.store.scene('owner', self.project['id'], first['id'])[1])
            self.assertNotIn('motionGuide', self.store.scene('owner', self.project['id'], second['id'])[1])
            result = generate(row, context, engine)
            self.assertEqual(director.call_count, 2)
        self.store.finish(row['id'], 'test-lease', result)
        project, _ = self.store.scene('owner', self.project['id'], first['id'])
        self.assertTrue(all(guide_status(project).values()))
        self.assertNotEqual(project['scenes'][0]['takes'], preview_project(project, 'outline')['scenes'][0]['takes'])
        project['scenes'][0]['script'] += ' Late turn.'
        self.assertEqual(list(guide_status(project).values()), [False, False])
        with self.assertRaises(HTTPException):
            preview_project(project, 'outline')
        changed = project['scenes'][1]
        changed['motionGuide'] = {**changed['motionGuide'], 'poster': 'new-art'}
        job = dict(request=row['value']['request'])
        apply(project, job, result['motionRecords'])
        self.assertEqual(job['status'], 'stale')
        self.assertEqual(changed['motionGuide']['poster'], 'new-art')

    def test_stage_hierarchy_and_stationary_set(self):
        original = Stage.model_validate(STAGE).model_dump(mode='json', exclude_none=True)
        updated = deepcopy(original)
        updated['objects'][0]['position'][0] = 2.5
        updated['objects'][1]['position'][0] = 1.5
        result = retain_set(updated, [original])
        self.assertEqual(result['objects'][0]['position'], [0, 1, 3])
        self.assertEqual(result['objects'][1]['position'][0], 1.5)
        updated['objects'][0]['parent'] = 'wall'
        with self.assertRaises(ValidationError):
            Stage.model_validate(updated)

    def test_import_and_remove_silent_guides(self):
        project = self.project
        scene_id = project['scenes'][1]['id']
        def edit(**fields):
            scene = self.store.scene('owner', project['id'], scene_id)[1]
            data = dict(projectId=project['id'], sceneId=scene_id, revision=scene['revision'], **fields)
            return self.api.post('/api/v1/actions/update_scene', json=data, headers={'Idempotency-Key': uid()})
        sample = self.sample_media()
        bad = deepcopy(sample)
        bad['clay']['start'] = 2
        self.assertGreaterEqual(edit(motionGuide=bad).status_code, 400)
        res = edit(motionGuide=sample, motionSource='outline')
        self.assertEqual(res.status_code, 200, res.text)
        response = self.api.get('/api/v1/projects/' + project['id'] + '/motion')
        self.assertEqual(response.json()['scenes'], {scene_id: True})
        original = self.store.scene('owner', project['id'], scene_id)[0]
        archive = export_project_package(self.media, 'owner', original, lambda: None, lambda _: None)
        imported = json.loads(self.media.path('owner', archive).read_text(encoding='utf-8'))['project']
        self.assertTrue(imported['scenes'][1]['motionGuide']['currentAtExport'])
        imported['id'] = uid()
        imported['scenes'][0]['id'] = uid()
        saved = self.api.get('/api/workspace').json()
        saved['workspace']['projects'].append(imported)
        self.api.put('/api/workspace', json=saved).raise_for_status()
        status = self.api.get('/api/v1/projects/' + imported['id'] + '/motion').json()
        self.assertTrue(status['scenes'][scene_id])
        self.assertEqual(edit(motionGuide=None).status_code, 200)
        self.assertNotIn('motionGuide', self.store.scene('owner', project['id'], scene_id)[1])

    def test_h3_receives_the_selected_guide_and_rejects_a_stale_one(self):
        catalog = self.app.state.vault.catalog('owner')
        catalog['providers']['runpod'].update(key='fixture', baseUrl='https://api.runpod.ai/v2/fixture', enabled=True)
        self.app.state.vault.save_catalog('owner', catalog)
        project, shot = self.project, self.project['scenes'][0]
        model = 'runpod/minimax-h3'
        with self.store.transaction() as db:
            w = self.store.workspace('owner', db)['workspace']
            p = w['projects'][0]
            p.update(workMode='photo-video-prompt', videoModel=model)
            p['scenes'][0]['keys']['first'].update(image=shot['frames'][0]['image'], chosen=True)
            self.store.write_workspace('owner', w, db)
        clips = self.sample_media()
        edit = dict(projectId=project['id'], sceneId=shot['id'], revision=shot['revision'], motionSource='outline', motionGuide=clips)
        self.api.post('/api/v1/actions/update_scene', json=edit, headers={'Idempotency-Key': uid()}).raise_for_status()
        current = self.store.scene('owner', project['id'], shot['id'])[1]
        body = dict(kind='video', operation='single', projectId=project['id'], sceneId=shot['id'], model=model,
                    revision=current['revision'], alternatives=False)
        plan = self.api.post('/api/v1/jobs/plan', json=body).raise_for_status().json()
        self.assertEqual(plan['rows'][0]['motionGuideView'], 'outline')
        receipt = self.api.post('/api/v1/jobs', json={**body, 'requestId': uid(), 'planToken': plan['token']}).raise_for_status().json()
        job = self.store.job(receipt['ids'][0])['value']
        self.assertEqual(job['spec']['motionGuideView'], 'outline')
        self.assertIn('silent 3D staging guide', job['request']['prompt'])
        self.store.patch_job(receipt['ids'][0], dict(status='cancelled'))
        with self.store.transaction() as db:
            w = self.store.workspace('owner', db)['workspace']
            w['projects'][0]['scenes'][0]['script'] = 'A different action'
            self.store.write_workspace('owner', w, db)
        self.assertFalse(self.api.get('/api/v1/projects/' + project['id'] + '/motion').json()['scenes'][shot['id']])
        stale = self.api.post('/api/v1/jobs/plan', json=body).raise_for_status().json()
        self.assertEqual(stale['count'], 0)
        self.assertIn('схему движения', stale['rows'][0]['reason'])
