import { useMemo, useRef, useState } from "react";

// API types for evidence-linked summary
export type EvidenceSegment = {
  start_time: string;
  end_time: string;
  speaker_label: string;
};

export type EvidenceBullet = {
  text: string;
  evidence_segments: EvidenceSegment[];
};

// Backend summary response (supports both legacy string[] and evidence format)
export type SummaryResponse = {
  clinical_summary: string;
  patient_updates: string[] | EvidenceBullet[];
  care_plan: string[] | EvidenceBullet[];
};

// Full transcribe response from POST /transcribe
export type TranscribeItem = {
  start_time?: string;
  end_time?: string;
  content?: string;
  type?: string;
};

export type TranscribeResponse = {
  transcript: string;
  jobName?: string;
  accountId?: string;
  status?: string;
  results?: {
    transcripts?: Array<{ transcript?: string }>;
    speaker_labels?: {
      speakers?: number;
      segments?: Array<{
        start_time: string;
        end_time: string;
        speaker_label: string;
        items?: unknown[];
      }>;
    };
    items?: TranscribeItem[];
  };
};

// Frontend output state (passes through evidence schema unchanged)
type SummaryOutput = {
  clinicalSummary: string;
  patientUpdates: string[] | EvidenceBullet[];
  carePlan: string[] | EvidenceBullet[];
};

const API_BASE =
  import.meta.env.VITE_API_BASE_URL ?? "http://127.0.0.1:8003";
const PROMPT_PLAN = "plan";
const PROMPT_SUMMARY = "summary";
const PROMPT_SPEAKER = "speaker";
const PROMPT_SUMMARY_WITH_EVIDENCE = "summary_with_evidence";
const PROMPT_VERSION = "v1";

function isEvidenceBullet(item: string | EvidenceBullet): item is EvidenceBullet {
  return typeof item === "object" && item !== null && "text" in item;
}

/** True if [s1,e1] overlaps [s2,e2] (inclusive of boundaries). */
function timeRangesOverlap(
  s1: string,
  e1: string,
  s2: string,
  e2: string
): boolean {
  const a = parseFloat(s1);
  const b = parseFloat(e1);
  const c = parseFloat(s2);
  const d = parseFloat(e2);
  if (Number.isNaN(a) || Number.isNaN(b) || Number.isNaN(c) || Number.isNaN(d))
    return false;
  return a <= d && b >= c;
}

export default function App() {
  const [notes, setNotes] = useState("");
  const [mode, setMode] = useState<
    "plan" | "summary" | "speaker" | "summary_with_evidence"
  >("plan");
  const [output, setOutput] = useState<SummaryOutput | null>(null);
  const [status, setStatus] = useState("Ready to generate a summary.");
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [audioFile, setAudioFile] = useState<File | null>(null);
  const [transcript, setTranscript] = useState("");
  const [transcribeResult, setTranscribeResult] =
    useState<TranscribeResponse | null>(null);
  const [isTranscribing, setIsTranscribing] = useState(false);
  const [highlightedRange, setHighlightedRange] = useState<{
    start: string;
    end: string;
  } | null>(null);
  const transcriptContainerRef = useRef<HTMLDivElement | null>(null);

  const canGenerate = notes.trim().length > 0 || Boolean(selectedFile);

  const handleGenerate = async () => {
    if (!canGenerate) {
      setStatus("Add meeting notes or upload a transcript to continue.");
      return;
    }
    setIsLoading(true);
    setStatus("Sending notes to the live backend...");
    setOutput(null);
    try {
      const promptName =
        mode === "summary"
          ? PROMPT_SUMMARY
          : mode === "summary_with_evidence"
          ? PROMPT_SUMMARY_WITH_EVIDENCE
          : mode === "speaker"
          ? PROMPT_SPEAKER
          : PROMPT_PLAN;

      let response: Response;
      if (mode === "summary_with_evidence") {
        const segments =
          transcribeResult?.results?.speaker_labels?.segments ?? [];
        const formData = new FormData();
        formData.append("prompt_name", promptName);
        formData.append("version", PROMPT_VERSION);
        if (notes.trim()) {
          formData.append("text", notes.trim());
        }
        if (selectedFile) {
          formData.append("file", selectedFile);
        }
        formData.append("segments", JSON.stringify(segments));
        response = await fetch(`${API_BASE}/summarize`, {
          method: "POST",
          body: formData,
        });
      } else {
        const formData = new FormData();
        formData.append("prompt_name", promptName);
        formData.append("version", PROMPT_VERSION);
        if (notes.trim()) {
          formData.append("text", notes.trim());
        }
        if (selectedFile) {
          formData.append("file", selectedFile);
        }
        response = await fetch(`${API_BASE}/summarize`, {
          method: "POST",
          body: formData,
        });
      }

      if (!response.ok) {
        const detail = await response.text();
        throw new Error(detail || "Backend request failed.");
      }

      const payload = (await response.json()) as SummaryResponse;

      setOutput({
        clinicalSummary: payload.clinical_summary ?? "",
        patientUpdates: payload.patient_updates ?? [],
        carePlan: payload.care_plan ?? [],
      });
      setStatus("Live backend summary received.");
    } catch (error) {
      const message =
        error instanceof Error ? error.message : "Unknown error occurred.";
      setStatus(`Backend error: ${message}`);
    } finally {
      setIsLoading(false);
    }
  };

  const handleTranscribe = async () => {
    if (!audioFile) {
      setStatus("Select an MP3 file to transcribe.");
      return;
    }
    setIsTranscribing(true);
    setStatus("Uploading audio and starting transcription...");
    setTranscript("");
    setTranscribeResult(null);
    try {
      const formData = new FormData();
      formData.append("file", audioFile);

      const response = await fetch(`${API_BASE}/transcribe`, {
        method: "POST",
        body: formData,
      });

      if (!response.ok) {
        const detail = await response.text();
        throw new Error(detail || "Transcription request failed.");
      }

      const payload = (await response.json()) as TranscribeResponse;
      setTranscribeResult(payload);
      setTranscript(payload.transcript);
      setNotes(payload.transcript);
      setStatus("Transcription complete. Transcript copied to notes.");
    } catch (error) {
      const message =
        error instanceof Error ? error.message : "Unknown error occurred.";
      setStatus(`Transcription error: ${message}`);
    } finally {
      setIsTranscribing(false);
    }
  };

  const formattedToday = useMemo(() => {
    const now = new Date();
    return now.toLocaleDateString("en-US", {
      year: "numeric",
      month: "short",
      day: "numeric",
    });
  }, []);

  const handleEvidenceClick = (segment: EvidenceSegment) => {
    setHighlightedRange({ start: segment.start_time, end: segment.end_time });
    const container = transcriptContainerRef.current;
    if (!container) return;
    const start = parseFloat(segment.start_time);
    const end = parseFloat(segment.end_time);
    const spans = container.querySelectorAll<HTMLElement>(
      "span[data-start-time][data-end-time]"
    );
    let target: HTMLElement | null = null;
    for (let i = 0; i < spans.length; i++) {
      const el = spans[i];
      const s = parseFloat(el.dataset.startTime ?? "");
      const e = parseFloat(el.dataset.endTime ?? "");
      if (!Number.isNaN(s) && !Number.isNaN(e) && s <= end && e >= start) {
        target = el;
        break;
      }
    }
    if (target) {
      target.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } else {
      container.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
    window.setTimeout(() => setHighlightedRange(null), 3000);
  };

  return (
    <div className="page">
      <main className="panel">
        <header className="panel__header">
          <div>
            <p className="eyebrow">IDG Module</p>
            <h1>IDG / IDT Meeting Notes</h1>
          </div>
          <div className="date-pill">
            <span>Meeting Date</span>
            <strong>{formattedToday}</strong>
          </div>
        </header>

        <section className="panel__body">
          <div className="input-stack">
            <label htmlFor="transcript-upload">Upload Transcript</label>
            <div className="file-row">
              <input
                id="transcript-upload"
                type="file"
                accept=".txt,.json"
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  setSelectedFile(file ?? null);
                }}
              />
              <span className="file-name">
                {selectedFile ? selectedFile.name : "No file selected"}
              </span>
            </div>
          </div>

          <div className="input-stack">
            <label htmlFor="audio-upload">Upload Audio for Transcription</label>
            <div className="file-row">
              <input
                id="audio-upload"
                type="file"
                accept=".mp3"
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  setAudioFile(file ?? null);
                }}
                disabled={isTranscribing}
              />
              <span className="file-name">
                {audioFile ? audioFile.name : "No audio file selected"}
              </span>
            </div>
            <button
              type="button"
              className="transcribe-btn"
              onClick={handleTranscribe}
              disabled={!audioFile || isTranscribing || isLoading}
            >
              {isTranscribing ? "Transcribing..." : "Transcribe Audio"}
            </button>
          </div>

          <div className="input-stack">
            <label htmlFor="meeting-notes">IDG / IDT Meeting Notes</label>
            <textarea
              id="meeting-notes"
              placeholder="Paste transcript highlights or clinician notes..."
              value={notes}
              onChange={(event) => setNotes(event.target.value)}
              rows={6}
            />
          </div>

          <div className="actions">
            <div className="mode-toggle" role="group" aria-label="Summary mode">
              <button
                type="button"
                className={mode === "plan" ? "active" : undefined}
                onClick={() => setMode("plan")}
                disabled={isLoading}
              >
                Plan
              </button>
              <button
                type="button"
                className={mode === "summary" ? "active" : undefined}
                onClick={() => setMode("summary")}
                disabled={isLoading}
              >
                Summary Only
              </button>
              <button
                type="button"
                className={mode === "summary_with_evidence" ? "active" : undefined}
                onClick={() => setMode("summary_with_evidence")}
                disabled={isLoading}
              >
                Summary with evidence
              </button>
              <button
                type="button"
                className={mode === "speaker" ? "active" : undefined}
                onClick={() => setMode("speaker")}
                disabled={isLoading}
              >
                Speaker
              </button>
            </div>
            <button type="button" onClick={handleGenerate} disabled={isLoading}>
              {isLoading ? "Generating..." : "Generate Clinical Summary"}
            </button>
          </div>
        </section>

        <section className="output" aria-live="polite" role="status">
          <div className="output__header">
            <h2>Generated Output</h2>
            <span className="status">{status}</span>
          </div>

          <div className="output__grid">
            <article className="output__card">
              <h3>Clinical Summary</h3>
              <p>
                {output
                  ? output.clinicalSummary
                  : "Connect the backend to generate a live summary."}
              </p>
            </article>

            {transcript ? (
              <article className="output__card">
                <h3>Transcript</h3>
                <div
                  ref={transcriptContainerRef}
                  className="transcript-area transcript-area--coded"
                  role="textbox"
                  aria-readonly="true"
                  tabIndex={-1}
                >
                  {transcribeResult?.results?.items &&
                  transcribeResult.results.items.length > 0 ? (
                    <p className="transcript-line">
                      {transcribeResult.results.items.map((item, idx) => {
                        const start = item.start_time ?? "";
                        const end = item.end_time ?? "";
                        const hasTime =
                          start !== "" && end !== "";
                        const isHighlight =
                          hasTime &&
                          highlightedRange &&
                          timeRangesOverlap(
                            start,
                            end,
                            highlightedRange.start,
                            highlightedRange.end
                          );
                        return (
                          <span
                            key={idx}
                            data-start-time={hasTime ? start : undefined}
                            data-end-time={hasTime ? end : undefined}
                            className={isHighlight ? "evidence-highlight" : undefined}
                          >
                            {item.content ?? ""}
                          </span>
                        );
                      })}
                    </p>
                  ) : (
                    <textarea
                      className="transcript-area"
                      readOnly
                      value={transcript}
                      rows={8}
                      aria-label="Transcript"
                    />
                  )}
                </div>
              </article>
            ) : null}

            {mode !== "summary" ? (
              <>
                <article className="output__card">
                  <h3>Patient Updates</h3>
                  <ul>
                    {(output?.patientUpdates ?? [
                      "No updates available yet.",
                    ]).map((item, idx) => {
                      if (isEvidenceBullet(item as string | EvidenceBullet)) {
                        const bullet = item as EvidenceBullet;
                        return (
                          <li key={`pu-${idx}-${bullet.text.slice(0, 30)}`}>
                            {bullet.evidence_segments.length > 0 ? (
                              <button
                                type="button"
                                className="evidence-bullet"
                                onClick={() =>
                                  handleEvidenceClick(bullet.evidence_segments[0])
                                }
                                title={`Evidence: ${bullet.evidence_segments[0].speaker_label} ${bullet.evidence_segments[0].start_time}s–${bullet.evidence_segments[0].end_time}s`}
                              >
                                {bullet.text}
                              </button>
                            ) : (
                              bullet.text
                            )}
                          </li>
                        );
                      }
                      return (
                        <li key={`pu-${idx}-${String(item).slice(0, 30)}`}>
                          {String(item)}
                        </li>
                      );
                    })}
                  </ul>
                </article>

                <article className="output__card">
                  <h3>Care Plan / Actions</h3>
                  <ul>
                    {(
                      output?.carePlan ?? ["No care plan items available yet."]
                    ).map((item, idx) => {
                      if (isEvidenceBullet(item as string | EvidenceBullet)) {
                        const bullet = item as EvidenceBullet;
                        return (
                          <li key={`cp-${idx}-${bullet.text.slice(0, 30)}`}>
                            {bullet.evidence_segments.length > 0 ? (
                              <button
                                type="button"
                                className="evidence-bullet"
                                onClick={() =>
                                  handleEvidenceClick(bullet.evidence_segments[0])
                                }
                                title={`Evidence: ${bullet.evidence_segments[0].speaker_label} ${bullet.evidence_segments[0].start_time}s–${bullet.evidence_segments[0].end_time}s`}
                              >
                                {bullet.text}
                              </button>
                            ) : (
                              bullet.text
                            )}
                          </li>
                        );
                      }
                      return (
                        <li key={`cp-${idx}-${String(item).slice(0, 30)}`}>
                          {String(item)}
                        </li>
                      );
                    })}
                  </ul>
                </article>
              </>
            ) : null}
          </div>
        </section>
      </main>
    </div>
  );
}
