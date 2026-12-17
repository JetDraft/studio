import threading
import time
from fastapi import HTTPException

from .pipeline import analyze, transcribe_existing
from .project_files import drain_cleanup, working_job
from .store import uid


GENERATION_WORKERS = 10


class Context:
    def __init__(self, worker, row):
        self.worker, self.row = worker, row
        self.id = row['id']

    def state(self):
        return self.worker.store.job(self.id)['value']

    def check(self, db=None):
        if self.worker.stopped.is_set():
            raise InterruptedError('Воркер остановлен')
        try:
            job = self.worker.store.job(self.id, db=db)
        except HTTPException as error:
            if error.status_code == 404:
                raise InterruptedError('Задание удалено') from error
            raise
        if job['state'] != 'running' or job['lease'] != self.row['lease']:
            raise InterruptedError('Задание остановлено')
        return job['value']

    def patch(self, value):
        self.check()
        return self.worker.store.patch_job(self.id, value, self.row['lease'])

    def sleep(self, seconds):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            self.check()
            self.worker.stopped.wait(min(.5, max(0, until - time.monotonic())))


class Worker:
    def __init__(self, store, media, providers, vault, production=None):
        self.store, self.media, self.providers, self.vault = store, media, providers, vault
        self.production = production
        self.stopped = threading.Event()
        self.threads = [threading.Thread(target=self.loop, kwargs={'lane': 'export'},
                                         daemon=True, name='kontrplan-export')]
        if store.config.video_import:
            self.threads.append(threading.Thread(target=self.loop, kwargs={'lane': 'analysis'},
                                                 daemon=True, name='kontrplan-analysis'))
        if not store.config.manual_only:
            self.threads.extend(threading.Thread(target=self.loop, kwargs={'lane': 'generation'},
                                                 daemon=True, name=f'kontrplan-generation-{i + 1}')
                                for i in range(GENERATION_WORKERS))
            self.threads.append(threading.Thread(target=self.poll_stopped_runware, daemon=True,
                                                 name='kontrplan-runware-stop-status'))
            if production is not None:
                self.threads.append(threading.Thread(target=self.loop, kwargs={'assistant': True},
                                                     daemon=True, name='kontrplan-assistant'))

    def start(self):
        for thread in self.threads:
            thread.start()

    def stop(self):
        self.stopped.set()
        deadline = time.monotonic() + 5
        for thread in self.threads:
            thread.join(timeout=max(0, deadline - time.monotonic()))

    def check_stopped_runware(self):
        row = self.store.claim_stopped_runware_video()
        if row is None:
            return False
        changes = self.providers.stopped_runware_video_status(row['owner'], row['value'])
        if changes and not self.stopped.is_set():
            self.store.save_stopped_runware_status(row, changes)
        return True

    def poll_stopped_runware(self):
        while not self.stopped.is_set():
            checked = self.check_stopped_runware()
            self.stopped.wait(1 if checked else 3)

    def resolve_frames(self, row, context):
        from .store import find_scene
        from .studio import ref, pending_signature, selected_key, signature, timed_references_match
        job=context.state()
        if not job.get('frameJobs') or job.get('inputsResolved'):
            return
        workspace=self.store.workspace(row['owner'])['workspace']
        project,scene=find_scene(workspace,job['projectId'],job['sceneId'])
        frame_slots = job.get('frameSlots')
        size = job['spec']['resolution'] if frame_slots is not None else None
        signature_fields = dict(frame_slots=frame_slots, resolution=size, visual_details=job.get('includesVisualDetails', False),
                                shot_direction_details=job.get('includesShotDirections', False))
        if (pending_signature(project, scene, job['frameJobs'], **signature_fields) != job['pendingSignature']
                or not timed_references_match(scene, job['spec'])):
            raise ValueError('Сцена изменилась в ожидании кадров. Проверьте входы видеозадания.')
        for slot,identifier in job['frameJobs'].items():
            dependency=self.store.job(identifier,row['owner'])['value']
            if dependency['status']!='done' or dependency.get('output')!=scene['keys'][slot]['image']:
                raise ValueError('Опорный кадр не получен или заменён. Проверьте задания изображений.')
        from .video_models import BY_ID
        capacity = job.get('modelProfile', {}).get('params') or BY_ID.get(job['spec']['model'], {})
        slots = job.get('frameSlots', ('first','last')[:capacity.get('maxImages', 2)])
        images = {slot: image for slot in slots if (image := selected_key(scene, slot))}
        request = job['request']
        if request.get('timedKeyframes'):
            finished = {identifier: ref(images[slot]) for slot, identifier in job['frameJobs'].items()}
            frame_inputs = [dict(at=item['at'], media=finished[item['fromJob']]) if 'fromJob' in item else item
                            for item in request['images']]
        else:
            frame_inputs = [dict(media=ref(image)) for image in images.values()]
        context.patch(dict(inputsResolved=True,inputSignature=signature(project, scene, 'video', **signature_fields),revision=scene['revision'],
                           spec=dict(job['spec'],start=images.get('first',''),end=images.get('last','')),progress='',phase='preparing',
                           request=dict(request, images=frame_inputs)))

    def loop(self, *, lane=None, assistant=False):
        lease = uid()
        while not self.stopped.is_set():
            row = self.store.claim(lease, assistant=assistant, lane=lane)
            if not row:
                self.stopped.wait(.5)
                continue
            context = Context(self, row)
            heartbeat_done = threading.Event()

            def heartbeat():
                while not heartbeat_done.wait(5):
                    if not self.store.heartbeat(row['id'], lease):
                        return

            keeper = threading.Thread(target=heartbeat, daemon=True)
            keeper.start()
            token = working_job.set(row)
            try:
                kind = row['value']['kind']
                if kind == 'assistant':
                    from .assistant import run
                    result = run(row, context, self.production, self.providers)
                elif kind == 'analyze':
                    result = analyze(row, context, self.media)
                elif kind == 'continuity':
                    from .continuity import analyze as analyze_continuity
                    result = analyze_continuity(row, context, self.media)
                elif kind == 'motion':
                    from .motion_guide import generate
                    result = generate(row, context, self.providers)
                elif kind == 'transcribe':
                    result = transcribe_existing(row, context, self.media)
                elif row['value'].get('timelineScenes'):
                    from .timeline_audio import generate_timeline_audio
                    result = generate_timeline_audio(row, context, self.providers)
                elif kind == 'voiceover':
                    from .voiceover import generate_voice
                    result = generate_voice(row, context, self.providers)
                elif kind == 'voice-sample':
                    from .voice_samples import generate_voice_sample
                    result = generate_voice_sample(row, context, self.providers)
                elif kind == 'video' and row['value'].get('spec', {}).get('voiceSync'):
                    from .voice_sync import generate_sync
                    result = generate_sync(row, context, self.providers)
                elif kind == 'image' and row['value'].get('continuityReferences', {}).get('seam'):
                    from .route_frames import shared_guide
                    result = shared_guide(self.providers, row, context) or self.providers.generate(row, context)
                elif kind == 'export':
                    request = row['value']['request']
                    project = request['project']
                    def progress(value):
                        context.patch({'progress': value, 'phase': 'rendering'})
                    if request.get('format') == 'package':
                        from .project_files import export_project_package
                        result = {'export': {'file': export_project_package(self.media, row['owner'], project, context.check, progress)}}
                    else:
                        path, info = self.media.render(row['owner'], project, check=context.check, on_progress=progress)
                        poster = self.media.poster(row['owner'], path, check=context.check)
                        result = {'export': {'video': self.media.save(row['owner'], path, project['name'] + '.mp4', 'video/mp4', info),
                                             'poster': poster, **info}}
                else:
                    self.resolve_frames(row,context)
                    result = self.providers.generate(row, context)
                artifact = result.get('take') if kind == 'video' else result.get('export') if kind == 'export' else None
                if artifact and artifact.get('video'):
                    try:
                        from .review import scan
                        report = scan(self.media.path(row['owner'], artifact['video']), artifact['durationMs']/1000,
                                      check=context.check)
                        # Waveforms are rebuilt from the current mix when the reviewer opens.
                        report.pop('levels', None)
                        if len(report['points']) > 80:
                            report['totalPoints'] = len(report['points'])
                            report['points'] = report['points'][:80]
                        artifact['review'] = report
                    except InterruptedError:
                        raise
                    except Exception:
                        # A diagnostic failure must never discard an already paid-for take.
                        pass
                context.check()
                self.store.finish(row['id'], lease, result)
            except InterruptedError:
                pass
            except Exception as error:
                changes = {'status': 'error', 'error': self.vault.redact(row['owner'], str(error)), 'phase': 'failed'}
                if row['value']['kind'] == 'assistant':
                    changes['assistantState'] = None
                if getattr(error, 'provider_detail', None):
                    changes['providerError'] = self.vault.redact(row['owner'], error.provider_detail)
                try:
                    self.store.patch_job(row['id'], changes, lease)
                except HTTPException as missing:
                    if missing.status_code != 404:
                        raise
                except InterruptedError:
                    pass
            finally:
                working_job.reset(token)
                heartbeat_done.set()
                keeper.join(timeout=1)
                with self.store.connect() as db:
                    db.execute('UPDATE jobs SET lease_until=0,lease=NULL WHERE id=? AND lease=?', (row['id'], lease))
                    deleted = db.execute('DELETE FROM cleanup_leases WHERE job=? AND lease=?', (row['id'], lease)).rowcount
                if deleted:
                    drain_cleanup(self.store, row['owner'], row['value']['projectId'])
