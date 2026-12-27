"""Pydantic request and response models for Proctor Assessment APIs."""

from __future__ import annotations

from pydantic import BaseModel, Field


class AttemptIn(BaseModel):
    candidateName: str = Field(min_length=1, max_length=80)
    profileId: str = "hiring"
    examTitle: str = Field(min_length=1, max_length=120)
    durationMs: int = Field(gt=0)
    inviteCode: str | None = None
    skill: str | None = None
    idCheckId: str | None = None
    roomSessionId: str | None = None
    onboardingToken: str | None = None


class OnboardingAttestIn(BaseModel):
    candidateName: str = Field(min_length=1, max_length=80)
    profileId: str = "hiring"
    inviteCode: str | None = None
    skill: str | None = None
    idCheckId: str | None = None
    checkToken: str | None = None
    roomSessionId: str | None = None
    roomToken: str | None = None
    faceMatched: bool = False


class AnswersIn(BaseModel):
    answers: dict[str, str]


class LiveIn(BaseModel):
    faceShot: str | None = None
    roomShot: str | None = None
    screenShot: str | None = None


class IdCheckIn(BaseModel):
    candidateName: str = Field(min_length=1, max_length=80)
    inviteCode: str | None = None
    idShot: str


class IdReviewIn(BaseModel):
    status: str


class RoomFrameIn(BaseModel):
    shot: str


class EventIn(BaseModel):
    id: str
    signal: str
    level: str
    message: str
    detail: str
    at: float
    wall: int
    shot: str | None = None


class ReviewIn(BaseModel):
    status: str


class LoginIn(BaseModel):
    password: str
    portal: str | None = None


class QuestionIn(BaseModel):
    id: str = Field(default="", max_length=60)
    kind: str
    skill: str = Field(default="General", max_length=60)
    prompt: str = Field(min_length=1, max_length=800)
    options: list[dict[str, str]] = Field(default_factory=list)
    answer: str | None = None
    position: int = 0


class BulkQuestionItem(BaseModel):
    id: str = ""
    kind: str = "choice"
    skill: str | None = None
    prompt: str = Field(min_length=1, max_length=800)
    options: list[dict[str, str]] = Field(default_factory=list)
    answer: str | None = None
    position: int | None = None


class BulkQuestionsIn(BaseModel):
    skill: str = Field(min_length=1, max_length=60)
    replaceSkill: bool = False
    items: list[BulkQuestionItem] = Field(min_length=1, max_length=500)


class InviteIn(BaseModel):
    candidateName: str | None = None
    candidateEmail: str | None = Field(default=None, max_length=160)
    profileId: str = "hiring"
    skill: str | None = None
    questionCount: int | None = Field(default=None, ge=1, le=200)
    passScorePercent: float | None = Field(default=None, ge=0, le=100)
    minTrustScore: int | None = Field(default=None, ge=0, le=100)
    startsAt: str | None = None
    refShot: str | None = None
    maxUses: int = Field(default=1, ge=1, le=100)
    expiresHours: int = Field(default=72, ge=1, le=720)


class BulkInviteItemIn(BaseModel):
    candidateName: str | None = None
    candidateEmail: str | None = Field(default=None, max_length=160)
    profileId: str | None = None
    skill: str | None = None
    questionCount: int | None = Field(default=None, ge=1, le=200)
    passScorePercent: float | None = Field(default=None, ge=0, le=100)
    minTrustScore: int | None = Field(default=None, ge=0, le=100)
    startsAt: str | None = None
    maxUses: int | None = Field(default=None, ge=1, le=100)
    expiresHours: int | None = Field(default=None, ge=1, le=720)


class BulkInvitesIn(BaseModel):
    count: int | None = Field(default=None, ge=1, le=500)
    prefix: str | None = Field(default=None, max_length=60)
    profileId: str = "hiring"
    skill: str | None = None
    questionCount: int | None = Field(default=None, ge=1, le=200)
    passScorePercent: float | None = Field(default=None, ge=0, le=100)
    minTrustScore: int | None = Field(default=None, ge=0, le=100)
    startsAt: str | None = None
    maxUses: int = Field(default=1, ge=1, le=100)
    expiresHours: int = Field(default=72, ge=1, le=720)
    items: list[BulkInviteItemIn] = Field(default_factory=list, max_length=500)


class SettingsIn(BaseModel):
    questionsPerSitting: int | None = Field(default=None, ge=0, le=200)
    passScorePercent: float | None = Field(default=None, ge=0, le=100)
    minTrustScore: int | None = Field(default=None, ge=0, le=100)


class EmailSettingsIn(BaseModel):
    smtpHost: str | None = None
    smtpPort: int = Field(default=587, ge=1, le=65535)
    smtpUser: str | None = None
    smtpPassword: str | None = None
    smtpFrom: str | None = None
    smtpUseTls: bool = True


class SendInviteEmailsIn(BaseModel):
    codes: list[str] = Field(min_length=1, max_length=500)
    recipients: dict[str, str] = Field(default_factory=dict)
    subject: str | None = Field(default=None, max_length=160)
    note: str | None = Field(default=None, max_length=800)


class ReleaseQuestionsIn(BaseModel):
    skill: str | None = None
    questionId: str | None = None


class SkillPrepareIn(BaseModel):
    skill: str = Field(min_length=1, max_length=60)
    needed: int = Field(default=1, ge=1, le=50)
    inviteCode: str | None = None


class AdminAiGenerateIn(BaseModel):
    skill: str = Field(min_length=1, max_length=60)
    count: int = Field(default=30, ge=1, le=50)
    provider: str | None = None


class AiSettingsIn(BaseModel):
    preferredProvider: str = "auto"
    defaultCount: int = Field(default=30, ge=1, le=50)
    antigravityApiKey: str | None = None
    antigravityBaseUrl: str | None = None
    antigravityModel: str | None = None
    groqApiKey: str | None = None
    groqModel: str | None = None
    openaiApiKey: str | None = None
    openaiBaseUrl: str | None = None
    openaiModel: str | None = None
    geminiApiKey: str | None = None
    geminiModel: str | None = None
    customApiKey: str | None = None
    customBaseUrl: str | None = None
    customModel: str | None = None


class InviteVerifyIn(BaseModel):
    code: str = Field(min_length=3, max_length=512)


class CommandIn(BaseModel):
    action: str
    message: str | None = None
    minutes: int = Field(default=5, ge=1, le=60)


class GradeIn(BaseModel):
    writtenScores: dict[str, float]


class AnswerSheetItem(BaseModel):
    number: int
    questionId: str
    skill: str = "General"
    kind: str
    prompt: str
    selectedId: str | None = None
    selectedText: str
    correctId: str | None = None
    correctText: str
    result: str
    writtenScore: float | None = None


class AttemptOut(BaseModel):
    id: str
    candidateName: str
    profileId: str
    skill: str | None = None
    idCheckId: str | None = None
    examTitle: str
    durationMs: int
    status: str
    startedAt: str
    submittedAt: str | None
    correct: int | None
    choiceCount: int | None
    writtenScore: float | None = None
    writtenScores: dict[str, float] = Field(default_factory=dict)
    answeredCount: int = 0
    wrongCount: int = 0
    writtenCount: int = 0
    overallPercent: float | None = None
    passScorePercent: float = 60.0
    minTrustScore: int = 70
    verdict: str = "in_progress"
    verdictLabel: str = "Live now"
    cohortPercentile: float | None = None
    flagCount: int
    openFlagCount: int
    leftCount: int
    eventCount: int
    trustScore: int
    riskLevel: str
    serverNow: str
    deadlineAt: str
    remainingMs: int
    pausedByProctor: bool = False
    pausedByHeartbeat: bool = False
    extraMs: int = 0
    liveFaceShot: str | None = None
    liveRoomShot: str | None = None
    liveScreenShot: str | None = None
    liveAt: str | None = None
    roomScanReady: bool = False
    screenChunkCount: int = 0
    encryptedShotsLocked: bool = False
    proctorMessage: str | None = None
    proctorMessageAt: str | None = None
    terminatedReason: str | None = None
    candidateToken: str | None = None
    latestShot: str | None = None
    answers: dict[str, str]
    answerSheet: list[AnswerSheetItem] = Field(default_factory=list)
    events: list[dict[str, object]]


class AdminCandidate(BaseModel):
    name: str
    sittings: int
    submitted: int
    inProgress: int
    lastAttemptId: str
    lastExam: str
    lastStatus: str
    lastResult: str | None
    lastStartedAt: str


class AdminSummary(BaseModel):
    users: int
    usersSubmitted: int
    sittings: int
    submittedSittings: int
    inProgressSittings: int
    candidates: list[AdminCandidate]


class QuestionOut(BaseModel):
    id: str
    kind: str
    skill: str = "General"
    prompt: str
    options: list[dict[str, str]]
    position: int
    answer: str | None = None
    assignedTo: str | None = None
    assignedAttemptId: str | None = None
    assignedAt: str | None = None
