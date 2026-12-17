"""Production v1 examples exercised by a token-only client with a disabled worker."""
import json
from io import BytesIO
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from server.app import create_app
from server.config import Config
from server.frame_review import check_character_opening, opening_context
from server.studio import native_request, plan_spec
from server.production_api import (FolderLibrary, FolderPage, FolderReceipt, ProjectChange, ProjectDetail,
                                   ProjectPage, ProjectRead, StopReceipt)
from server.production_views import (ContinuityView, DeletionPreview, MediaPage, MotionStatus, UnchangedWorkspace,
                                     UploadedAsset, WorkspaceView)
from server.store import uid


class AuthoringApiTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = create_app(Config(data=Path(folder.name), worker=False, manual_only=False))
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        c = self.client
        c.post('/api/session', json={}).raise_for_status()
        settings = '/api/studio/settings'
        c.put(settings + '/providers/runpod', json=dict(revision=c.get(settings).json()['revision'],
              label='Runpod', adapter='runpod', baseUrl='https://api.runpod.ai/v2/fixture', key='fixture')).raise_for_status()
        auth = c.post('/api/production-tokens', json={'name': 'Клиент монтажа'}).raise_for_status().json()
        c.cookies.clear()
        c.headers['Authorization'] = 'Bearer ' + auth['token']
        self.spec = c.get('/openapi.json').raise_for_status().json()
        body = self.example('projects', 'intent')
        result = self.post('projects', body)
        self.project = result['projectId']
        self.scene = result['scenes'][0]['id']
        self.first = ProjectChange.model_validate(result)

    def post(self, path, body, **kwargs):
        return self.client.post('/api/v1/' + path, json=body, **kwargs).raise_for_status().json()

    def example(self, path, key):
        request = self.spec['paths']['/api/v1/' + path]['post']['requestBody']
        return request['content']['application/json']['examples'][key]['value'].copy()

    def read(self):
        return self.post('actions/get_project', dict(projectId=self.project, sceneId=self.scene))

    def test_response_contracts(self):
        paths = self.spec['paths']
        for path, operations in paths.items():
            if path.startswith('/api/v1/'):
                for method, op in operations.items():
                    for code, response in op['responses'].items():
                        if code.startswith('2'):
                            self.assertTrue(response.get('content'), (method, path))
                            for media in response['content'].values():
                                self.assertTrue(media.get('schema'), (method, path))
        scene = '/api/v1/projects/{project_id}/scenes/{scene_id}'
        for path, types in [(scene + '/preview-film', {'video/mp4'}),
                            (scene + '/takes/{take_id}/filmstrip', {'image/jpeg'}),
                            (scene + '/audio', {'audio/mp4'}),
                            ('/api/v1/media/{media_id}/frames/{number}', {'image/png', 'image/jpeg'})]:
            content = paths[path]['get']['responses']['200']['content']
            self.assertEqual(set(content), types)
            for media in content.values():
                self.assertEqual(media['schema'], {'type': 'string', 'format': 'binary'})

        def fetch(path, model, **params):
            return model.model_validate(self.client.get('/api/v1/' + path, params=params).raise_for_status().json())

        folder = FolderReceipt.model_validate(self.post('folders', {'name': 'Кинопроверка'})).folder
        self.assertIn(folder, fetch('folders', FolderPage).folders)
        self.assertEqual(fetch('folders/' + folder.id + '/library', FolderLibrary).id, folder.id)
        self.assertIn(self.project, [p.id for p in fetch('projects', ProjectPage).projects])
        uploaded = self.client.post('/api/v1/media', files={'file': ('scene.json', b'{}', 'application/json')})
        asset = UploadedAsset.model_validate(uploaded.raise_for_status().json())
        self.assertIn(asset.reference, [m.reference for m in fetch('media', MediaPage).media])
        self.assertEqual(self.client.get(asset.downloadPath).content, b'{}')
        self.assertEqual(fetch('projects/' + self.project + '/motion', MotionStatus).scenes, {})
        self.assertTrue(fetch('projects/' + self.project + '/deletion', DeletionPreview).token)
        stamp = fetch('workspace', WorkspaceView).stamp
        self.assertEqual(fetch('workspace', UnchangedWorkspace, since=stamp).stamp, stamp)

    def test_swagger_and_catalog_share_patch_models_and_versions(self):
        paths = self.spec['paths']
        catalog = self.client.get('/api/v1/actions').raise_for_status().json()['actions']
        by_name = {item['name']: item for item in catalog}
        for name in ['update_scene', 'update_project', 'get_project', 'inspect_cut', 'set_keyframe', 'review_frame']:
            route = paths['/api/v1/actions/' + name]['post']
            schema = route['requestBody']['content']['application/json']['schema']['$ref'].split('/')[-1]
            self.assertEqual(schema, by_name[name]['parameters']['title'])
            self.assertEqual(set(self.spec['components']['schemas'][schema]['properties']),
                             set(by_name[name]['parameters']['properties']))
            self.assertIn({'ProductionToken': []}, route['security'])
        for path, operations in paths.items():
            if path.startswith('/api/v1/'):
                for op in operations.values():
                    self.assertIn({'ProductionToken': []}, op.get('security', []), path)

        detail = ProjectDetail.model_validate(self.client.get('/api/v1/projects/' + self.project).json())
        first = self.first
        self.assertEqual(detail.project.updatedAt, first.project.updatedAt)
        update = self.example('actions/update_project', 'rules')
        update.update(projectId=self.project, updatedAt=first.project.updatedAt)
        headers = {'Idempotency-Key': uid()}
        result = self.post('actions/update_project', update, headers=headers)
        self.assertEqual(result, self.post('actions/update_project', update, headers=headers))
        self.assertEqual(self.client.post('/api/v1/actions/update_project', json=update).status_code, 409)
        current = ProjectRead.model_validate(self.read())
        self.assertEqual(current.updatedAt, result['project']['updatedAt'])
        self.assertEqual(current.intent.story, detail.project.intent.story)
        self.assertEqual(current.intent.preserve, update['intent']['preserve'])
        for action, example in [('update_scene', 'camera'), ('update_scene', 'time'), ('set_keyframe', 'last')]:
            patch = self.example('actions/' + action, example)
            if action == 'update_scene':
                self.assertTrue(patch['direction'])
            patch.update(projectId=self.project, sceneId=self.scene, revision=current.scene.revision)
            ack = ProjectChange.model_validate(self.post('actions/' + action, patch))
            current = ProjectRead.model_validate(self.read())
            self.assertEqual(ack.scenes[0].revision, current.scene.revision)
            self.assertEqual(current.scene.direction.beat, detail.project.scenes[0].direction.beat)
        self.assertEqual(current.scene.direction.at, 3.5)
        self.post('actions/update_scene', dict(projectId=self.project, sceneId=self.scene,
                  revision=current.scene.revision, direction={'at': None}))
        current = ProjectRead.model_validate(self.read())
        self.assertIsNone(current.scene.direction.at)
        self.assertEqual(current.scene.direction.beat, detail.project.scenes[0].direction.beat)
        self.assertEqual(current.scene.direction.camera, self.example('actions/update_scene', 'camera')['direction']['camera'])
        self.assertEqual(current.scene.keys['last']['prompt'], patch['prompt'])
        multiple = ProjectRead.model_validate(self.post('actions/get_project', dict(projectId=self.project, sceneIds=[self.scene])))
        self.assertEqual(multiple.project.intent, current.intent)
        self.assertEqual(multiple.scenes[0], current.scene)
        self.assertEqual(self.client.get('/api/v1/jobs').json()['jobs'], [])

    def test_batch_text_is_optional_and_does_not_change_queue_identity(self):
        second = self.post('actions/add_scene', dict(projectId=self.project, name='Выход', seconds=6,
                           script='Катер отплывает.', direction=dict(at=7, beat='Поворот')))
        body = dict(kind='video', operation='batch', projectId=self.project)
        small = self.post('jobs/plan', body)
        detailed = self.post('jobs/plan', dict(body, includePrompts=True))
        self.assertEqual(detailed, self.post('actions/plan_generation', dict(body, includePrompts=True)))
        self.assertEqual(detailed['count'], 2, detailed['rows'])
        self.assertEqual(detailed['token'], small['token'])
        self.assertEqual(small['estimatedTotals'], detailed['estimatedTotals'])
        texts = {row['sceneId']: row['promptPreview'] for row in detailed['rows']}
        self.assertIn('Лена оглядывается', texts[self.scene])
        self.assertIn('Катер отплывает.', texts[second['scenes'][0]['id']])
        self.assertFalse(any('старого друга' in text for text in texts.values()))
        self.assertTrue(all('promptPreview' not in row for row in small['rows']))
        self.assertEqual(small['rows'][1]['promptWarnings'], detailed['rows'][1]['promptWarnings'])
        single = dict(body, operation='single', sceneId=self.scene)
        self.assertIn('promptPreview', self.post('jobs/plan', single)['rows'][0])
        self.assertNotIn('promptPreview', self.post('jobs/plan', dict(single, includePrompts=False))['rows'][0])
        self.assertEqual(self.client.get('/api/v1/jobs').json()['jobs'], [])
        submission = dict(body, requestId=uid(), planToken=small['token'])
        receipt = self.post('jobs', dict(submission, includePrompts=True))
        self.assertEqual(receipt, self.post('jobs', submission))
        for job_id in receipt['ids']:
            job = self.app.state.store.job(job_id)['value']
            self.assertEqual(job['request']['prompt'], texts[job['sceneId']])
            self.assertNotIn('includePrompts', job['request'])
        skipped = self.post('jobs/plan', dict(body, includePrompts=True))['rows']
        self.assertTrue(all(r['reason'] and 'promptPreview' not in r for r in skipped))
        stopped = StopReceipt.model_validate(self.post('jobs/stop', dict(jobIds=receipt['ids'])))
        self.assertCountEqual(stopped.ids, receipt['ids'])

    def test_realistic_cast_needs_reviewed_opening_through_plan_and_submission(self):
        def upload(color):
            data = BytesIO()
            Image.new('RGB', (72, 128), color).save(data, 'PNG')
            return self.client.post('/api/v1/media', files={'file': ('frame.png', data.getvalue(), 'image/png')}).raise_for_status().json()['reference']

        def change(name, **patch):
            return self.post('actions/' + name, dict(projectId=self.project, sceneId=self.scene,
                             revision=self.read()['scene']['revision'], **patch))

        sheet, still, replacement = [upload(color) for color in ['red', 'blue', 'green']]
        actor = self.post('actions/save_visual', dict(projectId=self.project, kind='Персонаж', name='Лена',
                          lookName='Три ракурса', image=sheet))['visual']
        change('bind_visual', visualId=actor['id'], lookId=actor['looks'][0]['id'])
        single = dict(kind='video', projectId=self.project, operation='single', sceneId=self.scene)
        batch = dict(kind='video', projectId=self.project, operation='batch')

        def blocked(state):
            for b in (single, batch):
                planned = self.post('jobs/plan', b)
                row, = planned['rows']
                self.assertEqual((planned['count'], row['characterOpening']), (0, state))
                self.assertTrue(row['reason'])
                self.assertNotIn('quote', row)
                self.assertEqual(planned, self.post('actions/plan_generation', b))
                result = self.client.post('/api/v1/jobs', json=dict(b, requestId=uid(), planToken=planned['token']))
                if b is single:
                    self.assertEqual(result.status_code, 409)
                else:
                    self.assertEqual(result.raise_for_status().json(), dict(ids=[], count=0, skipped=1))
            self.assertEqual(self.client.get('/api/v1/jobs').json()['jobs'], [])

        blocked('missing')
        change('set_keyframe', slot='last', image=still, chosen=True)
        blocked('missing')
        change('set_keyframe', slot='first', image=still, chosen=True)
        blocked('review')
        change('review_frame', slot='first', image=still)
        preview = self.post('jobs/plan', single)
        self.assertEqual(preview['count'], 1)
        self.assertEqual(preview['rows'][0]['characterOpening'], 'reviewed')
        self.assertIn('natural skin texture', preview['rows'][0]['promptPreview'])
        change('update_scene', direction={'costumes': {actor['id']: 'Льняная рубашка'}})
        blocked('review')
        inventory = self.post('actions/get_contact_sheet', {'projectId': self.project})
        self.assertEqual(inventory['counts']['reviewed'], 0)
        change('review_frame', slot='first', image=still)
        change('set_keyframe', slot='first', image=replacement, chosen=True)
        blocked('review')
        change('review_frame', slot='first', image=replacement)
        self.assertEqual(self.client.post('/api/v1/jobs', json=dict(single, requestId=uid(),
                         planToken=preview['token'])).status_code, 409)
        ready = self.post('jobs/plan', batch)
        receipt = self.post('jobs', dict(batch, planToken=ready['token'], requestId=uid()))
        request = self.app.state.store.job(receipt['ids'][0])['value']['request']
        self.assertEqual(request['images'][0], dict(at=0, media={'assetId': replacement[4:]}))
        self.assertEqual(request['visualReferences'][0]['media']['assetId'], sheet[4:])

    def test_reviewed_location_frame_replaces_only_its_own_cast_photo_in_h3(self):
        project = self.client.get('/api/v1/projects/' + self.project).json()['project']
        scene = project['scenes'][0]
        photo, opening, prop = ['srv:' + uid() for _ in range(3)]
        def visual(kind, image):
            return dict(id=uid(), name=kind, kind=kind, looks=[dict(id=uid(), image=image, name='Образ')])
        actor, bag = visual('Персонаж', photo), visual('Реквизит', prop)
        project['visuals'] = [actor, bag]
        scene['bindings'] = {v['id']: v['looks'][0]['id'] for v in project['visuals']}
        frame = scene['keys']['first']
        frame.update(chosen=True, image=opening, appearance=dict(image=opening, refs=[photo, prop]))
        frame['review'] = dict(image=opening, context=opening_context(project, scene))
        self.assertEqual(check_character_opening(project, scene, True)['characterOpening'], 'pending')
        for patch in [dict(mode='adapt'), dict(workMode='photo-video-prompt'), dict(reshoot={}), dict(style='ink')]:
            self.assertEqual(check_character_opening(dict(project, **patch), scene, False), {})

        def inputs(mode='reference'):
            spec = plan_spec(project, scene, 'video', 'runpod/minimax-h3', seconds=5, mode=mode)
            spec['resolution'] = '768p'
            request = native_request(project, scene, spec)
            self.assertEqual(request['images'], [dict(at=0, media={'assetId': opening[4:]})])
            return [item['media']['assetId'] for item in request['visualReferences']]

        self.assertEqual(inputs(), [prop[4:]])
        project['workMode'] = 'photo-prompt'
        self.assertEqual(inputs('frames'), [prop[4:]])
        for target in ['scene', 'first']:
            scene['frameReferences'] = [dict(target=target, image=photo, label='Нужен отдельный образ')]
            self.assertCountEqual(inputs('frames'), [photo[4:], prop[4:]])
        scene['frameReferences'] = []
        frame['appearance']['image'] = 'srv:' + uid()
        self.assertCountEqual(inputs('frames'), [photo[4:], prop[4:]])

    def test_token_reads_only_versioned_continuity(self):
        identifier = uid()
        job = dict(id=identifier, projectId=self.project, kind='continuity', status='done',
                   continuityPlan={'sourceKey': 'fixture', 'scenes': []})
        with self.app.state.store.transaction() as db:
            db.execute('INSERT INTO jobs(id,owner,state,document,created) VALUES(?,?,?,?,?)',
                       (identifier, 'owner', 'done', json.dumps(job), 1))
        path = '/projects/' + self.project + '/continuity/' + identifier
        result = self.client.get('/api/v1' + path).raise_for_status().json()
        self.assertEqual(result, dict(job['continuityPlan'], current=False))
        self.assertFalse(ContinuityView.model_validate(result).current)
        self.assertEqual(self.client.get('/api' + path).status_code, 401)
        self.assertEqual(self.client.get('/api/v1' + path, headers={'Authorization': 'Bearer invalid'}).status_code, 401)
        self.assertEqual(self.client.post('/api/v1/actions/inspect_cut',
                         json=dict(projectId=self.project, sceneId=self.scene)).status_code, 404)
