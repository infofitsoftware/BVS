## Evidence‑Linked Summary (`summary_with_evidence`)

### 1. Business Goal

**Goal**: For each bullet in **Patient Updates** and **Care Plan / Actions**, show clickable evidence that links back to specific transcript segments (speaker labels) that support that bullet.

- **Today**:
  - MP3 → Amazon Transcribe → JSON with:
    - `results.transcripts[0].transcript` (full text).
    - `results.speaker_labels.segments` (array of segments with `start_time`, `end_time`, `speaker_label`, `items`).
  - LLM gets only plain `transcript_text` plus system prompt (`Summary_Patient_Plan.txt`).
  - LLM output is simplified/normalized into:
    - Clinical Summary (text).
    - Patient Updates (array of strings).
    - Care Plan / Actions (array of strings).
- **Desired**:
  - Each **Patient Update** and **Care Plan** bullet:
    - is **clickable** in the UI, and
    - has attached **evidence segments** (start/end time, speaker label) from Transcribe, so the UI can jump to / highlight the relevant transcript portions.

We will implement this as a **new prompt/version** (e.g. `summary_with_evidence`) so existing behavior remains unchanged.

---

### 2. Data Model Changes

#### 2.1 LLM Input Shape

**Current (conceptual):**

```json
"llm_input": "<full transcript text>"
```

**New (for `summary_with_evidence`):**

```json
{
  "transcript_text": "<full transcript text>",
  "segments": [
    {
      "start_time": "0.0",
      "end_time": "5.619",
      "speaker_label": "spk_0"
    },
    {
      "start_time": "6.71",
      "end_time": "10.699",
      "speaker_label": "spk_1"
    }
  ]
}
```

Where `segments` comes from `results.speaker_labels.segments` in the Transcribe JSON (possibly pre‑processed if needed).

#### 2.2 LLM Output Shape

**Current (conceptual target schema):**

```json
{
  "summary": "One paragraph …",
  "patient updates": [
    "Bullet text 1",
    "Bullet text 2"
  ],
  "plan": [
    "Plan bullet 1",
    "Plan bullet 2"
  ]
}
```

**New schema (for `summary_with_evidence`):**

```json
{
  "summary": "One paragraph (~120–200 words)…",
  "patient updates": [
    {
      "text": "Bullet text 1",
      "evidence_segments": [
        {
          "start_time": "0.0",
          "end_time": "5.619",
          "speaker_label": "spk_0"
        }
      ]
    }
  ],
  "plan": [
    {
      "text": "Plan bullet 1",
      "evidence_segments": [
        {
          "start_time": "120.0",
          "end_time": "135.0",
          "speaker_label": "spk_2"
        }
      ]
    }
  ]
}
```

- `patient updates` and `plan` are **arrays of objects** with:
  - `text`: the bullet text.
  - `evidence_segments`: array of minimal segment refs.
- `summary` remains a plain string.

Backend normalization logic will support both the old schema and this new one (depending on prompt name/version).

---

### 3. Prompt Design Changes

We will **create a new system prompt** derived from `Summary_Patient_Plan.txt`, adapted to request evidence segments.

#### 3.1 New System Prompt Files

- New system prompt in `prompt_registry`, e.g.:
  - `Summary_Patient_Plan_With_Evidence.txt`.
- New prompt config JSON in `backend/prompts`, e.g.:
  - `summary_with_evidence.json`.

#### 3.2 System Prompt Requirements

The new system prompt (for `summary_with_evidence`) will:

- Reuse **SYSTEM / TASK / RULES / SECTION RULES** from `Summary_Patient_Plan.txt`.
- Modify **OUTPUT FORMAT** to:
  - Require `patient updates` and `plan` arrays of objects with `text` and `evidence_segments`.
  - Require `evidence_segments` entries that reference segment metadata (`start_time`, `end_time`, `speaker_label`) from the `segments` array in the input.
- Enforce:
  - Return **only valid JSON**.
  - `evidence_segments` should reference the **smallest set of segments that clearly support the bullet**.
  - If no evidence exists, `evidence_segments` can be an empty array.

---

### 4. Backend Changes

#### 4.1 New Prompt Config

Add `backend/prompts/summary_with_evidence.json`, for example:

```json
{
  "provider": "anthropic",
  "model_id": "us.anthropic.claude-haiku-4-5-20251001-v1:0",
  "max_tokens": 2048,
  "system_prompt_file": "<path-to-Summary_Patient_Plan_With_Evidence.txt>",
  "version": "1"
}
```

#### 4.2 Summarize Endpoint: Selecting This Prompt

- Allow `/summarize` to be called with `prompt_name = "summary_with_evidence"` (and optional `version`).
- Keep existing prompts unchanged.

#### 4.3 Building LLM Input

- For legacy prompts (e.g. `summary`): keep `llm_input = transcript_text`.
- For `summary_with_evidence`:

```python
llm_input = {
    "transcript_text": transcript_text,
    "segments": speaker_labels["segments"]
}
```

Serialize as JSON or as required by the Bedrock wrapper.

#### 4.4 Response Parsing and Normalization

- Extend normalization to:
  - Support `patient updates` and `plan` as arrays of `{ "text": string, "evidence_segments": EvidenceSegment[] }`.
  - Validate each `EvidenceSegment` has `start_time`, `end_time`, `speaker_label`.
- Preserve old behavior for existing prompts (arrays of strings).

#### 4.5 Transcribe Endpoint: Full Result

- Extend `POST /transcribe` to return the **full** AWS Transcribe result (not only plain text).
- Response must include:
  - `transcript`: plain text (backward compatible).
  - `jobName`, `accountId`, `status`: job metadata.
  - `results`: full `results` object from Transcribe, including `results.speaker_labels.segments`.
- Frontend (or any client) can then pass `response.results.speaker_labels.segments` (or a normalized list) as `segments` when calling `/summarize` with `prompt_name = "summary_with_evidence"`.

---

### 5. Frontend Changes

#### 5.1 API Contract

TypeScript types:

```ts
type EvidenceSegment = {
  start_time: string;
  end_time: string;
  speaker_label: string;
};

type EvidenceBullet = {
  text: string;
  evidence_segments: EvidenceSegment[];
};

type SummaryResponse = {
  summary: string;
  patient_updates: EvidenceBullet[] | string[];
  plan: EvidenceBullet[] | string[];
};
```

When using `summary_with_evidence`, the frontend expects the new structure.

#### 5.2 UI Behavior

- **Patient Updates** and **Care Plan / Actions**:
  - Render each bullet as a clickable link or button.
  - On click:
    - Use the first (or all) `evidence_segments` to scroll/seek to the corresponding transcript region and/or highlight it.
  - If `evidence_segments` is empty, either disable the link or show a tooltip like “No evidence segments provided”.

#### 5.3 Transcript Rendering / Seeking

- Map `start_time` / `end_time` to:
  - **Audio seek** (set the player current time).
  - **Text highlight** in a transcript component aligned with those segments.

---

### 6. Testing Plan

#### 6.1 Backend

- Unit tests:
  - Given mocked Transcribe JSON (with segments) and the `summary_with_evidence` prompt, verify `llm_input` includes both `transcript_text` and `segments`.
  - Given mocked LLM output in the new format, verify normalization returns the expected `summary`, `patient_updates` (with evidence), and `plan` (with evidence).
- Integration tests:
  - With `MOCK_BEDROCK=true`, simulate a static response including `evidence_segments` and verify API schema.

#### 6.2 Frontend

- Mock API response with `evidence_segments`:
  - Confirm bullets render correctly and clicking them triggers seek/highlight behavior.

---

### 7. Step‑by‑Step Implementation Plan

1. **Create new prompt assets**
   - Add `Summary_Patient_Plan_With_Evidence.txt` under `prompt_registry`.
   - Add `summary_with_evidence.json` under `backend/prompts`, pointing to that system prompt and model.
2. **Wire backend to the new prompt**
   - Update `/summarize` to accept `prompt_name = "summary_with_evidence"`.
   - For this prompt, build `llm_input` as `{ transcript_text, segments }`.
3. **Extend `/transcribe` to return the full Transcribe result**
   - Change the transcription pipeline to return the full AWS Transcribe JSON (not only plain text).
   - Response must include `results.speaker_labels.segments` so the frontend can pass segments to `/summarize` for `summary_with_evidence`.
   - Keep a top-level `transcript` field for backward compatibility (clients that only need text can still use it).
   - Example response shape: `{ "transcript": "...", "jobName": "...", "accountId": "...", "status": "COMPLETED", "results": { "transcripts": [...], "speaker_labels": { "speakers", "segments": [...] }, "items": [...] } }`.
4. **Update backend parsing**
   - Extend response parsing to handle `patient updates` and `plan` as arrays of `{ text, evidence_segments[] }`.
   - Preserve old behavior for existing prompts.
5. **Expose new behavior to frontend**
   - Update API types and summary‑fetching code to use `summary_with_evidence`.
   - Ensure the new schema is passed through unchanged.
6. **Implement frontend evidence UI**
   - Render bullets as links/buttons.
   - Implement click behavior to seek/highlight transcript based on `evidence_segments`.
7. **End‑to‑end testing**
   - Use a sample Transcribe JSON and audio.
   - Verify that clicking a bullet jumps to the correct transcript/audio region.

