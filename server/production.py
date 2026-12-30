"""Typed production actions shared by the versioned API and the assistant."""
import json
from copy import deepcopy
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .assistant_files import document_part, read_document
from .directing import Direction, Finish, Intent
from .frame_review import contact_sheet, review_frame
from .media import inspect
from .model_catalog import role_id, role_ready, runtime_models
from .providers import registry
from .routes import new_project_video, preview_jobs, project_in, scene_audio_length, submit_jobs
from .soundtrack import remove_audio_version, select_audio_version
from .speech_languages import LANGUAGES
from .store import event, find_scene, now, public_job, uid
from .studio import AUDIO_LANES, fingerprint, key_for, validate_workspace
from .timeline_edits import split_scene, trim_scene
from .video_models import (DEFAULT_WORK_MODE, RUNPOD_H3_TEMPLATES, choose_project_video_model,
                           project_video_model, video_model_for_resolution, video_resolution, work_input)
from .video_preflight import duration_limit
from .voice_catalog import VOICES, VOICE_DESIGN_LANGUAGES, VOICE_GENDERS, VOICE_SAMPLE_DESCRIPTION_LIMIT, VOICE_SAMPLE_TEXT_LIMIT
from .voice_samples import preset_model, voice_design_description_limit, voice_design_model, voice_sample_models
from .voiceover import default_speech_model

Resolution = Literal['360p', '480p', '540p', '720p', '768p', '1080p', '1440p', '2160p']
AspectRatio = Literal['16:9', '9:16']
WorkMode = Literal['photo-prompt', 'photo-audio', 'photo-audio-prompt',
                   'photo-video-prompt', 'photo-audio-video-prompt']
VideoInputMode = Literal['frames', 'video', 'audio', 'voice', 'reference']
VisualKind = Literal['Персонаж', 'Фон', 'Реквизит']
Name = Annotated[str, Field(min_length=1, max_length=160)]
Seconds = Annotated[float, Field(gt=0, le=86400, allow_inf_nan=False)]
Position = Annotated[float, Field(ge=0, le=86400, allow_inf_nan=False)]
Id = Annotated[str, Field(min_length=1, max_length=160)]


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=False)


class NoneInput(Input):
    pass


class ProjectInput(Input):
    projectId: Id


class ReadProject(ProjectInput):
    sceneId: Id | None = None
    sceneIds: list[Id] | None = Field(None, min_length=1, max_length=100,
                                    description='Read several full scenes in timeline order. Omit both scene fields for the project overview.')


class CutInspection(ProjectInput):
    sceneId: Id
    takeId: Id | None = Field(None, description='Take of this scene to inspect. Defaults to the selected take.')
    at: Position | None = Field(None, description='Focus time in seconds from the start of this take. Defaults to direction.at.')


class ListModels(Input):
    projectId: Id | None = Field(None, description='Use the project format, compatible saved video profile and work mode.')
    workMode: WorkMode | None = Field(None, description='Preview this video work mode, including before project creation. Overrides the saved mode for this lookup only.')
    kind: Literal['image', 'video', 'audio'] | None = Field(None, description='Return this group in catalog. Effective defaults and audition profiles are still included.')
    configuredOnly: bool = Field(False, description='Return profiles with configured connections. Video and image defaults are chosen from that filtered catalog.')


class ListMedia(Input):
    projectId: Id | None = None
    limit: int = Field(50, ge=1, le=200)
    offset: int = Field(0, ge=0)


class DocumentInput(Input):
    asset: str = Field(pattern=r'^srv:[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$')
    offset: int = Field(0, ge=0)
    limit: int = Field(40000, ge=1, le=40000)


class FolderInput(Input):
    name: Annotated[str, Field(min_length=1, max_length=100)]


class Word(Input):
    start: Position
    end: Position
    text: str


class Cue(Input):
    start: Position
    end: Seconds
    text: str
    kind: Literal['speech', 'uncertain', 'vocal'] = 'speech'
    speaker: Literal['on', 'off', 'unknown'] = 'unknown'
    character: str | None = None
    voiceGender: Literal['female', 'male'] | None = Field(None, description='Voice type for this character when established by the script or the author.')
    language: str | None = None
    alternative: str | None = None
    words: list[Word] | None = None


class Dialogue(Input):
    status: Literal['ready', 'no_speech', 'no_audio', 'unavailable', 'error'] = 'ready'
    language: str = Field(description='Language code for the original dialogue, for example ru.')
    cues: list[Cue] = Field(description='Speaker cues with start and end in seconds from the beginning of the scene.')
    edited: bool = True
    languageMode: str | None = None
    engine: str | None = None


class SceneInput(Input):
    direction: Direction | None = Field(None, description='Staging for this shot. Use local character IDs for clothing after binding the looks.')
    name: Name
    seconds: Seconds = 6
    script: str = Field('', max_length=24000)
    scriptFormat: Literal['action', 'screenplay'] = Field('screenplay', description='Use action for a visual description with spoken lines supplied in dialogue.')
    firstPrompt: str = Field('', max_length=12000, description='Opening pose and composition. For live action character shots describe the actual location, light, costume, eyeline and framing. A reviewed first image is required for those shots.')
    lastPrompt: str = Field('', max_length=12000, description='Closing pose and composition. MiniMax H3 receives the text even without a closing image.')
    dialogue: Dialogue | None = None


class AudioFaderInput(Input):
    gain: float = Field(1, ge=0, le=1)
    fadeIn: float = Field(0, ge=0, le=86400)
    fadeOut: float = Field(0, ge=0, le=86400)


class SceneAudioFaderInput(AudioFaderInput):
    muted: bool = False


class FilmMusicInput(AudioFaderInput):
    url: str = Field(pattern=r'^srv:[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$', description='Reference of an uploaded MP3.')
    name: str | None = Field(None, min_length=1, max_length=512, description='Display name. Defaults to the uploaded filename.')
    duration: float | None = Field(None, gt=0, allow_inf_nan=False, description='Seconds. The server uses the measured duration of the file.')
    gain: float = Field(.35, ge=0, le=1)
    fadeIn: float = Field(.4, ge=0, le=86400)
    fadeOut: float = Field(.6, ge=0, le=86400)


class ReshootInput(Input):
    approvedTakeId: Id | None = None


class NewProject(Input):
    name: Name
    intent: Intent | None = None
    mode: Literal['create', 'edit', 'adapt'] = 'create'
    folderId: Id | None = None
    aspectRatio: AspectRatio = Field('16:9', description='Film format. Set 9:16 for a requested vertical film and 16:9 for landscape.')
    resolution: Resolution = Field('540p', description='Project resolution. Video planning uses it when the selected model supports it.')
    style: Id | None = None
    workMode: WorkMode | None = Field(None, description='Required video inputs for this project. Defaults to photo-audio-prompt when neither workMode nor videoModel is supplied.')
    videoModel: Id | None = Field(None, description='Explicit compatible profile ID from list_models. Omit to apply the studio assignment and automatic RunPod preference for the selected work mode.')
    reshoot: ReshootInput | None = Field(None, description='Generate a fresh image sequence from authored keyframes with MiniMax H3. Use an empty object to enable the workflow.')
    reuse: bool = Field(False, description='Return the existing same-name project in this folder, if present.')
    autoSoundtrack: bool = Field(True, description='Let the built-in assistant queue Speech and Effects once it completes the storyboard. Set false for a text-only draft, an explicit single-track request, postponed sound or a spending limit. Creating a project over REST only saves the project.')
    musicBed: FilmMusicInput | None = Field(None, description='Use an uploaded MP3 as the continuous film soundtrack. The URL is enough to attach it.')
    scenes: list[SceneInput] = Field(default_factory=list, max_length=100)


class ProjectEdit(ProjectInput):
    intent: Intent | None = Field(None, description='Patch only supplied fields. Empty object or null clears the brief.')
    finish: Finish | None = None
    updatedAt: int = Field(description='Current project updatedAt, read from get_project.')
    name: Name | None = None
    folderId: Id | Literal[''] | None = Field(None, description='Use an empty string to move out of a folder.')
    resolution: Resolution | None = None
    aspectRatio: AspectRatio | None = Field(None, description='Change the film format to 9:16 for vertical or 16:9 for landscape.')
    style: Id | None = None
    workMode: WorkMode | None = None
    videoModel: Id | None = None
    reshoot: ReshootInput | None = Field(None, description='Enable keyframe reshooting or approve the selected pilot take. Set null to return to ordinary generation.')
    voiceLanguage: str | None = None
    autoSoundtrack: bool | None = None
    fadeCuts: bool | None = None
    introTransition: dict | None = None
    outroTransition: dict | None = None
    audioMuted: dict[Literal['source', 'scene', 'voice', 'effects', 'model', 'music'], bool] | None = Field(
        None, description='Mute Speech, Effects or Film Music in preview and export. Source and scene are legacy keys.')
    musicBed: FilmMusicInput | None = Field(None, description='Uploaded continuous film music. Set null to detach it.')
    sceneIds: list[Id] | None = Field(None, description='Reorder scenes with an exact permutation of existing IDs.')


class LanguageEdition(ProjectInput):
    language: str = Field(description='Target speech language from list_models.voiceLanguages.')
    name: Name | None = None


class NewScene(SceneInput, ProjectInput):
    beforeSceneId: Id | None = None


class SceneVersion(ProjectInput):
    sceneId: Id
    revision: int = Field(ge=0, description='Current scene revision, read from get_project.')


class VideoReference(Input):
    url: str = Field(description='Owned srv: video reference returned by media upload.')
    poster: str = ''
    start: Position = 0
    duration: Seconds
    hasAudio: bool | None = None


class MotionMedia(Input):
    clay: VideoReference
    outline: VideoReference


class SoundPlacement(Input):
    soundId: Id
    at: float = Field(0, ge=0, lt=86400)
    gain: float = Field(.35, ge=0, le=1)
    offset: float | None = Field(None, ge=0, le=86400)


class SceneEdit(SceneVersion):
    direction: Direction | None = Field(None, description='Patch supplied notes only. Empty object or null clears them. Use at=null to clear the beat time.')
    takeLocked: bool | None = None
    acoustics: Literal['dry', 'auto', 'room', 'street', 'phone'] | None = None
    voiceShift: float | None = Field(None, ge=-10, le=10)
    effectsShift: float | None = Field(None, ge=-10, le=10)
    title: str | None = Field(None, max_length=180)
    updatedAt: int | None = Field(None, description='Current project updatedAt. Supply it to reject fader edits based on an older mix.')
    name: Name | None = None
    seconds: Seconds | None = None
    script: str | None = Field(None, max_length=24000)
    scriptFormat: Literal['action', 'screenplay'] | None = Field(None, description='Use action to keep this description out of speech synthesis.')
    dialogue: Dialogue | None = Field(None, description='Timed dialogue. Set null to clear it.')
    style: str | None = None
    sketch: str | None = None
    storyboard: bool | None = None
    frames: list[dict] | None = Field(None, description='Storyboard frames with at (seconds), image (srv: asset), id and origin.')
    middleKeys: list[dict] | None = Field(None, max_length=6, description='Selected intermediate keyframes, with id, at, image and sketch.')
    frameReferences: list[dict] | None = Field(None, max_length=32, description='Reference images with image, label and target (scene, first or last).')
    videoReference: VideoReference | None = Field(None, description='Explicit video reference for this scene. Set null to clear it.')
    motionGuide: MotionMedia | None = Field(None, description='Attach silent clay and outline clips of the same staging.')
    motionSource: Literal['original', 'clay', 'outline'] | None = Field(None, description='Source of motion in a MiniMax H3 video-reference mode.')
    transitionIn: dict | None = None
    transitionStart: dict | None = Field(None, description='Scene opening effect with type and frames at 24 fps.')
    transitionEnd: dict | None = Field(None, description='Scene closing effect with type and frames at 24 fps.')
    takeId: Id | Literal[''] | None = None
    previewTakeId: Id | Literal[''] | None = None
    muteTake: bool | None = None
    soundBindings: list[SoundPlacement] | None = Field(None, max_length=24,
        description='Replace the scene’s reusable sound placements. Use sound IDs from list_folder_library in this project folder.')
    audioLanes: dict[Literal['voice', 'effects', 'model', 'music'], SceneAudioFaderInput] | None = Field(
        None, description='Replace the faders for this scene. Preserve the settings of other lanes in the submitted map. '
                          'Fades are seconds and gain ranges from 0 to 1. A fader-only edit keeps the generation revision.')
    mix: dict[Literal['origin', 'voice', 'ambience', 'music'], dict] | None = Field(
        None, description='Patch audio layers with url (srv: asset), name, offset (seconds), gain (0–1) and muted.')


class FrameEdit(SceneVersion):
    slot: str = Field(pattern=r'^(first|last|middle:.+)$')
    prompt: str | None = Field(None, max_length=12000)
    image: str | None = None
    sketch: str | None = None
    chosen: bool | None = Field(None, description='Include or exclude the saved keyframe as an input to video generation.')
    geometryOnly: bool | None = Field(None, description='Use a local relative depth map of the original frame for image generation.')
    preserveSmallObjects: bool | None = Field(None, description='Preserve silhouettes. A configured vision profile reads the original photo and guides subject count, pose and screen size. Defaults to true in geometry mode.')
    references: list[dict] | None = Field(None, max_length=32)


class ContactSheet(ProjectInput):
    sceneIds: list[Id] | None = None


class ApplyContinuity(ProjectInput):
    jobId: Id


class ReviewFrame(SceneVersion):
    slot: str = Field(pattern=r'^(first|last|middle:.+)$')
    image: str
    checked: bool = True


class MiddleFrame(SceneVersion):
    at: Seconds
    prompt: str = Field(min_length=1, max_length=12000)


class Trim(SceneVersion):
    start: Position
    end: Seconds


class Split(SceneVersion):
    at: Seconds
    sharedReshootGuide: bool = Field(False, description='Share the boundary frame when splitting a reshoot scene with its original video.')


class AudioVersion(SceneVersion):
    jobId: Id = Field(description='Completed or stale scene audio job ID. Use the child job for a whole-timeline result.')
    previous: str = Field(description='Current URL of the affected mixer layer, or an empty string if it is empty.')


class DeleteAudioVersion(SceneVersion):
    model_config = ConfigDict(json_schema_extra={
        'if': {'required': ['jobId'], 'properties': {'jobId': {'type': 'string'}}},
        'then': {'properties': {'role': {'type': 'null'}}},
        'else': {'required': ['role'], 'properties': {'role': {'type': 'string'}}},
    })
    previous: str = Field(description='Current mix layer URL from get_project. For jobId use an empty string when the layer is empty. For role supply the mounted URL.')
    jobId: Id | None = Field(None, description='Scene version from get_jobs or list_jobs. Supply exactly one of jobId and role.')
    role: Literal['voice', 'ambience', 'music'] | None = Field(None, description='Scene mix layer to clear by URL, including an upload without a job. Project-wide film music is managed through update_project.musicBed.')


class DeleteVoiceSample(ProjectInput):
    visualId: Id
    lookId: Id | None = None
    trialId: Id
    previous: str = Field(min_length=1, description='Current audio URL of the audition to remove from the version list.')


class VoiceSample(Input):
    url: str
    name: str
    description: str | None = Field(None, max_length=VOICE_SAMPLE_DESCRIPTION_LIMIT)
    text: str | None = Field(None, max_length=VOICE_SAMPLE_TEXT_LIMIT)


class VisualVoice(Input):
    language: str
    preset: str | None = None
    sample: VoiceSample | None = None


class VisualMetadataInput(ProjectInput):
    visualId: Id | None = None
    kind: VisualKind | None = None
    name: Name | None = None
    lookId: Id | None = None
    lookName: Name | None = None
    description: str | None = Field(None, max_length=12000)
    lookContext: str | None = Field(None, max_length=1000, description='Age, era, place, outfit or situation where this look applies.')
    lookVoice: VisualVoice | None = Field(None, description='Voice for the selected look. Pass null to use the character’s default voice.')
    voice: VisualVoice | None = Field(None, description='Character voice from list_models.voicePresets or an uploaded audio sample. Set null to clear.')


class VisualInput(VisualMetadataInput):
    image: str | None = Field(None, description='Owned srv: image for a saved look. To generate a look, first create the visual and use submit_jobs.')


class Binding(SceneVersion):
    sourceProjectId: Id | None = None
    sourceFolderId: Id | None = Field(None, description='Use a canonical visual ID from this project folder’s library.')
    visualId: Id
    lookId: Id | Literal[''] = Field(description='ID of the saved look. Empty string clears the binding.')


class ClipInput(Input):
    source: str
    name: Name


class ImportProject(Input):
    id: str = Field(pattern=r'^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$')
    name: Name
    mode: Literal['edit', 'adapt']
    aspectRatio: AspectRatio = Field('16:9', description='Format of the new film. Set 9:16 when the author requests a vertical project.')
    folderId: Id | None = None
    videoModel: Id | None = None
    workMode: WorkMode | None = None


JobKind = Literal['image', 'video', 'audio', 'analyze', 'continuity', 'motion', 'transcribe', 'voiceover', 'voice-sample', 'audio-retry', 'export']


class JobInput(ProjectInput):
    kind: JobKind
    includePrompts: bool | None = Field(None, description='Preview only. Return promptPreview for eligible scene images and videos. Defaults to true for a single job and false for a batch. Does not affect warnings, price, planToken or submission.')
    motionNote: str | None = Field(None, max_length=2400, description='Direction for building the 3D motion guide, optionally for a single scene.')
    motionView: Literal['clay', 'outline'] | None = Field(None, description='For an MP4 export, render all current motion guides with the edit soundtrack.')
    operation: Literal['single', 'batch', 'look', 'voiceover-sync', 'folder-sound', 'film-music'] | None = Field(None,
        description='Use voiceover/batch for scene Speech or Effects and audio/film-music for one instrumental MP3 over the complete edit. A voice-sample job uses its kind alone.')
    model: str | None = Field(None, description='Explicit profile ID from list_models. For a project with a workMode, omitting model on video uses its compatible project profile. Frame jobs use the remembered image profile or the studio image assignment. Audio single/batch defaults to effectsModel and film-music to filmMusicModel. For voice-sample use voiceSampleModels for the selected method.')
    sceneIds: list[Id] | None = Field(None, min_length=1, description='Target scenes. Omit both scene fields to use the whole timeline.')
    sceneId: Id | None = Field(None, description='One target scene. For image, video or effects, defaults to a single job when operation is omitted.')
    slot: str | None = Field(None, description='Keyframe position. For image batches use first or last, or omit to include all positions.')
    retryJobId: Id | None = Field(None, description='Replace an unconfirmed submission for the same single image frame with a new paid request. Use only when the author requests a fresh generation.')
    revision: int | None = None
    seconds: Seconds | None = None
    resolution: Resolution | None = Field(None, description='A video generation tier from the selected model’s resolutions. '
                                               'Read video.resolution in the plan to verify the tier applied.')
    inputMode: VideoInputMode | None = Field(
        None, description='For projects with a workMode, omit to use the required input type for the selected model.')
    audio: bool | None = Field(None, description='Include the model-generated soundtrack when the video profile supports it. '
                              'Independent of useAudioReference, which selects the input recording.')
    motionReference: bool | None = None
    continuityMotion: bool | None = Field(None, description='Defaults to true for an H3 reshoot with automatic guides and a scene duration matching the original clip. Sends the original clip and enables automatic alignment of turns and changes in apparent figure size when supported by the rendered take. Set false to disable source motion guidance and alignment.')
    saveProjectResolution: bool | None = None
    start: str | None = None
    linkFirstFrame: bool | None = None
    continuityOnly: bool | None = Field(None, description='Limit an image batch to the automatic reshoot route guides.')
    planToken: str | None = Field(None, description='Token returned by plan_generation for these job arguments. Pass it to prevent submission if inputs or the price have changed.')
    alternatives: bool | None = Field(None, description='Set false to skip alternative video models in previews.')
    visualId: Id | None = Field(None, description='Character ID for voice-sample, or the visual to edit for look generation.')
    lookId: Id | None = Field(None, description='Optional look ID for a variant-specific character voice sample.')
    soundId: Id | None = None
    replaceLookId: Id | None = None
    expected: dict | None = None
    objectName: Name | None = None
    objectKind: VisualKind | None = None
    lookName: Name | None = None
    description: str | None = Field(None, max_length=12000,
        description='Look description, voice direction for a design audition (see voiceSampleModels[].descriptionLimit), instrumental film score (1–2000 characters), or optional sound effect prompt for audio single/batch.')
    lookContext: str | None = Field(None, max_length=1000, description='When this generated variant should be used.')
    reference: str | None = Field(None, description='Source image for look generation. Pass the srv: reference of an uploaded image here.')
    source: str | None = None
    sources: list[ClipInput] | None = None
    newProject: ImportProject | None = None
    name: Name | None = None
    split: bool | None = None
    describe: bool | None = None
    transcribe: bool | None = None
    speechLanguage: str | None = None
    targetLanguage: str | None = Field(None, description='Speech language code or original for a voiceover job. A voice-sample requires a concrete language from voiceLanguages and design also requires voiceDesignLanguages.')
    speechFirst: bool | None = Field(None, description='Use the current Speech and Effects planner. Defaults to true for a v1 voiceover/batch request.')
    useAudioReference: bool | None = Field(None, description='Use an audible Speech track as a video input when available. Set false to generate without it on compatible models.')
    timelineAudio: bool | None = Field(None, description='Request continuous batch audio for the whole timeline. Omit with a scene filter. Mounted speech uses each scene’s existing recording.')
    speech: bool | None = Field(None, description='Include the Speech track. Defaults to true for a voiceover batch.')
    speechProvider: Literal['runware', 'fal', 'runpod'] | None = Field(None, description='Optional adapter for ordinary speech. Use the provider field from catalog.audio. Omit for automatic selection.')
    speechModel: str | None = Field(None, description='Explicit ordinary speech profile ID. Without it, the planner considers the speech assignment, language, emotion and optional provider. Eligible lines with a saved voice sample use the reference-speech assignments.')
    speechSource: Literal['dialogue', 'mounted'] | None = Field(None, description='Speech source for voiceover/batch. The default dialogue uses the scene lines. Mounted revoices the current recording with current character voices, using saved lines or local transcription of the recording.')
    speechCharacter: Id | None = Field(None, description='Optional character visualId to cast for a mounted recording with no saved lines.')
    effectsModel: str | None = Field(None, description='Configured profile with role effects in catalog.audio for this voiceover/batch request.')
    musicModel: str | None = Field(None, description='Configured catalog.audio profile with storyMusic=true for voiceover/batch on Effects. For film-music or folder-sound use model.')
    effectSteps: int | None = Field(None, ge=5, le=30, description='Mirelo effects sampling steps. Defaults to 25.')
    promptInfluence: float | None = Field(None, ge=0, le=1, description='ElevenLabs sound effects prompt influence. Omit to use the provider default.')
    bpm: int | None = Field(None, ge=30, le=300, description='Tempo for ACE-Step film music, story cues or folder music, in beats per minute. Defaults to 90.')
    speechSpeed: float | None = Field(None, json_schema_extra={'minimum': .7, 'maximum': 1.2}, description='Playback speed multiplier for synthesized speech or a voice sample. Defaults to 1.')
    speechPause: float | None = Field(None, json_schema_extra={'minimum': 0, 'maximum': 3}, description='Pause between lines in seconds. Zero uses the scene timing.')
    speechEmotion: str | None = None
    ambience: bool | None = Field(None, description='Include location ambience and timed sound effects on Effects.')
    music: bool | None = Field(None, description='Include story music on Effects. A project musicBed supplies the score by default. Set false for speech-only or effects-only generation.')
    replaceMusic: bool | None = None
    ambiencePrompt: str | None = Field(None, description='Optional sound description of up to 450 characters. An empty description uses the scene or film sound design.')
    replaceAmbience: bool | None = None
    lipSync: bool | None = None
    replaceVoice: bool | None = Field(None, description='Allow new speech from scene dialogue to replace an existing recording. Set true when explicitly regenerating that scene.')
    line: int | None = None
    text: str | None = Field(None, description='Spoken audition text, 1–300 trimmed characters for kind=voice-sample, or replacement text for a selected voiceover line.')
    voicePitch: float | None = Field(None, ge=-6, le=6, description='Voice sample pitch shift in semitones. Defaults to 0.')
    voicePreset: str | None = Field(None, description='MiniMax preset for a character voice sample. For a new voice, pass description instead.')
    track: str | None = None
    takeId: Id | None = None
    delayMs: int | None = None
    exportFormat: Literal['mp4', 'package'] | None = Field(None, description='Select a movie or a portable .kontrplan.json project package for kind=export.')
    draft: bool | None = None
    animatic: bool | None = None
    jobIds: list[Id] | None = Field(None, min_length=1, max_length=2,
                                   description='Failed speech or ambience jobs to retry with kind=audio-retry and a sceneId.')


class JobSubmission(JobInput):
    requestId: str = Field(description='Stable UUID for retrying the same submission.', json_schema_extra={'format': 'uuid'})


class JobIds(Input):
    jobIds: list[Id] = Field(min_length=1, max_length=100)


class ListJobs(Input):
    projectId: Id | None = None
    batchId: Id | None = None
    timelineParent: Id | None = None
    sceneId: Id | None = None
    kind: JobKind | None = None
    status: Literal['queued', 'running', 'done', 'error', 'stale', 'cancelled'] | None = None
    limit: int = Field(100, ge=1, le=100)
    offset: int = Field(0, ge=0)


class JobControl(Input):
    jobId: Id
    action: Literal['cancel', 'resume', 'release']
    providerTaskId: Id | None = None
    confirm: bool | None = Field(None, description='Explicit authorization to release an unconfirmed paid submission.')


def clean_name(value):
    name = value.strip()
    if not name:
        raise HTTPException(400, 'Введите название.')
    return name


def blank_scene(value):
    scene = dict(id=uid(), name=clean_name(value['name']), seconds=value['seconds'], script=value['script'],
                 revision=1, sketch='', style='', frames=[], bindings={}, takes=[], takeId='', mix={
                     track: dict(url='', name='', gain=gain, muted=False)
                     for track, gain in (('origin', .8), ('voice', 1), ('ambience', .55), ('music', .35))},
                 keys={slot: dict(image='', sketch='', prompt=value[prompt])
                       for slot, prompt in (('first', 'firstPrompt'), ('last', 'lastPrompt'))})
    if value.get('direction'):
        scene['direction'] = value['direction']
    if value.get('scriptFormat') == 'action':
        scene['scriptFormat'] = 'action'
    if value.get('dialogue') is not None:
        scene['dialogue'] = value['dialogue']
    return scene


def project_info(project):
    return {field: project[field] for field in ('id', 'name', 'mode', 'folderId', 'updatedAt', 'videoModel', 'workMode',
                                                'aspectRatio', 'resolution', 'voiceLanguage', 'dubOf', 'autoSoundtrack', 'reshoot',
                                                'audioMuted', 'musicBed') if field in project} | {
        'sceneCount': len(project['scenes'])} | ({'wizard': True} if project.get('wizard') and not project['wizard'].get('approvedAt') else {})


def scene_info(scene):
    return {field: scene[field] for field in ('id', 'name', 'seconds', 'revision')}


def edit_scene(scene, value):
    patch = {k: v for k, v in value.items() if k not in ('projectId', 'sceneId', 'revision', 'updatedAt', 'mix', 'dialogue')}
    if 'direction' in patch:
        current = scene.get('direction') or {}
        notes = current | patch['direction'] if patch['direction'] else {}
        if notes.get('costumes'):
            outfits = current.get('costumes', {}) | notes['costumes']
            notes['costumes'] = {actor: text.strip() for actor, text in outfits.items() if text.strip()}
        patch['direction'] = {k: v for k, v in notes.items() if v or v == 0} or None
    if scene.get('takeLocked') and patch.get('takeLocked', True) and patch.get('takeId', scene['takeId']) != scene['takeId']:
        raise HTTPException(409, 'Сначала снимите утверждение дубля.')
    for field in ('direction', 'acoustics', 'title', 'effectsShift', 'voiceShift', 'takeLocked'):
        if field in patch and patch[field] is None:
            patch.pop(field)
            scene.pop(field, None)
    for field in ('takeId', 'previewTakeId'):
        if patch.get(field) and not any(take['id'] == patch[field] for take in scene['takes']):
            raise HTTPException(404, 'Дубль не найден.')
    if 'name' in patch:
        patch['name'] = clean_name(patch['name'])
    if 'videoReference' in patch and patch['videoReference'] is None:
        patch.pop('videoReference')
        scene.pop('videoReference', None)
    scene.update(patch)
    if 'dialogue' in value:
        scene.pop('dialogue', None)
        if value['dialogue'] is not None:
            scene['dialogue'] = value['dialogue']
    for track, layer in value.get('mix', {}).items():
        if any(field not in ('url', 'name', 'gain', 'muted', 'offset') for field in layer):
            raise HTTPException(400, 'Неизвестный параметр дорожки.')
        if any(field in layer and not isinstance(layer[field], str) for field in ('url', 'name')) or (
                'muted' in layer and not isinstance(layer['muted'], bool)):
            raise HTTPException(400, 'Проверьте настройки дорожки.')
        scene['mix'][track].update(layer)


def locate_visual(project, visual_id):
    visual = next((v for v in project['visuals'] if v['id'] == visual_id), None)
    if visual is None:
        raise HTTPException(404, 'Объект не найден.')
    return visual


def save_visual(project, value):
    if visual_id := value.get('visualId'):
        visual = locate_visual(project, visual_id)
        if visual.get('sharedFrom') and not visual.get('folderVisualId'):
            raise HTTPException(409, 'Редактируйте общий референс в исходном проекте.')
    else:
        if not value.get('name') or not value.get('kind'):
            raise HTTPException(400, 'Укажите имя и тип объекта.')
        visual = dict(id=uid(), looks=[])
        project['visuals'].append(visual)
    if 'name' in value:
        visual['name'] = clean_name(value['name'])
    if 'kind' in value:
        visual['kind'] = value['kind']
        if visual['kind'] != 'Персонаж':
            visual.pop('voice', None)
            for variant in visual['looks']:
                variant.pop('voice', None)
    if 'voice' in value:
        if value['voice'] is None:
            visual.pop('voice', None)
        else:
            visual['voice'] = value['voice']
    if value.keys() & {'lookId', 'lookName', 'image', 'description', 'lookContext', 'lookVoice'}:
        if look_id := value.get('lookId'):
            look = next((entry for entry in visual['looks'] if entry['id'] == look_id), None)
            if look is None:
                raise HTTPException(404, 'Образ не найден.')
        else:
            if not value.get('lookName') or not value.get('image'):
                raise HTTPException(400, 'Укажите название и изображение образа.')
            look = dict(id=uid())
            visual['looks'].append(look)
        for key, field in (('lookName', 'name'), ('description', 'description'), ('image', 'image'), ('lookContext', 'context')):
            if key in value:
                look[field] = clean_name(value[key]) if field == 'name' else value[key]
        if 'lookVoice' in value:
            if value['lookVoice'] is None:
                look.pop('voice', None)
            else:
                look['voice'] = value['lookVoice']
        if not look['image']:
            raise HTTPException(400, 'Укажите изображение образа.')
    for scene in project['scenes']:
        if visual['id'] in scene['bindings']:
            scene['revision'] += 1
    return visual


def bind_visual(workspace, project, scene, value):
    if folder_id := value.get('sourceFolderId'):
        from .folder_content import folder_for, project_visual
        folder = folder_for(workspace, folder_id)
        if not folder or project.get('folderId') != folder_id:
            raise HTTPException(422, 'Выберите материал из папки этого проекта.')
        visual = next((item for item in folder.get('content', {}).get('visuals', []) if item['id'] == value['visualId']), None)
        if visual is None:
            raise HTTPException(404, 'Объект не найден в библиотеке папки.')
        locals_ = [v for v in project['visuals'] if v.get('folderVisualId') == visual['id']]
        local = next((item for item in locals_ if item['id'] in scene['bindings']), locals_[0] if locals_ else None)
        if look_id := value['lookId']:
            if not any(look['id'] == look_id for look in visual['looks']):
                raise HTTPException(404, 'Образ не найден.')
            if local is None:
                local = project_visual({'id': uid()}, visual)
                project['visuals'].append(local)
            scene['bindings'][local['id']] = look_id
        elif local:
            scene['bindings'].pop(local['id'], None)
        return
    owner_project = project_in(workspace, value.get('sourceProjectId', project['id']))
    visual = locate_visual(owner_project, value['visualId'])
    if owner_project is project:
        local = visual
    else:
        source = visual.get('sharedFrom') or dict(projectId=owner_project['id'], visualId=visual['id'])
        if source['projectId'] == project['id']:
            local = locate_visual(project, source['visualId'])
        else:
            local = next((v for v in project['visuals'] if v.get('sharedFrom') == source), None)
            if local is None and value['lookId']:
                local = {k: v for k, v in visual.items() if k != 'folderVisualId'} | dict(id=uid(), sharedFrom=source)
                project['visuals'].append(local)
    if local is not None:
        if value['lookId']:
            if not any(look['id'] == value['lookId'] for look in local['looks']):
                raise HTTPException(404, 'Образ не найден.')
            scene['bindings'][local['id']] = value['lookId']
        else:
            scene['bindings'].pop(local['id'], None)


def scene_edit_action(name, workspace, project, scene, value):
    if name == 'update_scene':
        if 'soundBindings' in value:
            from .folder_content import folder_for
            folder = folder_for(workspace, project.get('folderId'))
            sounds = {sound['id'] for sound in (folder or {}).get('content', {}).get('sounds', [])}
            if any(binding['soundId'] not in sounds or binding['at'] >= value.get('seconds', scene['seconds'])
                   for binding in value['soundBindings']):
                raise HTTPException(422, 'Выберите звук из папки и позицию внутри сцены.')
        edit_scene(scene, value)
        if 'motionGuide' in value and value['motionGuide'] is None:
            scene.pop('motionGuide', None)
            scene['motionSource'] = 'original'
        elif 'motionGuide' in value:
            from .motion_guide import previous_key, source_key
            guide = scene['motionGuide']
            guide.update(sourceKey=source_key(project, scene), previousShot=previous_key(project, scene),
                         seconds=float(scene['seconds']), aspect=project.get('aspectRatio', '16:9'))
            for view in ('clay', 'outline'):
                if guide[view].get('hasAudio') is None:
                    guide[view]['hasAudio'] = False
        changed = set(value).difference(('projectId', 'sceneId', 'revision', 'updatedAt'))
        if changed and changed <= {'audioLanes', 'transitionStart', 'transitionEnd', 'takeLocked', 'title', 'acoustics', 'voiceShift', 'effectsShift'}:
            return {'projectId': project['id'], 'scenes': [scene_info(scene)]}
    elif name == 'set_keyframe':
        frame = key_for(scene, value['slot'])
        if frame is None:
            raise HTTPException(404, 'Ключевой кадр не найден.')
        if any(field in value and value[field] != frame.get(field, '') for field in ('image', 'sketch')):
            if 'image' in value and 'sketch' not in value:
                frame['sketch'] = ''
            frame['originalImage'] = value.get('sketch', frame.get('sketch')) or value.get('image', frame['image'])
            frame.pop('review', None)
            frame.pop('appearance', None)
            if not frame['originalImage']:
                frame.pop('geometryOnly', None)
        frame.update({field: value[field] for field in ('prompt', 'image', 'sketch', 'references',
                                                        'geometryOnly', 'preserveSmallObjects') if field in value})
        if 'chosen' in value or 'image' in value:
            frame['chosen'] = value.get('chosen', bool(frame['image']))
    elif name == 'bind_visual':
        bind_visual(workspace, project, scene, value)
    else:
        index = project['scenes'].index(scene)
        if name == 'trim_scene':
            start, end = value['start'], value['end']
            if not 0 <= start < end <= scene['seconds']:
                raise HTTPException(400, 'Проверьте границы фрагмента.')
            parts = [trim_scene(scene, start, end)]
        elif name == 'split_scene':
            if not 0 < value['at'] < scene['seconds']:
                raise HTTPException(400, 'Выберите позицию внутри сцены.')
            parts = split_scene(scene, value['at'])
            if value.get('sharedReshootGuide'):
                if project.get('mode') != 'adapt' or 'reshoot' not in project or not scene.get('source'):
                    raise HTTPException(409, 'Для общей опоры нужна пересъёмка сцены с исходным видео.')
                from .continuity import opening_key
                parts[1]['reshootJoin'] = opening_key(parts[1]['source'])
        else:
            parts = []
        project['scenes'][index:index + 1] = parts
        return {'projectId': project['id'], 'scenes': [scene_info(part) for part in parts]}
    scene['revision'] += 1
    return {'projectId': project['id'], 'scenes': [scene_info(scene)]}


@dataclass(frozen=True)
class Action:
    schema: type[Input]
    description: str
    edit: bool = False

    def definition(self, name):
        return dict(name=name, description=self.description, parameters=self.schema.model_json_schema())


class FolderLibraryInput(Input):
    folderId: Id = Field(description='Folder ID returned by list_projects.')


ACTIONS = {
    'list_projects': Action(NoneInput, 'List projects and folders in the current studio.'),
    'list_folder_library': Action(FolderLibraryInput, 'Read the canonical series assets and sounds. Returns exact visual, look and sound IDs with their time, place and episode uses. Read this before preparing a new episode in an existing folder.'),
    'get_project': Action(ReadProject, 'Read project intent and video limits. Use sceneId or sceneIds for complete scene inputs, direction and current revisions.'),
    'get_contact_sheet': Action(ContactSheet, 'List keyframes, review marks and job status in timeline order. Download srv: images from /api/v1/media/{media_id}.'),
    'inspect_cut': Action(CutInspection, 'Read author intent, direction, frame notes, assigned references and time-labelled JPEG samples of a take and its neighbouring cuts. Each images[].dataUrl contains a local frame. No jobs or model calls.'),
    'list_models': Action(ListModels, 'List profiles, effective defaults, role readiness and voice auditions. Use configuredOnly=true and workMode to preview a video workflow, or projectId for its saved choice. Automatic selection prefers a compatible RunPod connection. Each profile identifies its platform in provider and its studio connection in providerId.'),
    'list_media': Action(ListMedia, 'Find existing images, video and audio owned by the studio. Return usable media references and file metadata.'),
    'read_document': Action(DocumentInput, 'Read text from an uploaded script using its srv: reference. Follow nextOffset to read the rest.'),
    'create_folder': Action(FolderInput, 'Create a project folder or reuse the folder with this name.', True),
    'create_project': Action(NewProject, 'Create an editable project with ordered scenes. Omit workMode and videoModel for the default photo-audio-prompt workflow. Set musicBed for an uploaded MP3 that should play throughout the edit.', True),
    'update_project': Action(ProjectEdit, 'Patch the author intent, project setup, work mode, compatible model, scene order, film music or track mutes. Use the current updatedAt.', True),
    'create_language_edition': Action(LanguageEdition, 'Copy the edit, selected takes and shared visuals into a project for another voice language.', True),
    'add_scene': Action(NewScene, 'Add an editable scene, at the end unless beforeSceneId is supplied.', True),
    'update_scene': Action(SceneEdit, 'Patch direction notes or edit script, dialogue, storyboard, reference images, take selection, transition or audio mix. Use the current revision.', True),
    'set_keyframe': Action(FrameEdit, 'Set a keyframe description, image or sketch. Use chosen to control its inclusion in video inputs.', True),
    'add_middle_frame': Action(MiddleFrame, 'Plan an intermediate keyframe at a time inside the scene, with a shot description. It becomes a generation target without changing the timeline or dialogue.', True),
    'review_frame': Action(ReviewFrame, 'Mark the exact current frame as visually reviewed, or clear its mark. Inspect the image first and only record a review when authorized by the current assignment.', True),
    'apply_continuity': Action(ApplyContinuity, 'Apply the selected reshoot route analysis. Adds original timed depth guides and preserves manually selected keyframes.', True),
    'trim_scene': Action(Trim, 'Trim a scene to a range in scene-relative seconds, like the editor. Existing takes keep their proportional ranges and selections; use the explicit user instruction for this edit.', True),
    'split_scene': Action(Split, 'Split one scene at the given scene-relative second, preserving source and generated clip ranges.', True),
    'remove_scene': Action(SceneVersion, 'Remove a scene and cancel its jobs. Use only when the user explicitly requested the removal.', True),
    'save_visual': Action(VisualInput, 'Create or edit a character, background or prop and optionally save an uploaded image as a look. Use a canonical source project for reusable looks.', True),
    'bind_visual': Action(Binding, 'Use a saved look in a scene. Set sourceProjectId to reuse a character or other visual from another project.', True),
    'select_audio_version': Action(AudioVersion, 'Place a saved speech, ambience or music version in the scene. Read the current scene revision and matching mix URL first.', True),
    'delete_audio_version': Action(DeleteAudioVersion, 'Remove an audio version by jobId, or a mounted recording by role and its current URL. Use only when the author requests deletion.', True),
    'delete_voice_sample': Action(DeleteVoiceSample, 'Remove one character audition from its version list. Supply its trialId and current audio URL. Use only when the author requests deletion.', True),
    'plan_generation': Action(JobInput, 'Preview inputs, costs and skipped scenes without enqueueing work. For live action cast check characterOpening. Prepare missing first frames with image/first, inspect and review_frame before video. Check promptWarnings and promptPreview. Set includePrompts=true to read image or video texts for a batch. Use the returned token as planToken on submission.'),
    'submit_jobs': Action(JobInput, 'Enqueue an approved media job. Reuse the arguments and token from plan_generation. For a look use image/look. For Speech and Effects use voiceover/batch. For a character audition use voice-sample. For continuous film music use audio/film-music. For Sync-3 use video/voiceover-sync. Use audio-retry only for failed audio jobs.'),
    'get_jobs': Action(JobIds, 'Check status and outputs of production jobs.'),
    'list_jobs': Action(ListJobs, 'Find queued, active or completed jobs with filters such as projectId, sceneId, batchId and status.'),
    'stop_jobs': Action(JobIds, 'Stop selected active jobs and request remote cancellation where supported. Call get_jobs to check the outcome.'),
    'control_job': Action(JobControl, 'Cancel locally, resume result retrieval or release an unconfirmed submission with explicit author authorization.'),
}

ASSISTANT_ACTIONS = ACTIONS | {
    'get_contact_sheet': Action(ContactSheet, 'List keyframes, review marks and job status in timeline order. Open the returned images with inspect_images.'),
    'inspect_cut': Action(CutInspection, 'Inspect time-labelled samples of a video take and its neighbours against the project intent, direction and assigned references. Optionally focus on a local event time.'),
    'save_visual': Action(VisualMetadataInput, 'Create a character, background or prop, or edit metadata of an existing visual or look. Use submit_jobs with operation=look to generate the look image.', True),
}


def audio_model_catalog(settings):
    if not settings:
        return dict(defaults={}, rolesReady={}, voiceSampleModels=[], voiceDesignDescriptionLimit=VOICE_SAMPLE_DESCRIPTION_LIMIT)
    defaults = dict(speechModel=default_speech_model(settings), effectsModel=role_id(settings, 'effects'),
                    musicModel=role_id(settings, 'music'), filmMusicModel=role_id(settings, 'film-music'),
                    voiceReferenceModel=role_id(settings, 'voice-reference'),
                    russianVoiceReferenceModel=role_id(settings, 'russian-voice-reference'), voiceDesignModel=voice_design_model(settings),
                    voicePresetModel=preset_model(settings))
    ready = {role: bool(defaults[field]) for role, field in (
        ('effects', 'effectsModel'), ('music', 'musicModel'), ('film-music', 'filmMusicModel'),
        ('voice-reference', 'voiceReferenceModel'), ('russian-voice-reference', 'russianVoiceReferenceModel'),
        ('voice-design', 'voiceDesignModel'))}
    ready.update({role: role_ready(settings, role) for role in ('voice-director', 'sound-director', 'lip-sync')})
    return dict(defaults=defaults, rolesReady=ready, voiceSampleModels=voice_sample_models(settings),
                voiceDesignDescriptionLimit=voice_design_description_limit(settings))


def script_limits_for_model(model, project, work_mode):
    resolution = video_resolution(model, project.get('resolution', '540p'))
    model = video_model_for_resolution(model, resolution)
    limits = dict(modelId=model['id'], provider=model['provider'], label=model['label'], maxSeconds=duration_limit(model),
                  aspectRatio=project.get('aspectRatio', '16:9'), resolutions=model['resolutions'],
                  resolution=resolution)
    if work_mode:
        limits.update(workMode=work_mode, inputMode=work_input(work_mode, model))
    limits.update({field: model[field] for field in ('minSeconds', 'durations', 'integerSeconds') if field in model})
    return limits


class Production:
    def __init__(self, store, media, vault, control: Callable, stop: Callable):
        self.store, self.media, self.vault, self.control, self.stop = store, media, vault, control, stop

    def catalog(self, account, project_id=None, kind=None, configured_only=False, work_mode=None):
        config = self.store.config
        settings = self.vault.read(account) if not config.manual_only else {}
        catalog = registry(settings, config.runtime, choices=True) if not config.manual_only else dict(image=[], video=[], audio=[])
        if configured_only:
            catalog = {name: [item for item in items if item['configured']] for name, items in catalog.items()}
        audio = audio_model_catalog(settings)
        defaults = {key: value for key, value in audio['defaults'].items() if value is not None}
        if catalog['image']:
            defaults['imageModel'] = catalog['image'][0]['id']
        workspace = self.store.workspace(account, include_jobs=False)['workspace']
        project = project_in(workspace, project_id) if project_id is not None else None
        prefs = workspace['prefs']
        work_mode = work_mode or (project or {}).get('workMode')
        if work_mode:
            catalog['video'] = [item for item in catalog['video'] if work_mode in item['workModes']]
        limits = None
        if not config.manual_only:
            defaults['workMode'] = work_mode or DEFAULT_WORK_MODE
            mode = project['mode'] if project else 'create'
            model = project_video_model(project.get('videoModel'), mode, work_mode, catalog['video']) if project and work_mode else None
            if model is None:
                model = choose_project_video_model(catalog['video'], mode, defaults['workMode'], role_id(settings, 'video-default', prefs.get('model')))
            if model:
                defaults['videoModel'] = model['id']
                if work_mode:
                    limits = script_limits_for_model(model, project or {}, work_mode)
            if project and not work_mode:
                limits = self.script_video_limits(account, prefs, project)
        if kind:
            catalog = {kind: catalog[kind]}
        available = runtime_models(settings.get('_studio'), config.runtime)
        speech = available['transcription']
        return dict(audio, catalog=catalog, defaults=defaults, manualOnly=config.manual_only, videoImport=config.video_import,
                    speech=speech, speechLanguages=LANGUAGES, voiceLanguages=list(VOICES),
                    analysis=dict(configured=available['splitter'], vision=available['local-vision'], speech=speech),
                    voicePresets={language: presets for language, (_, presets) in VOICES.items()},
                    voicePresetGenders=VOICE_GENDERS, voiceDesignLanguages=sorted(VOICE_DESIGN_LANGUAGES),
                    timelineAudio=not config.manual_only, canRetryAudio=not config.manual_only,
                    scriptVideoLimits=limits,
                    styles=[{field: style[field] for field in ('id', 'name')} for style in getattr(config, 'styles', [])])

    def script_video_limits(self, account, prefs, project=None):
        config = self.store.config
        if config.manual_only:
            return None
        work_mode = DEFAULT_WORK_MODE if project is None else project.get('workMode')
        mode = (project or {}).get('mode', 'create')
        settings = self.vault.read(account)
        catalog = registry(settings, config.runtime, choices=True)['video']
        model = project_video_model((project or {}).get('videoModel'), mode, work_mode, catalog)
        if model is None and not work_mode:
            model = project_video_model(prefs.get('model'), mode, catalog=catalog)
        if model is None:
            preferred = role_id(settings, 'video-default', prefs.get('model'))
            model = choose_project_video_model(catalog, mode, work_mode, preferred)
            if not model:
                return None
        return script_limits_for_model(model, project or {}, work_mode)

    def check_planned_scenes(self, account, workspace, project, scenes):
        limits = self.script_video_limits(account, workspace['prefs'], project) if scenes else None
        if not limits:
            return
        too_long = [dict(name=scene['name'], seconds=scene['seconds'])
                    for scene in scenes if scene['seconds'] > limits['maxSeconds']]
        if too_long:
            raise HTTPException(422, dict(
                message='Разбейте эти сцены на последовательные планы по лимиту выбранной модели. '
                        'Сохраните весь текст, порядок действий и длительность эпизода.',
                model=limits, scenes=too_long,
            ))

    def assets(self, account, project_id, limit, offset):
        with self.store.connect() as db:
            rows = db.execute("""SELECT id,name,mime,size,metadata FROM media AS m WHERE owner=? AND
                (? IS NULL OR EXISTS(SELECT 1 FROM project_media WHERE owner=m.owner AND media=m.id AND project=?))
                ORDER BY rowid DESC LIMIT ? OFFSET ?""", (account, project_id, project_id, limit, offset))
            return [dict(assetId=row['id'], reference='srv:' + row['id'], downloadPath='/api/v1/media/' + row['id'], name=row['name'], mime=row['mime'],
                         size=row['size'], metadata=json.loads(row['metadata'])) for row in rows]

    def film_music(self, account, bed):
        asset_id = bed['url'][4:]
        asset = self.media.record(account, asset_id)
        message = 'На дорожку «Музыка» можно добавить MP3 со звуком.'
        if asset['mime'] != 'audio/mpeg':
            raise HTTPException(422, message)
        info = asset['metadata']
        if not {'hasAudio', 'hasVideo', 'durationMs'} <= info.keys():
            try:
                info = inspect(self.media.path(account, {'assetId': asset_id}))
            except (ValueError, RuntimeError) as error:
                raise HTTPException(422, message) from error
        if not info['hasAudio'] or info['hasVideo'] or not info['durationMs']:
            raise HTTPException(422, message)
        return dict(bed, name=bed.get('name') or asset['name'], duration=info['durationMs'] / 1000)

    def jobs(self, account, ids, *, allow_missing=False):
        placeholders = ','.join('?' for _ in ids)
        with self.store.connect() as db:
            rows = db.execute(f"""SELECT id,document FROM jobs WHERE owner=? AND id IN ({placeholders})
                AND json_extract(document,'$.kind')!='assistant'""", (account, *ids))
            found = {row['id']: public_job(json.loads(row['document'])) for row in rows}
        if not allow_missing and any(job_id not in found for job_id in ids):
            raise HTTPException(404, 'Задание не найдено.')
        return [found.get(job_id, dict(id=job_id, status='missing')) for job_id in ids]

    def list_jobs(self, account, value):
        predicates = ['owner=?', "json_extract(document,'$.kind')!='assistant'"]
        params = [account]
        for key in ('projectId', 'batchId', 'timelineParent', 'kind', 'status'):
            if key in value:
                predicates.append('state=?' if key == 'status' else f"json_extract(document,'$.{key}')=?")
                params.append(value[key])
        if scene_id := value.get('sceneId'):
            predicates.append("""(json_extract(document,'$.sceneId')=? OR json_extract(document,'$.lookTarget.sceneId')=?
                OR EXISTS (SELECT 1 FROM json_each(document, '$.timelineScenes') WHERE key=?))""")
            params.extend((scene_id, scene_id, scene_id))
        limit, offset = value['limit'], value['offset']
        with self.store.connect() as db:
            rows = db.execute(f"""SELECT document FROM jobs WHERE {' AND '.join(predicates)}
                ORDER BY created DESC,rowid DESC LIMIT ? OFFSET ?""", (*params, limit + 1, offset)).fetchall()
        return dict(jobs=[public_job(json.loads(row['document'])) for row in rows[:limit]],
                    nextOffset=offset + limit if len(rows) > limit else None)

    def execute(self, account, name, arguments, request_id, *, guard=None, review_source='author'):
        actions = ASSISTANT_ACTIONS if review_source == 'assistant' else ACTIONS
        action = actions.get(name)
        if not action:
            raise HTTPException(404, 'Действие не найдено.')
        try:
            parsed = action.schema.model_validate(arguments)
            value = parsed.model_dump(mode='json', exclude_none=True)
            # Defaults on a nested model are not an instruction to erase the author's other fields.
            field = {'update_project': 'intent', 'update_scene': 'direction'}.get(name)
            if field and field in parsed.model_fields_set:
                notes = getattr(parsed, field)
                value[field] = notes.model_dump(exclude_unset=True) if notes else None
        except ValidationError as error:
            raise HTTPException(422, error.errors(include_url=False, include_input=False, include_context=False)) from error
        nullable = {'update_scene': ('dialogue', 'videoReference', 'motionGuide'), 'save_visual': ('voice', 'lookVoice'),
                    'update_project': ('musicBed', 'reshoot')}.get(name, ())
        value.update({key: None for key in nullable if key in arguments and arguments[key] is None})
        if action.edit:
            return self.commit(account, name, value, request_id, guard, review_source)
        if name == 'list_models':
            return self.catalog(account, value.get('projectId'), value.get('kind'), value['configuredOnly'], value.get('workMode'))
        if name == 'list_media':
            return {'media': self.assets(account, value.get('projectId'), value['limit'], value['offset'])}
        if name == 'read_document':
            path = self.media.path(account, {'assetId': value['asset'][4:]})
            try:
                return document_part(read_document(path), value['offset'], value['limit'])
            except (ValueError, RuntimeError) as error:
                raise HTTPException(422, str(error)) from error
        if name == 'submit_jobs':
            return submit_jobs(self.store, self.media, self.vault, account, value | {'requestId': request_id}, guard=guard, agent=True)
        if name == 'plan_generation':
            return preview_jobs(self.store, self.vault, account, value, media=self.media, agent=True)
        if name == 'get_jobs':
            return {'jobs': self.jobs(account, value['jobIds'])}
        if name == 'list_jobs':
            return self.list_jobs(account, value)
        if name == 'stop_jobs':
            return self.stop(account, value, guard=guard, request_id=request_id)
        if name == 'control_job':
            return self.control(account, value['jobId'], value['action'], value, guard=guard, request_id=request_id)
        if name == 'inspect_cut':
            from .review import inspect_cut
            prepared = {}
            result = inspect_cut(self, account, parsed, prepared)
            for image in result['images']:
                image['dataUrl'] = prepared[image['asset']]['image_url']
            return result
        snapshot = self.store.workspace(account, include_jobs=name == 'get_contact_sheet', job_project=value.get('projectId'))
        workspace = snapshot['workspace']
        if name == 'list_projects':
            return dict(projects=[project_info(project) for project in workspace['projects']],
                        folders=[{field: f[field] for field in ('id', 'name')} for f in workspace.get('projectFolders', [])])
        if name == 'list_folder_library':
            from .folder_content import catalog, folder_for
            folder = folder_for(workspace, value['folderId'])
            if folder is None:
                raise HTTPException(404, 'Папка проекта не найдена.')
            return catalog(workspace, folder)
        project = project_in(workspace, value['projectId'])
        if name == 'get_contact_sheet':
            return contact_sheet(workspace, project, value.get('sceneIds'))
        limits = self.script_video_limits(account, workspace['prefs'], project)
        if scene_id := value.get('sceneId'):
            if 'sceneIds' in value:
                raise HTTPException(422, 'Укажите sceneId или sceneIds.')
            return dict(projectId=project['id'], updatedAt=project['updatedAt'],
                        scene=find_scene(workspace, project['id'], scene_id)[1],
                        **({'intent': project['intent']} if project.get('intent') else {}),
                        scriptVideoLimits=limits)
        if scene_ids := value.get('sceneIds'):
            scenes = [scene for scene in project['scenes'] if scene['id'] in scene_ids]
            if len(scenes) != len(set(scene_ids)):
                raise HTTPException(404, 'Одна из сцен не найдена.')
            overview = project_info(project)
            if project.get('intent'):
                overview['intent'] = project['intent']
            return dict(project=overview, scenes=scenes, scriptVideoLimits=limits)
        return dict(project=project | {'scenes': [scene_info(scene) for scene in project['scenes']]},
                    scriptVideoLimits=limits)

    def commit(self, account, name, value, request_id, guard, review_source='author'):
        stored_input = {k: v for k, v in value.items() if k != 'turnId'} if name == 'stage_project_wizard' else value
        digest = fingerprint(['production', name, stored_input, review_source] if name == 'review_frame' else ['production', name, stored_input])
        with self.store.transaction() as db:
            if guard:
                guard(db)
            prior = db.execute('SELECT * FROM submissions WHERE id=?', (request_id,)).fetchone()
            if prior:
                if prior['owner'] != account or prior['signature'] != digest:
                    raise HTTPException(409, 'Ключ запроса уже использован.')
                return json.loads(prior['receipt'])
            snapshot = self.store.workspace(account, db, include_jobs=name == 'remove_scene', job_project=value.get('projectId'))
            workspace = snapshot['workspace']
            result = self.edit(name, workspace, value, account, db, review_source)
            validate_workspace(workspace, account, self.media)
            project_id = result.get('projectId')
            project_ids = result.get('projectIds', [project_id] if project_id else [])
            if name not in ('delete_audio_version', 'delete_voice_sample'):
                for target in project_ids:
                    event(workspace, 'Проект изменён через API', project_in(workspace, target)['name'], target)
            self.store.write_workspace(account, workspace, db)
            result['revision'] = snapshot['revision'] + 1
            if project_id:
                persisted = self.store.workspace(account, db, include_jobs=False)['workspace']
                current_project = project_in(persisted, project_id)
                result['project'] = project_info(current_project)
                if name == 'save_visual':
                    result['visual'] = locate_visual(current_project, result['visual']['id'])
                if 'projectIds' in result:
                    result['projects'] = [project_info(project_in(persisted, target)) for target in project_ids]
            db.execute('INSERT INTO submissions VALUES(?,?,?,?)', (request_id, account, digest, json.dumps(result, ensure_ascii=False)))
            return result

    def delete_voice_sample(self, workspace, project, value, account, db):
        from .folder_content import folder_for

        visual = locate_visual(project, value['visualId'])
        folder_id, library_id = project.get('folderId'), visual.get('folderVisualId')
        if visual.get('sharedFrom') and not library_id:
            raise HTTPException(409, 'Откройте голос в исходном проекте.')
        source = visual
        if library_id:
            folder = folder_for(workspace, folder_id)
            source = next((item for item in (folder or {}).get('content', {}).get('visuals', []) if item['id'] == library_id), None)
            if source is None:
                raise HTTPException(404, 'Персонаж не найден в библиотеке папки.')
        look_id = value.get('lookId')
        if look_id:
            source = next((look for look in source['looks'] if look['id'] == look_id), None)
            if source is None:
                raise HTTPException(404, 'Образ не найден.')
        identifier, previous = value['trialId'], value['previous']
        trials = source.get('voiceTrials', [])
        trial = next((item for item in trials if item['id'] == identifier), None)
        saved = db.execute('SELECT document FROM jobs WHERE id=? AND owner=?', (identifier, account)).fetchone()
        if saved:
            job = json.loads(saved['document'])
            target = job.get('voiceSampleTarget') or {}
            same_actor = (job['projectId'] == project['id'] and target.get('visualId') == visual['id'] or
                          library_id and target.get('folderId') == folder_id and target.get('folderVisualId') == library_id)
            if (job['kind'] != 'voice-sample' or job['status'] != 'done' or job.get('audioVersionDeletedAt') or
                    not same_actor or target.get('lookId') != look_id or job.get('output') != previous):
                raise HTTPException(409, 'Проба голоса изменилась. Обновите список записей.')
            job.update(audioVersionDeletedAt=now(), updatedAt=now())
            db.execute('UPDATE jobs SET document=? WHERE id=? AND owner=?', (json.dumps(job, ensure_ascii=False), identifier, account))
        elif not trial:
            raise HTTPException(404, 'Проба голоса уже удалена.')
        if trial:
            if trial['url'] != previous:
                raise HTTPException(409, 'Проба голоса изменилась. Обновите список записей.')
            source['voiceTrials'] = [item for item in trials if item is not trial]
        event(workspace, 'Удалена проба голоса', visual['name'], project['id'], job_id=identifier if saved else None)
        return dict(projectId=project['id'], deleted=identifier)

    def edit(self, name, workspace, value, account, db, review_source):
        if name == 'stage_project_wizard':
            from .project_wizard import stage
            return stage(self, workspace, value, account, db)
        if name == 'create_folder':
            label = clean_name(value['name'])
            folders = workspace.setdefault('projectFolders', [])
            folder = next((f for f in folders if f['name'].casefold() == label.casefold()), None)
            if folder is None:
                folder = dict(id=uid(), name=label)
                folders.append(folder)
            return {'folder': folder}
        if name == 'create_project':
            label = clean_name(value['name'])
            folder = value.get('folderId')
            project = next((p for p in workspace['projects'] if value['reuse'] and p.get('folderId') == folder
                            and p['name'].casefold() == label.casefold()), None)
            reused = project is not None
            if project is None:
                config = self.store.config
                video_options = value
                if review_source == 'assistant' and not config.manual_only:
                    video_options = {'workMode': DEFAULT_WORK_MODE} | value
                video = new_project_video(video_options, workspace['prefs'].get('model'), self.vault.read(account), config)
                if review_source == 'assistant':
                    self.check_planned_scenes(account, workspace, dict(video, mode=value['mode']), value['scenes'])
                preferred = workspace['prefs'].get('defaultStyle') or {}
                project = dict(id=uid(), name=label, mode=value['mode'], aspectRatio=value['aspectRatio'],
                               resolution=value['resolution'], style=value.get('style') or preferred.get('id') or 'model-default',
                               autoSoundtrack=value['autoSoundtrack'], created=now(), visuals=[],
                               scenes=[blank_scene(scene) for scene in value['scenes']],
                               customStyles=[preferred] if preferred.get('category') == 'custom' else [])
                if value.get('intent'):
                    project['intent'] = value['intent']
                if folder:
                    project['folderId'] = folder
                if music := value.get('musicBed'):
                    project.update(musicBed=self.film_music(account, music), audioMuted={'music': False})
                project.update(video)
                if value.get('reshoot') is not None:
                    project['reshoot'] = {}
                if not workspace['projects']:
                    workspace['active'] = project['id']
                workspace['projects'].append(project)
            return dict(projectId=project['id'], scenes=[scene_info(scene) for scene in project['scenes']], reused=reused)

        project = project_in(workspace, value['projectId'])
        if 'updatedAt' in value and project.get('updatedAt') != value['updatedAt']:
            raise HTTPException(409, 'Проект изменился. Прочитайте его ещё раз.')
        if name == 'delete_voice_sample':
            return self.delete_voice_sample(workspace, project, value, account, db)
        if name == 'apply_continuity':
            from .continuity import apply_guides
            from .route_frames import previous_rendering
            job = self.store.job(value['jobId'], account, db)['value']
            rows = db.execute("""SELECT document FROM jobs WHERE owner=? AND state='done'
                              AND json_extract(document, '$.projectId')=? AND json_extract(document, '$.kind')='image'
                              AND json_extract(document, '$.spec.continuityGuide') IS NOT NULL
                              ORDER BY created DESC""", (account, project['id'])).fetchall()
            old = [record for (document,) in rows if (record := json.loads(document)).get('output')]
            styles = getattr(self.store.config, 'styles', []) + project.get('customStyles', [])
            count, scenes = apply_guides(project, job, lambda scene, frame, slot: previous_rendering(
                project, scene, frame, slot, old, styles))
            if count:
                event(workspace, 'Поставлены опоры по маршруту', f'{count} кадров', project['id'], job_id=job['id'])
            return dict(projectId=project['id'], guideCount=count, scenes=[scene_info(scene) for scene in scenes])
        if name == 'create_language_edition':
            language = value['language']
            if language not in VOICES:
                raise HTTPException(422, 'Выберите язык из каталога голосов студии.')
            edition = deepcopy(project)
            if edition.get('wizard'):
                edition['wizard'].pop('turnId', None)
            edition.update(id=uid(), name=clean_name(value.get('name') or f"{project['name']} · {VOICES[language][0]}"),
                           created=now(), dubOf=project['id'], voiceLanguage=language)
            for scene in edition['scenes']:
                scene['id'] = uid()
            for visual in edition['visuals']:
                visual.setdefault('sharedFrom', dict(projectId=project['id'], visualId=visual['id']))
            workspace['projects'].append(edition)
            return dict(projectId=edition['id'], scenes=[scene_info(scene) for scene in edition['scenes']])
        if name == 'update_project':
            scenes = {scene['id']: scene for scene in project['scenes']}
            if 'sceneIds' in value:
                order = value['sceneIds']
                if len(order) != len(scenes) or set(order) != set(scenes):
                    raise HTTPException(409, 'Укажите все актуальные сцены в нужном порядке.')
                project['scenes'] = [scenes[scene_id] for scene_id in order]
            if 'name' in value:
                value = value | {'name': clean_name(value['name'])}
            if 'audioMuted' in value:
                mutes = value['audioMuted']
                if 'scene' in mutes:
                    mutes = dict.fromkeys(AUDIO_LANES, mutes['scene']) | mutes
                value['audioMuted'] = project.get('audioMuted', {}) | mutes
            if music := value.get('musicBed'):
                value['musicBed'] = self.film_music(account, music)
                if not project.get('musicBed'):
                    value['audioMuted'] = {'music': False} | project.get('audioMuted', {}) | value.get('audioMuted', {})
            reshoot = value.get('reshoot', project.get('reshoot'))
            if 'workMode' in value and value['workMode'] != 'photo-prompt' and 'reshoot' not in value:
                value['reshoot'] = reshoot = None
            if 'workMode' in value or 'videoModel' in value or 'reshoot' in value:
                work_mode = value.get('workMode', project.get('workMode'))
                model_id = value.get('videoModel')
                settings = self.vault.read(account, db)
                catalog = registry(settings, self.store.config.runtime)['video']
                previous_model = project_video_model(project.get('videoModel'), project['mode'], work_mode, catalog)
                if model_id is None and previous_model and (reshoot is None or
                        previous_model.get('templateId', previous_model['id']) in RUNPOD_H3_TEMPLATES):
                    model_id = previous_model['id']
                value.update(new_project_video(dict(mode=project['mode'], workMode=work_mode, videoModel=model_id, reshoot=reshoot),
                                               workspace['prefs'].get('model'), settings, self.store.config))
            if 'intent' in value:
                brief = value.pop('intent')
                if brief:
                    project['intent'] = project.get('intent', {}) | brief
                else:
                    project.pop('intent', None)
            project.update({k: v for k, v in value.items() if k not in ('projectId', 'updatedAt', 'sceneIds')})
            if project.get('finish') is None:
                project.pop('finish', None)
            if project.get('musicBed') is None:
                project.pop('musicBed', None)
            if project.get('reshoot') is None:
                project.pop('reshoot', None)
            if project.get('folderId') == '':
                project.pop('folderId')
            return {'projectId': project['id']}
        drafting_scenes = review_source == 'assistant'
        if name == 'add_scene':
            if drafting_scenes:
                self.check_planned_scenes(account, workspace, project, [value])
            scene = blank_scene(value)
            if before := value.get('beforeSceneId'):
                existing = find_scene(workspace, project['id'], before)[1]
                project['scenes'].insert(project['scenes'].index(existing), scene)
            else:
                project['scenes'].append(scene)
            return dict(projectId=project['id'], scenes=[scene_info(scene)])
        if name == 'save_visual':
            return dict(projectId=project['id'], visual=save_visual(project, value))
        _, scene = find_scene(workspace, project['id'], value['sceneId'])
        if scene['revision'] != value['revision']:
            raise HTTPException(409, 'Сцена изменилась. Прочитайте её ещё раз.')
        if name == 'select_audio_version':
            job = self.store.job(value['jobId'], account, db)['value']
            select_audio_version(project, scene, job, scene_audio_length(self.media, account), value['previous'])
            return dict(projectId=project['id'], selected=job['id'], scenes=[scene_info(scene)])
        if name == 'delete_audio_version':
            if bool(value.get('jobId')) == bool(value.get('role')):
                raise HTTPException(422, 'Укажите версию задания или дорожку с записью.')
            if role := value.get('role'):
                from .soundtrack import clear_audio_layer
                if not value['previous'] or scene['mix'][role]['url'] != value['previous']:
                    raise HTTPException(409, 'Дорожка изменилась. Проверьте запись перед удалением.')
                clear_audio_layer(scene, role)
                event(workspace, 'Удалена запись из монтажа', scene['name'], project['id'])
                return dict(projectId=project['id'], deleted=value['previous'], scenes=[scene_info(scene)])
            job = self.store.job(value['jobId'], account, db)['value']
            remove_audio_version(project, scene, job, value['previous'])
            job.update(audioVersionDeletedAt=now(), updatedAt=now())
            db.execute('UPDATE jobs SET document=? WHERE id=? AND owner=?',
                       (json.dumps(job, ensure_ascii=False), job['id'], account))
            event(workspace, 'Удалена версия аудио', scene['name'], project['id'], job_id=job['id'])
            return dict(projectId=project['id'], deleted=job['id'], scenes=[scene_info(scene)])
        if (drafting_scenes and name == 'update_scene' and value.get('seconds', scene['seconds']) != scene['seconds']
                and not scene.get('source') and not scene['takes']):
            self.check_planned_scenes(account, workspace, project, [scene | value])
        if name == 'review_frame':
            review_frame(self.media, account, project, scene, value['slot'], value['image'], value['checked'], review_source)
            return dict(projectId=project['id'], scenes=[scene_info(scene)])
        if name == 'add_middle_frame':
            if not 0 < value['at'] < scene['seconds'] or not value['prompt'].strip():
                raise HTTPException(400, 'Укажите описание и время внутри сцены.')
            middle = scene.setdefault('middleKeys', [])
            frame = next((frame for frame in middle if abs(frame['at'] - value['at']) < 1 / 24), None)
            if frame is not None:
                raise HTTPException(409, 'На этой позиции уже есть опорный кадр.')
            if len(middle) >= 6:
                raise HTTPException(400, 'В сцене уже шесть промежуточных кадров.')
            frame = dict(id=uid(), at=value['at'], image='', sketch='', chosen=False, prompt=value['prompt'])
            middle.append(frame)
            middle.sort(key=lambda entry: entry['at'])
            scene['revision'] += 1
            return dict(projectId=project['id'], scenes=[scene_info(scene)], slot='middle:' + frame['id'])
        result = scene_edit_action(name, workspace, project, scene, value)
        if name == 'remove_scene':
            for job in workspace['jobs']:
                if (job['status'] in ('queued', 'running') and job['projectId'] == project['id'] and
                        (job.get('sceneId') == scene['id'] or job.get('lookTarget', {}).get('sceneId') == scene['id'])):
                    job.update(status='cancelled', error='Сцена удалена.')
                    db.execute('UPDATE jobs SET state=?,document=? WHERE id=?', ('cancelled', json.dumps(job, ensure_ascii=False), job['id']))
        return result
