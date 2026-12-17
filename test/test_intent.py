"""Author instructions from editing to the generation queue."""
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from fastapi import HTTPException
from fastapi.testclient import TestClient

from server.app import create_app
from server.assistant import author_input
from server.config import Config
from server.folder_content import materialize
from server.motion_guide import shot_input
from server.production import SceneInput, blank_scene, edit_scene
from server.shared_visuals import sync_shared_visuals
from server.shot_prompt import check_delivery, compose_action
from server.store import uid
from server.studio import native_request, plan_spec, signature


class ShotIntentTest(unittest.TestCase):
    def setUp(self):
        self.s = blank_scene(SceneInput(name='На косе', seconds=6, scriptFormat='action',
            firstPrompt='Нос катера в кадре.', lastPrompt='Берег остаётся позади.',
            script='Лена поворачивается к воде.\nЗвук: Ветер.\nМузыка: Гитара.').model_dump(exclude_none=True))
        self.s.update(direction=dict(visible='Лена одна', at=2.5, beat='Замечает кольцо', sound='Всплеск',
                                     costumes={'lena': 'Красная куртка'}, cut='Профиль', avoid='Без толпы'),
                      bindings={'lena': 'portrait'})
        self.actor = dict(id='lena', kind='Персонаж', name='Лена',
                          looks=[dict(id='portrait', name='Зимнее пальто', image='/media/s1-a.webp')])
        self.p = dict(id=uid(), name='Волга', style='', mode='create', resolution='768p', workMode='photo-prompt',
                      intent=dict(story='В финале она скажет да', preserve='Лес на горизонте', avoid='Без пальм'),
                      visuals=[self.actor], scenes=[self.s], customStyles=[])

    def video(self, mode='frames'):
        spec = plan_spec(self.p, self.s, 'video', 'runpod/minimax-h3', seconds=6, mode=mode)
        return native_request(self.p, self.s, spec)['prompt']

    def test_assistant_receives_current_intent_as_user_context_only(self):
        turn = dict(authorIntent=self.p['intent'], message='Проверь сцену', contextProject=self.p['id'])
        self.assertEqual(author_input(turn)['role'], 'user')
        self.assertIn('скажет да', author_input(turn)['content'])
        self.assertNotIn('скажет да', author_input(turn, historical=True)['content'])

    def test_delivery_by_channel_and_local_costume(self):
        s, p = self.s, self.p
        video = self.video()
        first, last = [native_request(p, s, plan_spec(p, s, 'image', 'gpt-image-2', slot))['prompt']
                       for slot in ('first', 'last')]
        for text in (first, last, video):
            for part in ('Лес на горизонте', 'Без пальм', 'Лена одна', 'Без толпы', 'Красная куртка'):
                self.assertIn(part, text)
            for part in ('скажет да', 'Зимнее пальто'):
                self.assertNotIn(part, text)
        self.assertIn('partially_preserved', video)
        self.assertIn('Beat at 2.5s: Замечает кольцо', video)
        self.assertIn('At 2.5s: Всплеск', video.partition('overall_soundscape:')[2])
        self.assertEqual(video.count('Всплеск'), 1)
        self.assertIn('non_diegetic_music: Гитара.', video)
        for part in ('Ветер', 'Всплеск', 'Гитара', 'Замечает кольцо'):
            self.assertNotIn(part, first + last)
        self.assertNotIn('Профиль', first)
        self.assertIn('Профиль', last)
        self.assertEqual(self.actor['looks'][0]['name'], 'Зимнее пальто')
        self.assertIn('Лес на горизонте', shot_input(p, s)['staging'])
        before = signature(p, s, 'video')
        p['intent']['story'] = 'Другой финал'
        self.assertEqual(before, signature(p, s, 'video'))
        p['intent']['avoid'] = 'Пасмурно'
        self.assertNotEqual(before, signature(p, s, 'video'))

    def test_timed_notes_once_with_or_without_images(self):
        for bindings in (self.s['bindings'], {}):
            self.s['bindings'] = bindings
            for mode in ('frames', 'reference'):
                text = self.video(mode)
                self.assertEqual(text.count('At 0s: Нос катера'), 1)
                self.assertEqual(text.count('At 6s: Берег'), 1)

    def test_only_visible_voices_need_portraits_and_bad_timing_is_reported(self):
        self.s.update(bindings={}, direction=dict(at=6, beat='Лена машет'))
        speech = dict(lines=[dict(character='Лена', offscreen=True)])
        def alerts():
            return check_delivery(self.p, self.s, {}, dict(durationMs=6000), speech)
        self.assertEqual(len(alerts()), 1)
        self.assertIn('Акцент', alerts()[0])
        speech['lines'][0]['offscreen'] = False
        self.assertIn('Лена', ' '.join(alerts()))
        self.p['workMode'] = 'photo-audio'
        self.assertIn('не получает', ' '.join(alerts()))

    def test_weighted_limit_keeps_both_ends_and_author_notes(self):
        warnings = []
        text = compose_action('A. ', 'Начало. ' + 'Длинная ремарка. ' * 500 + 'Финал.', '\nНе менять лицо.',
                              dict(promptLimit=400, nonAsciiLimit=200, promptReserve=12), warnings)
        self.assertLessEqual(sum(1 if c.isascii() else 2 for c in text), 388)
        self.assertTrue(text.startswith('A. Начало.'))
        self.assertTrue(text.endswith('Финал.\nНе менять лицо.'))
        self.assertEqual(len(warnings), 1)
        with self.assertRaises(HTTPException):
            compose_action('', 'план', 'очень длинные реплики', {'promptLimit': 10}, [])

    def test_costume_patch_and_clear_are_per_actor(self):
        edit_scene(self.s, dict(direction=dict(costumes={'igor': 'Жилет'})))
        self.assertEqual(self.s['direction']['costumes'], {'lena': 'Красная куртка', 'igor': 'Жилет'})
        edit_scene(self.s, dict(direction=dict(costumes={'lena': ''})))
        self.assertEqual(self.s['direction']['costumes'], {'igor': 'Жилет'})
        edit_scene(self.s, dict(direction={}))
        self.assertNotIn('direction', self.s)

    def test_copy_preserves_photo_without_resurrecting_deleted_looks(self):
        self.actor['folderVisualId'] = 'shared'
        self.p['folderId'] = 'folder'
        shared = dict(deepcopy(self.actor), id='shared')
        shared.pop('folderVisualId')
        shared['looks'][0]['id'] = 'canonical'
        workspace = dict(projects=[self.p], projectFolders=[dict(id='folder', content=dict(visuals=[shared]))])
        duplicate = deepcopy(workspace)
        variants = duplicate['projectFolders'][0]['content']['visuals'][0]['looks']
        variants.append(dict(variants[0], id='another'))
        with self.assertRaises(HTTPException):
            materialize(duplicate, dict(projects=[]))
        materialize(workspace, dict(projects=[]))
        self.assertEqual(self.s['bindings']['lena'], 'canonical')
        previous = deepcopy(workspace)
        shared['looks'][0]['id'] = 'alternate'
        materialize(workspace, previous)
        self.assertEqual(self.s['bindings'], {})

    def test_shared_look_outside_folder_resolves_ids_only_on_first_link(self):
        source = deepcopy(self.p)
        source['id'] = uid()
        source['visuals'][0]['looks'][0]['id'] = 'master'
        self.actor['sharedFrom'] = dict(projectId=source['id'], visualId='lena')
        projects = [source, self.p]
        sync_shared_visuals(projects)
        self.assertEqual(self.s['bindings']['lena'], 'master')
        previous = deepcopy(projects)
        source['visuals'][0]['looks'] = [dict(self.actor['looks'][0], id='replacement')]
        sync_shared_visuals(projects, previous)
        self.assertEqual(self.s['bindings'], {})

    def test_partial_edits_and_exact_preflight_in_isolated_queue(self):
        with tempfile.TemporaryDirectory() as folder, TestClient(
                app := create_app(Config(data=Path(folder), worker=False, manual_only=False))) as client:
            client.post('/api/session', json={}).raise_for_status()
            settings = '/api/studio/settings'
            client.put(settings + '/providers/runpod', json=dict(
                revision=client.get(settings).json()['revision'], adapter='runpod', label='Runpod',
                baseUrl='https://api.runpod.ai/v2/fixture-h3', key='fixture')).raise_for_status()
            created = client.post('/api/v1/projects', json=dict(
                name='Коса', workMode='photo-prompt', videoModel='runpod/minimax-h3', aspectRatio='9:16',
                resolution='768p', autoSoundtrack=False, intent=dict(story='Сюрприз', preserve='Волга'),
                scenes=[dict(name='Закат', seconds=6, direction=dict(action='Лена встаёт', gaze='Вправо',
                                                                    at=3, sound='Фонарь гаснет'))])).raise_for_status().json()
            project_id, first = created['projectId'], created['scenes'][0]
            url = '/api/v1/projects/' + project_id
            client.post('/api/v1/actions/update_scene', json=dict(
                projectId=project_id, sceneId=first['id'], revision=first['revision'],
                direction=dict(camera='Средний план', at=None))).raise_for_status()
            project = client.get(url).json()['project']
            scene = project['scenes'][0]
            self.assertEqual(scene['direction'], dict(action='Лена встаёт', gaze='Вправо',
                                                       sound='Фонарь гаснет', camera='Средний план'))
            body = dict(projectId=project_id, sceneId=scene['id'], revision=scene['revision'], kind='video', alternatives=False)
            def preview():
                return client.post('/api/v1/jobs/plan', json=body).raise_for_status().json()
            old = preview()
            self.assertEqual(old['count'], 1, old['rows'])
            client.post('/api/v1/actions/update_project', json=dict(projectId=project_id, updatedAt=project['updatedAt'],
                        intent=dict(avoid='Без вывесок'))).raise_for_status()
            self.assertEqual(client.get(url).json()['project']['intent'],
                             dict(story='Сюрприз', preserve='Волга', avoid='Без вывесок'))
            stale = client.post('/api/v1/jobs', json=dict(body, requestId=uid(), planToken=old['token']))
            self.assertEqual(stale.status_code, 409)
            plan = preview()
            preview_text = plan['rows'][0]['promptPreview']
            self.assertNotIn('Сюрприз', preview_text)
            for part in ('Волга', 'Без вывесок', 'Лена встаёт', 'Средний план', 'Вправо'):
                self.assertIn(part, preview_text)
            queued = client.post('/api/v1/jobs', json=dict(body, requestId=uid(), planToken=plan['token'])).raise_for_status().json()
            job = app.state.store.job(queued['ids'][0])['value']
            self.assertEqual(job['request']['prompt'], preview_text)
            self.assertNotIn('promptPreview', job['request'])
