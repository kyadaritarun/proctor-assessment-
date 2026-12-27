# Proctor Assessment — End-to-End Project Flowchart

Complete system flow from Admin setup through Candidate verification, Exam delivery, Live Proctoring, and Proctor-only grading.

---

## 1. Master End-to-End Flow

```mermaid
flowchart TD
    Start(["Assessment Lifecycle"]) --> AdminLogin["Admin Console: Staff Sign-In"]

    subgraph AdminSetup ["1. Admin Preparation (#/admin)"]
        AdminLogin --> SkillBank{"Question Bank Ready?"}
        SkillBank -- "Manual / CSV" --> BulkUpload["Add or Bulk Upload CSV/JSON Q&As"]
        SkillBank -- "AI Agent" --> AiGen["Generate Q&As via Ollama / Gemini / Groq / OpenAI / Antigravity"]
        BulkUpload --> PostgresBank[("PostgreSQL: assessment schema")]
        AiGen --> PostgresBank
        PostgresBank --> InviteGen["Generate Single Invite or 1-500 Bulk Signed Links + CSV"]
    end

    InviteGen --> CandidateEntry

    subgraph CandidateJourney ["2. Candidate Flow (Website or Windows .exe)"]
        CandidateEntry["Open https://assessment.adthentic.ai or Proctor Assessment.exe"] --> Step1["Step 1: Check-In + Invite Verify + Skill Check"]
        Step1 --> MissingSkill{"Skill Questions Available?"}
        MissingSkill -- "No (Auto-Replenish/Missing)" --> BackendAI["Backend AI Job + Live SSE Progress -> Save to DB"]
        BackendAI --> Step1ID
        MissingSkill -- "Yes" --> Step1ID{"ID Check Required?"}
        Step1ID -- "Real Sitting" --> IdScan["Centre ID Check: Upload PAN or Aadhaar (Headless RapidOCR)"]
        IdScan --> Step2
        Step1ID -- "Practice / Disabled" --> Step2["Step 2: Camera, Mic, Lighting & Virtual Cam Check (+ Desktop Scan in .exe)"]
        Step2 --> Step3["Step 3: Accept Exam Rules & Consent"]
        Step3 --> Step4["Step 4: Live Face Match + Eye Blink Check -> Attestation Token"]
        Step4 --> RoomNeeded{"Real Sitting?"}
        RoomNeeded -- "Yes" --> Step5["Step 5: 10s 360-Deg Room Scan + Phone QR / USB Second Camera"]
        RoomNeeded -- "No (Practice)" --> Step6
        Step5 --> Step6["Step 6: Claim 30 Unique Questions + Server Timer + Lock Mode"]
    end

    subgraph ExamMonitoring ["3. Live Exam & Backend Recording"]
        Step6 --> Periodic["Continuous Streams: Heartbeat + Answers + WebM Screen Chunks + Live Face/Room"]
        Periodic --> Watchers["AI Monitors: Gaze, Missing Face, 2nd Face, Objects, Speech, Tab/Fullscreen"]
        Watchers -- "Flag Raised" --> EncSnap["Encrypt Snapshot (Fernet/MultiFernet) & Log Event"]
        Periodic --> SubmitExam["Submit Exam or Server Clock Expiry -> Auto-Grade MCQs"]
    end

    subgraph ProctorReview ["4. Proctor Console (#/proctor — Exclusive Results)"]
        SubmitExam --> CandidateReceipt["Candidate View: Event Receipt Only (Scores & Keys Hidden)"]
        SubmitExam --> ProctorPortal["Proctor Console: Trust Score, Live Cams, Room Scan & Screen Clips"]
        EncSnap --> ProctorPortal
        ProctorPortal --> ReviewFlags["Review / Dismiss Flags or Send Warn / Pause / Extend / Terminate"]
        ProctorPortal --> Grading["Checked Answer Sheet + Manual Written Grading + Export CSV"]
    end
```

---

## 2. Deployment & Request Routing (Website + Desktop `.exe` + VPS)

```mermaid
flowchart LR
    WebUser["Candidate / Staff Browser (Chrome / Edge)"] -- "HTTPS Direct (VITE_API_BASE)" --> BackendAPI
    ExeUser["Proctor Assessment.exe (Electron Kiosk + App Guard)"] -- "HTTP /api/* Local Loopback Proxy" --> MainCjs["electron/main.cjs (+ HMAC X-Proctor-Client-Sig)"]
    MainCjs -- "HTTPS Signed Requests" --> BackendAPI
    PhoneUser["Phone Browser (Step 5 QR Scan)"] -- "HTTPS /#/room?session=...&token=..." --> WebApp["assessment.adthentic.ai"]
    WebApp -- "POST /api/room-sessions/{id}/frame" --> BackendAPI

    subgraph VPS ["VPS (187.77.188.152) — assessmentbackend.adthentic.ai"]
        BackendAPI["FastAPI + Uvicorn Workers"] --> PgPool[("ThreadedConnectionPool -> PostgreSQL")]
        BackendAPI --> DiskStore[("Local Storage: Encrypted Snapshots + Room Scan & Screen WebM")]
        BackendAPI --> LLM["AI Agent: Local Ollama / Gemini / Groq / OpenAI / Antigravity"]
        BackendAPI --> RapidOCR["Headless RapidOCR (PAN / Aadhaar Verification)"]
    end
```

---

## 3. Question Assignment & Auto-Checking Data Flow

```mermaid
sequenceDiagram
    participant C as Candidate UI
    participant B as FastAPI Backend
    participant DB as PostgreSQL (assessment)
    participant P as Proctor Console

    C->>B: POST /api/attempts (with onboardingToken + inviteToken)
    B->>DB: SELECT ... FOR UPDATE SKIP LOCKED (30 unused questions for skill)
    DB-->>B: Assign unique questions (assigned_attempt_id locked to student)
    B-->>C: Attempt details + candidateToken + questions (WITHOUT correct answers)

    loop Every Question / Interval
        C->>B: PUT /api/attempts/{id}/answers
        C->>B: POST /api/attempts/{id}/heartbeat (server clock check)
        C->>B: POST /api/attempts/{id}/live & /screen & /events
    end

    C->>B: POST /api/attempts/{id}/submit
    B->>B: Grade MCQs on server against answer keys
    B->>DB: Save score, Checked Answer Sheet & submission timestamp
    B-->>C: Submission receipt only (scores & answerSheet stripped)

    P->>B: GET /api/attempts/{id} (Proctor token)
    B-->>P: Full Checked Answer Sheet + trust score + snapshots + screen/room video
    P->>B: POST /api/attempts/{id}/grade (Written scores)
    B->>DB: Persist final written + MCQ grades
```

---

## Key Code Entry Points
- **Frontend Onboarding & Exam Orchestration**: [App.tsx](file:///c:/Users/prana/OneDrive/Desktop/Proctor%20Assessment/frontend/src/App.tsx)
- **Step 1 PAN/Aadhaar Check**: [IdCheckStep.tsx](file:///c:/Users/prana/OneDrive/Desktop/Proctor%20Assessment/frontend/src/IdCheckStep.tsx) & [id_proof.py](file:///c:/Users/prana/OneDrive/Desktop/Proctor%20Assessment/backend/id_proof.py)
- **Step 4 Face Verification**: [VerifyStep.tsx](file:///c:/Users/prana/OneDrive/Desktop/Proctor%20Assessment/frontend/src/VerifyStep.tsx)
- **Step 5 Room Scan & Phone QR**: [RoomStep.tsx](file:///c:/Users/prana/OneDrive/Desktop/Proctor%20Assessment/frontend/src/RoomStep.tsx) & [qr.ts](file:///c:/Users/prana/OneDrive/Desktop/Proctor%20Assessment/frontend/src/qr.ts)
- **Desktop Kiosk & Proxy**: [main.cjs](file:///c:/Users/prana/OneDrive/Desktop/Proctor%20Assessment/frontend/electron/main.cjs) & [api.ts](file:///c:/Users/prana/OneDrive/Desktop/Proctor%20Assessment/frontend/src/api.ts)
- **Admin & Proctor Dashboards**: [AdminPanel.tsx](file:///c:/Users/prana/OneDrive/Desktop/Proctor%20Assessment/frontend/src/AdminPanel.tsx) & [ProctorConsole.tsx](file:///c:/Users/prana/OneDrive/Desktop/Proctor%20Assessment/frontend/src/ProctorConsole.tsx)
- **Backend API & DB**: [app.py](file:///c:/Users/prana/OneDrive/Desktop/Proctor%20Assessment/backend/app.py) & [ai_agent.py](file:///c:/Users/prana/OneDrive/Desktop/Proctor%20Assessment/backend/ai_agent.py)
