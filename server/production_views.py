"""Response contracts shared by Production v1 and the studio's file and timeline routes."""
from pydantic import BaseModel, ConfigDict, Field


def file_responses(*types):
    return {200: {'content': {mime: {'schema': {'type': 'string', 'format': 'binary'}} for mime in types}}}


class WorkspaceView(BaseModel):
    revision: int
    workspace: dict = Field(description='Full owner workspace, with projects, preferences, job history and shared assets.')
    deletedProjectIds: list[str]
    stamp: str | None = Field(None, description='Opaque change marker returned by GET. Send it as since to poll.')


class UnchangedWorkspace(BaseModel):
    model_config = ConfigDict(extra='forbid')
    stamp: str


class DeletionPreview(BaseModel):
    name: str
    files: int
    bytes: int
    shared: int
    jobs: int
    running: int
    token: str = Field(description='Snapshot token for this project deletion only. Re-read the preview after any changes.')


class DeletionReceipt(BaseModel):
    pendingFiles: int


class AssetReference(BaseModel):
    reference: str = Field(description='Use the srv:<assetId> reference in project actions.')
    downloadPath: str


class UploadedAsset(AssetReference):
    model_config = ConfigDict(extra='allow')
    media: dict[str, str]
    width: int | None = None
    height: int | None = None
    characters: int | None = None
    durationMs: int | None = None
    hasVideo: bool | None = None
    hasAudio: bool | None = None


class MediaItem(AssetReference):
    assetId: str
    name: str
    mime: str
    size: int
    metadata: dict


class MediaPage(BaseModel):
    media: list[MediaItem]


class FrameIndex(BaseModel):
    count: int
    step: float | None = Field(None, description='Frame interval in seconds for a uniform timeline.')
    times: list[float] | None = Field(None, description='Individual frame times in seconds for a variable timeline.')


class Waveform(BaseModel):
    values: list[float]
    peak: float
    seconds: float


class MotionStatus(BaseModel):
    scenes: dict[str, bool] = Field(description='Scene ID to current status. Only scenes with a saved motion guide are listed.')


class ContinuityView(BaseModel):
    model_config = ConfigDict(extra='allow')
    current: bool = Field(description='Whether this plan still matches the project sources for apply_continuity.')
    sourceKey: str
    scenes: list[dict]
    returns: list[dict] | None = None
    sampleCount: int | None = None
