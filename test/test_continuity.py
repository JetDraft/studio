import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import numpy as np
from fastapi import HTTPException

from server.continuity import View, apply_guides, clip_key, find_returns, route_targets, select_anchors, share_boundaries, targets_key
from server.frame_composition import Composition, include_observed_detail, render_direction
from server.pipeline import scene
from server.route_events import CastReadings, camera_views, choose_detail, detect_pan_starts
from server.route_frames import (attach_frame_dependencies, blocking_guide, cast_subjects, previous_rendering,
                                 skipped_optional_guides, style_key, track_direction, tracked_pairs, wire_frame_jobs)
from server.route_motion import scale_knots
from server.route_timing import alignment_spans, turn_segment
from server.routes import plan
from server.runpod_video import workflow
from server.studio import h3_keyframes
from server.video_models import BY_ID, RUNPOD_H3


SOURCE_ASSET = '5ec260dd-5525-48a2-9a1f-4add5b60e4f5'
ORIGINAL = '/media/s1-a.webp'
RENDER = '/media/s1-b.webp'


def route_fixture():
    shot = scene('Plan', 0, 4, 'srv:' + SOURCE_ASSET, [dict(image=ORIGINAL, at=0)], '')
    project = dict(id='film', mode='adapt', workMode='photo-prompt', reshoot={}, style='photorealism', scenes=[shot])
    anchors = [dict(frame=0, time=0, at=0, image=ORIGINAL, reason='first'),
               dict(frame=90, time=3, at=3, image=ORIGINAL, reason='return',
                    link=dict(frame=0, time=0, method='region', box=[200, 300, 800, 520])),
               dict(frame=119, time=3.966667, at=4, image=ORIGINAL, reason='last')]
    job = dict(kind='continuity', status='done', projectId='film',
               continuityPlan=dict(sourceKey=targets_key(route_targets(project)),
               scenes=[dict(id=shot['id'], clip=clip_key(shot), asset=SOURCE_ASSET, anchors=anchors)]))
    return project, shot, job


class ContinuityTest(unittest.TestCase):
    def test_pan_anchor_keeps_initial_acceleration_and_ignores_a_jolt(self):
        shifts = [0] * 7 + [.012, .022, .045, .055, .044, .016, 0, 0, 0, 0, .08, 0, 0]
        spans = [(index, index / 30, delta) for index, delta in enumerate(shifts)]
        self.assertEqual(tuple(detect_pan_starts(spans)), (7,))

    def test_camera_view_uses_source_time_at_different_frame_rates(self):
        def pose(at):
            sweep = min(max(at - .25, 0.), .5) * .86
            swing = min(max(at - 1.2, 0.), .3) * .68 - min(max(at - 1.5, 0.), .28) * .72
            return sweep + swing

        for fps in (24, 30, 60):
            with self.subTest(fps=fps):
                motion = [(i, i / fps, pose(i / fps) - pose((i - 1) / fps)) for i in range(2 * fps)]
                keyframes = camera_views(motion)
                for at in (.75, 1.5):
                    self.assertTrue(any(abs(i / fps - at) <= 1 / fps for i in keyframes), keyframes)
                self.assertTrue(all(min(abs(i / fps - t) for t in (.75, 1.5, 1.78)) <= 2 / fps for i in keyframes))
                jitter = [(i, i / fps, (.003 if i % 2 else -.003)) for i in range(2 * fps)]
                self.assertEqual(camera_views(jitter), {})

    def test_camera_views_keep_slots_when_many_places_repeat(self):
        target = dict(start=0., duration=12., seconds=12.)
        points = np.empty((0, 2))
        histogram = np.zeros(192)
        views = [View(i, i / 25, points, None, histogram, [], 0.) for i in range(300)]
        returns = [[dict(frame=30 + 10 * i, time=(30 + 10 * i) / 25, into=150 + 10 * i,
                         at=(150 + 10 * i) / 25, method='region', box=[300, 300, 700, 500])] for i in range(9)]
        anchors, _ = select_anchors(views, returns, target, pans={242: 1.},
                                    camera_views=[(17, .36), (51, .17), (151, .62)])
        self.assertEqual(len(anchors), 8)
        self.assertEqual([a['frame'] for a in anchors if a['reason'] == 'camera_view'], [17, 51, 150])
        self.assertTrue(next(a for a in anchors if a['frame'] == 150)['link'])
        self.assertTrue(any(a['reason'] == 'pan_start' for a in anchors))

    def test_turn_alignment_keeps_neighboring_guides_and_video_duration(self):
        neighbors = [120, 171, 184, 207]
        segment = turn_segment(222, 171, 178, neighbors)
        self.assertEqual(segment, (154, 178, 171, 184))
        spans = alignment_spans(222, [segment])
        self.assertEqual(spans, [(0, 154, 154), (154, 178, 17), (178, 184, 13), (184, 222, 38)])
        self.assertEqual(sum(length for _, _, length in spans), 222)
        self.assertIsNone(turn_segment(222, 171, 171, neighbors))
        self.assertIsNone(turn_segment(222, 171, 182, neighbors))
        self.assertIsNone(turn_segment(222, 171, 178, [172, 178]))

    def test_scale_alignment_preserves_guide_frames_and_delays_an_early_exit(self):
        source = [(i, 1.9 * (i / 25) ** 3) for i in range(26)]
        take = [(i, 1.8 * (i / 21) ** 2) for i in range(22)]
        knots, before, after = scale_knots(source, take, 26, leaves_view=True)
        self.assertEqual(knots[0], (0, 0))
        self.assertEqual(knots[-2:], [(25, 21), (26, 26)])
        self.assertLess(after, before * .5)
        self.assertIsNone(scale_knots(source, source, 26))
        self.assertIsNone(scale_knots(source, [(i, -y) for i, y in take], 26))

    def test_scale_intervals_and_turns_compose_without_moving_guard_frames(self):
        scale = [(0, 26, [(0, 8, 12), (8, 26, 14)])]
        spans = alignment_spans(60, [(31, 47, 42, 54)], scale)
        self.assertEqual(spans, [(0, 8, 12), (8, 26, 14), (26, 31, 5),
                                 (31, 47, 11), (47, 54, 12), (54, 60, 6)])

    def test_brief_subject_gets_its_earliest_clear_source_view(self):
        rear = dict(track='a', kind='person', name='Фигура', pose='Идёт от камеры', box=[370, 690, 411, 832])
        trace = CastReadings.model_validate(dict(frames=[
            dict(number=1, figures=[]),
            dict(number=2, figures=[dict(rear, box=[370, 810, 403, 843])]),
            dict(number=3, figures=[rear]),
            dict(number=4, figures=[dict(rear, pose='Повернулась к камере')]),
            dict(number=5, figures=[]),
        ]))
        index, subject = choose_detail([10, 11, 12, 13, 14], trace)
        self.assertEqual(index, 12)
        self.assertEqual(subject.pose, rear['pose'])
        with_person = include_observed_detail(dict(subjects=[]), subject.model_dump(exclude={'track'}))
        self.assertEqual(len(with_person['subjects']), 1)
        self.assertIs(include_observed_detail(with_person, rear), with_person)

    def test_mechanical_character_is_preserved_in_readings_and_render_directions(self):
        robot = dict(kind='robot', name='Робот', pose='Едет к камере', box=[380, 500, 500, 660])
        vehicle = dict(robot, kind='vehicle', name='Машина', box=[0, 360, 340, 810])
        result = CastReadings.model_validate(dict(frames=[dict(number=1, figures=[]),
            dict(number=2, figures=[dict(robot, track='a'), dict(vehicle, track='b')]),
            dict(number=3, figures=[dict(robot, track='a')])]))
        index, subject = choose_detail([28, 30, 32], result)
        self.assertEqual((index, subject.kind), (30, 'robot'))
        still = Composition.model_validate(dict(scene='Улица', viewport=[0, 0, 1000, 1000],
                                                subjects=[robot, vehicle])).model_dump(mode='json')
        self.assertEqual(still['subjects'][1]['kind'], 'prop')
        self.assertEqual(cast_subjects(still), still['subjects'][:1])
        self.assertIn('1 robot', track_direction(cast_subjects(still)))
        self.assertIn('1 robot', render_direction(still, (1080, 1920), '9:16', False))

    def test_long_pose_keeps_the_figure_and_its_measurements(self):
        robot = dict(kind='robot', name='Робот', pose='Колесо направлено к выходу. ' * 20, box=[380, 500, 500, 660])
        reading = Composition.model_validate(dict(scene='Улица', viewport=[0, 0, 1000, 1000], subjects=[robot]))
        self.assertLessEqual(len(reading.subjects[0].pose), 400)
        self.assertEqual(reading.subjects[0].box, tuple(robot['box']))

    def test_partial_match_requires_multiple_frames_and_keeps_earlier_view(self):
        points = np.zeros((0, 2), dtype='float32')
        histogram = np.zeros(192, dtype='float32')
        region = dict(hues=(8, 0), box=[200, 300, 800, 520], aspect=5, fill=.67, amount=.05, center=(.51, .57), area=900)
        later = dict(region, box=[450, 410, 505, 440], aspect=3.6, area=90)
        views = [View(i, time, points, None, histogram, colors, .24 if i == 2 else 0.) for i, (time, colors) in enumerate([
            (0., [region]), (.2, [region]), (1.3, []), (3.1, [later]), (3.26, [later]),
            (3.9, [dict(later, hues=(8, 4))]),
        ])]
        returns = find_returns(views, (405, 720), lambda: None)
        self.assertEqual([[entry['into'] for entry in group] for group in returns], [[3, 4]])
        self.assertEqual(returns[0][0]['box'], region['box'])
        self.assertEqual(find_returns(views[:4], (405, 720), lambda: None), [])
        for view in views:
            view.motion = 0.
        self.assertEqual(find_returns(views, (405, 720), lambda: None), [])

    def test_share_boundary_only_when_the_source_view_continues(self):
        left = dict(frame=89, time=2.97, at=3, reason='last')
        right = dict(frame=90, time=3, at=0, reason='first')
        targets = [dict(start=0, duration=3), dict(start=3, duration=4)]
        shot = View(90, 3, np.empty((0, 2)), None, np.zeros(192), [], .20)
        plans = [([left], None), ([right], None)]
        share_boundaries([shot], targets, plans)
        self.assertEqual(plans[1][0][0], right)
        targets[1]['shareOpening'] = True
        share_boundaries([shot], targets, plans)
        self.assertEqual(plans[1][0][0], dict(left, reason='first', at=0))
        self.assertTrue(left['seam'])

    def test_apply_preserves_manual_key_rejects_stale_plan_and_is_idempotent(self):
        project, shot, job = route_fixture()
        shot['keys']['last'].update(image=RENDER, chosen=True)
        authored = deepcopy(shot['keys']['last'])
        self.assertEqual(apply_guides(project, job)[0], 2)
        self.assertEqual(shot['keys']['last'], authored)
        self.assertEqual(shot['keys']['first']['originalImage'], ORIGINAL)
        self.assertEqual(shot['middleKeys'][0]['at'], 3)
        self.assertEqual(shot['revision'], 2)
        self.assertEqual(apply_guides(project, job), (0, []))
        self.assertIn('Подготовьте все опоры', blocking_guide(shot, 'current-style-key'))
        shot['source']['start'] = .5
        self.assertIn('Исходный отрывок изменился', blocking_guide(shot, 'current-style-key'))
        with self.assertRaises(HTTPException) as rejected:
            apply_guides(project, job)
        self.assertEqual(rejected.exception.status_code, 409)

    def test_reference_and_cast_dependencies_follow_original_time(self):
        project, shot, plan = route_fixture()
        apply_guides(project, plan)
        style = style_key(project, shot, [])
        keys = [('first', shot['keys']['first']),
                ('middle:' + shot['middleKeys'][0]['id'], shot['middleKeys'][0]),
                ('last', shot['keys']['last'])]
        jobs = [dict(projectId=project['id'], sceneId=shot['id'], spec=dict(
            slot=slot, continuityGuide=frame['continuity'], continuityStyle=style)) for slot, frame in reversed(keys)]
        wire_frame_jobs(project, jobs, [], [])
        self.assertEqual(jobs[1]['continuityReferences']['location']['slot'], 'first')
        self.assertEqual(jobs[0]['continuityReferences']['cast']['slot'], keys[1][0])
        self.assertNotIn('continuityReferences', jobs[2])
        attach_frame_dependencies(jobs, UUID('3912e404-5058-4546-be58-36715bf6d9dc'))
        self.assertEqual(jobs[1]['continuityReferences']['location']['jobId'], jobs[1]['dependsOn'][0])
        self.assertNotEqual(jobs[1]['dependsOn'], jobs[0]['dependsOn'])

    def test_timed_final_key_stays_visible_when_h3_allocates_five_seconds(self):
        _, shot, _ = route_fixture()
        for key in shot['keys'].values():
            key.update(image=RENDER, chosen=True)
        guides, _ = h3_keyframes(shot, 4, {}, snap=True)
        graph, _ = workflow(dict(mode='reference-to-video', timedKeyframes=True, durationMs=5000, visibleDurationMs=4000,
                                 resolution='480p', audio=False, prompt='Scene', images=guides), ['first', 'last'], seed=1)
        self.assertEqual(graph['41']['inputs']['frame_idx'], 95)
        self.assertGreaterEqual(graph['6']['inputs']['length'], 120)

    def test_event_is_sent_on_its_middle_guide_time(self):
        _, shot, _ = route_fixture()
        shot['middleKeys'] = [dict(at=.634, image=RENDER, continuity={'event': 'camera_view'}),
                              dict(at=2.2, image=RENDER, continuity={'event': 'pan_start'}),
                              dict(at=3.4, image=RENDER, continuity={'event': 'detail'})]
        guides, directions = h3_keyframes(shot, 4, {}, snap=True)
        self.assertEqual([guide['at'] for guide in guides], [.634, 2.2, 3.4])
        self.assertEqual(guides[1]['event'], 'pan_start')
        self.assertNotIn('event', guides[2])
        self.assertIn('At 0.634s: Match the camera heading', directions[0])
        self.assertIn('At 2.2s: The picture at this instant is the start of the turn.', directions[1])
        self.assertIn('At 3.4s: Keep the small visible moving figure', directions[2])
        graph, _ = workflow(dict(mode='reference-to-video', timedKeyframes=True, durationMs=5000, visibleDurationMs=4000,
                                 resolution='480p', audio=False, prompt='Scene', images=guides), ['angle', 'turn', 'figure'], seed=1)
        self.assertEqual(graph['40']['inputs']['frame_idx'], 15)

    def test_use_completed_look_for_same_source_view_and_style(self):
        project, shot, analysis = route_fixture()
        project['visuals'] = []
        apply_guides(project, analysis)
        frame = shot['keys']['first']
        style = style_key(project, shot, [])
        prior = dict(sceneId=shot['id'], output=RENDER, spec=dict(
            continuityGuide=dict(frame['continuity'], image='/media/old-source.webp'),
            continuityStyle=style, script='', refs=[], style=project['style']))
        reused = previous_rendering(project, shot, frame, 'first', [prior], [])
        self.assertEqual(reused['image'], RENDER)
        self.assertEqual(reused['continuity'], frame['continuity'])
        project['style'] = 'clay-world'
        self.assertIs(previous_rendering(project, shot, frame, 'first', [prior], []), frame)

    def test_only_confirmed_optional_rejection_can_be_skipped(self):
        project, shot, analysis = route_fixture()
        apply_guides(project, analysis)
        middle = shot['middleKeys'][0]
        style = style_key(project, shot, [])
        rejected = dict(kind='image', status='error', submissionState='rejected', submissionAttempted=True,
                        spec=dict(continuityGuide=deepcopy(middle['continuity']), continuityStyle=style))
        self.assertEqual(skipped_optional_guides(shot, style, [rejected]), {'middle:' + middle['id']})
        self.assertEqual(skipped_optional_guides(shot, style, [dict(rejected, submissionState='uncertain')]), set())
        middle['continuity']['event'] = 'detail'
        rejected['spec']['continuityGuide']['event'] = 'detail'
        self.assertEqual(skipped_optional_guides(shot, style, [rejected]), set())

    def test_route_plan_sends_fractional_source_clip_with_timed_guides(self):
        project, shot, analysis = route_fixture()
        project.update(resolution='480p', visuals=[])
        apply_guides(project, analysis)
        settings, config = {}, SimpleNamespace(styles=[], runtime={})
        model = dict(BY_ID[RUNPOD_H3], configured=True)
        catalog = dict(video=[model])
        for seconds in (4., 9.243):
            shot['seconds'] = shot['source']['duration'] = seconds
            for _, frame in [
                ('first', shot['keys']['first']), ('middle', shot['middleKeys'][0]), ('last', shot['keys']['last']),
            ]:
                frame['continuity']['clip'] = clip_key(shot)
                frame.update(image=RENDER, chosen=True,
                             appearance=dict(image=RENDER, continuityStyle=style_key(project, shot, [])))
            with patch('server.routes.registry', return_value=catalog), patch('server.providers.registry', return_value=catalog):
                rows, jobs = plan(dict(jobs=[], prefs={}), project, dict(kind='video', operation='single',
                    inputMode='frames', model=RUNPOD_H3, sceneIds=[shot['id']]), settings, config)
            self.assertEqual(rows[0]['reason'], '')
            native = jobs[0]['request']
            self.assertEqual(native['referenceVideo']['endMs'], round(seconds * 1000))
            self.assertEqual(native['durationMs'], max(5000, round(seconds * 1000)))
            self.assertEqual(len(native['images']), 3)
            self.assertTrue(rows[0]['sourceMotion'])
            self.assertNotIn('referenceVideoAudio', native)

    def test_track_keeps_two_subjects_distinct_and_no_longer_visible_subjects_out(self):
        image = np.zeros((288, 512, 3), dtype=np.uint8)
        image[100:150:6, 100:150:7] = [255, 71, 30]
        image[105:161:5, 275:320:8] = [61, 180, 234]
        subjects = [dict(kind='person', box=[190, 335, 303, 550]), dict(kind='person', box=[530, 347, 635, 570])]
        self.assertEqual(tracked_pairs(image, image, subjects, list(reversed(subjects))), [(0, 1), (1, 0)])
        self.assertEqual(tracked_pairs(image, image, subjects, subjects[:1]), [(0, 0)])
