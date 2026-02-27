from __future__ import annotations
import json
import logging
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any
import boto3
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

# Allow importing audio_processor from the project root
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from audio_processor.transcribe_engine import transcribe_full

APP_ROOT = Path(__file__).resolve().parent
PROMPT_DIR = APP_ROOT / "prompts"
MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024
MAX_AUDIO_SIZE_BYTES = 50 * 1024 * 1024
ALLOWED_EXTENSIONS = {".txt", ".json"}

load_dotenv(APP_ROOT / ".env")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "level": record.levelname,
            "message": record.getMessage(),
            "logger": record.name,
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload)


logger = logging.getLogger("backend")
logger.setLevel(logging.INFO)
handler = logging.StreamHandler()
handler.setFormatter(JsonFormatter())
logger.addHandler(handler)

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def log_event(message: str, **fields: Any) -> None:
    payload = {"message": message, **fields}
    logger.info(json.dumps(payload))


CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def strip_code_fences(text: str) -> str:
    match = CODE_FENCE_RE.search(text)
    if match:
        return match.group(1).strip()
    return text.strip()


def try_parse_json(text: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    if isinstance(parsed, dict):
        return parsed
    return None


def unescape_json_fragment(raw: str) -> str:
    if not raw:
        return ""
    try:
        return json.loads(f"\"{raw}\"")
    except json.JSONDecodeError:
        normalized = raw.replace("\r", "").replace("\n", "\\n")
        try:
            return json.loads(f"\"{normalized}\"")
        except json.JSONDecodeError:
            return raw


def extract_loose_string(text: str, start_idx: int) -> tuple[str, int]:
    i = start_idx
    while i < len(text) and text[i].isspace():
        i += 1
    if i >= len(text):
        return "", i
    if text[i] != "\"":
        start = i
        while i < len(text) and text[i] not in ",]}\n\r":
            i += 1
        return text[start:i].strip(), i

    i += 1
    chars: list[str] = []
    escaped = False
    while i < len(text):
        char = text[i]
        if escaped:
            chars.append(char)
            escaped = False
        elif char == "\\":
            chars.append(char)
            escaped = True
        elif char == "\"":
            i += 1
            break
        else:
            chars.append(char)
        i += 1
    return unescape_json_fragment("".join(chars)), i


def extract_loose_array(text: str, start_idx: int) -> list[str]:
    i = start_idx
    while i < len(text) and text[i].isspace():
        i += 1
    if i >= len(text) or text[i] != "[":
        return []

    i += 1
    items: list[str] = []
    while i < len(text):
        while i < len(text) and text[i] in " \t\r\n,":
            i += 1
        if i >= len(text):
            break
        if text[i] == "]":
            i += 1
            break
        if text[i] == "\"":
            value, i = extract_loose_string(text, i)
            if value:
                items.append(value)
            continue

        start = i
        while i < len(text) and text[i] not in ",]":
            i += 1
        raw = text[start:i].strip()
        if raw:
            items.append(raw)
        if i < len(text) and text[i] == "]":
            i += 1
            break
    return items


def find_key_match(text: str, key: str) -> re.Match[str] | None:
    pattern = re.compile(rf"(?i)\"?{re.escape(key)}\"?\s*:\s*")
    return pattern.search(text)


def extract_loose_fields(text: str) -> dict[str, Any]:
    summary = ""
    for key in ("clinical_summary", "summary"):
        match = find_key_match(text, key)
        if match:
            summary, _ = extract_loose_string(text, match.end())
            summary = summary.strip()
            break

    patient_updates: list[str] = []
    for key in ("patient_updates", "patient updates"):
        match = find_key_match(text, key)
        if match:
            patient_updates = extract_loose_array(text, match.end())
            break

    care_plan: list[str] = []
    for key in ("care_plan", "care plan", "plan"):
        match = find_key_match(text, key)
        if match:
            care_plan = extract_loose_array(text, match.end())
            break

    if summary or patient_updates or care_plan:
        return {
            "clinical_summary": summary,
            "patient_updates": patient_updates,
            "care_plan": care_plan,
        }

    return {"clinical_summary": text.strip(), "patient_updates": [], "care_plan": []}


def load_prompt_config(prompt_name: str, version: str | None) -> dict[str, Any]:
    prompt_path = PROMPT_DIR / f"{prompt_name}.json"
    if not prompt_path.exists():
        raise HTTPException(status_code=404, detail="Prompt not found.")

    try:
        data = json.loads(prompt_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=500, detail="Prompt registry is invalid.") from exc

    if "versions" in data:
        versions = data["versions"]
        if not isinstance(versions, dict) or not versions:
            raise HTTPException(status_code=500, detail="Prompt versions are invalid.")
        selected_version = version or data.get("default_version") or next(iter(versions))
        if selected_version not in versions:
            raise HTTPException(status_code=404, detail="Prompt version not found.")
        config = {"version": selected_version, **versions[selected_version]}
    else:
        if version and version != data.get("version"):
            raise HTTPException(status_code=404, detail="Prompt version not found.")
        config = data

    if "system_prompt_file" in config:
        prompt_path = Path(config["system_prompt_file"])
        if not prompt_path.is_absolute():
            prompt_path = APP_ROOT / prompt_path
        if not prompt_path.exists():
            raise HTTPException(status_code=500, detail="System prompt file missing.")
        config["system_prompt"] = prompt_path.read_text(
            encoding="utf-8", errors="replace"
        )

    if "system_prompt" not in config:
        raise HTTPException(status_code=500, detail="System prompt missing.")
    return config


async def read_upload(upload) -> str:
    filename = upload.filename or ""
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Unsupported file type.")

    data = await upload.read()
    if len(data) > MAX_FILE_SIZE_BYTES:
        raise HTTPException(status_code=400, detail="File exceeds 10 MB limit.")

    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="File must be UTF-8 text.")


def extract_structured_output(text: str) -> dict[str, Any]:
    """
    Parse LLM output into a structured dict. Supports:
    - Valid JSON (including patient_updates/plan as arrays of {text, evidence_segments}).
    - Fallback: loose extraction of summary and string arrays when JSON is malformed.
    """
    cleaned = strip_code_fences(text)
    parsed = try_parse_json(cleaned)
    if parsed is not None:
        return parsed

    json_start = cleaned.find("{")
    json_end = cleaned.rfind("}")
    if json_start != -1 and json_end != -1 and json_end > json_start:
        fragment = cleaned[json_start : json_end + 1]
        parsed = try_parse_json(fragment)
        if parsed is not None:
            return parsed

    return extract_loose_fields(cleaned)


def _normalize_evidence_segment(s: Any) -> dict[str, str] | None:
    """Validate and normalize a single evidence segment. Returns None if invalid."""
    if not isinstance(s, dict):
        return None
    start = s.get("start_time")
    end = s.get("end_time")
    label = s.get("speaker_label")
    if start is None and end is None and label is None:
        return None
    return {
        "start_time": str(start) if start is not None else "",
        "end_time": str(end) if end is not None else "",
        "speaker_label": str(label) if label is not None else "",
    }


def normalize_output(payload: dict[str, Any], prompt_name: str | None = None) -> dict[str, Any]:
    """
    Normalize parsed LLM output to a consistent API shape.
    - For prompt_name == "summary_with_evidence": patient_updates and care_plan are arrays of
      { "text": str, "evidence_segments": [{ "start_time", "end_time", "speaker_label" }] }.
    - For other prompts: patient_updates and care_plan are arrays of strings (legacy).
    - If the payload has dict items (e.g. {text, evidence_segments}) but prompt is not
      summary_with_evidence, only the "text" field is returned (string list).
    """
    clinical_summary = str(
        payload.get("clinical_summary", payload.get("summary", ""))
    ).strip()
    patient_updates = payload.get("patient_updates", payload.get("patient updates", []))
    care_plan = payload.get("care_plan", payload.get("plan", []))

    if not isinstance(patient_updates, list):
        patient_updates = [str(patient_updates)]
    if not isinstance(care_plan, list):
        care_plan = [str(care_plan)]

    use_evidence_format = prompt_name == "summary_with_evidence"

    def normalize_item(item: Any) -> Any:
        if isinstance(item, dict) and "text" in item:
            if use_evidence_format:
                segs = item.get("evidence_segments", [])
                if not isinstance(segs, list):
                    segs = []
                normalized_segs = []
                for s in segs:
                    seg = _normalize_evidence_segment(s)
                    if seg is not None:
                        normalized_segs.append(seg)
                return {"text": str(item.get("text", "")), "evidence_segments": normalized_segs}
            return str(item.get("text", ""))
        return str(item) if not isinstance(item, str) else item

    return {
        "clinical_summary": clinical_summary,
        "patient_updates": [normalize_item(item) for item in patient_updates],
        "care_plan": [normalize_item(item) for item in care_plan],
    }


def build_bedrock_request(
    provider: str, model_id: str, system_prompt: str, user_prompt: str, config: dict[str, Any]
) -> tuple[str, str]:
    if provider == "anthropic":
        body = {
            "anthropic_version": "bedrock-2023-05-31",
            "max_tokens": config.get("max_tokens", 900),
            "temperature": config.get("temperature", 0.2),
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        return model_id, json.dumps(body)

    if provider == "amazon-titan":
        body = {
            "inputText": f"{system_prompt}\n\n{user_prompt}",
            "textGenerationConfig": {
                "maxTokenCount": config.get("max_tokens", 900),
                "temperature": config.get("temperature", 0.2),
                "topP": config.get("top_p", 0.9),
            },
        }
        return model_id, json.dumps(body)

    if provider == "meta":
        body = {
            "prompt": f"{system_prompt}\n\n{user_prompt}",
            "max_gen_len": config.get("max_tokens", 900),
            "temperature": config.get("temperature", 0.2),
            "top_p": config.get("top_p", 0.9),
        }
        return model_id, json.dumps(body)

    if provider == "qwen":
        body = {
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "max_tokens": config.get("max_tokens", 900),
            "temperature": config.get("temperature", 0.2),
            "top_p": config.get("top_p", 0.9),
        }
        return model_id, json.dumps(body)

    raise HTTPException(status_code=400, detail="Unsupported Bedrock provider.")


def parse_bedrock_response(provider: str, body: str) -> str:
    response = json.loads(body)
    if provider == "anthropic":
        content = response.get("content", [])
        if content and isinstance(content, list):
            return "".join(part.get("text", "") for part in content)
    if provider == "amazon-titan":
        results = response.get("results", [])
        if results:
            return results[0].get("outputText", "")
    if provider == "meta":
        return response.get("generation", "")
    if provider == "qwen":
        choices = response.get("choices", [])
        if choices:
            message = choices[0].get("message", {})
            return message.get("content", "")
    return ""


def invoke_bedrock(system_prompt: str, user_prompt: str, config: dict[str, Any]) -> str:
    if os.getenv("MOCK_BEDROCK", "false").lower() == "true":
        return json.dumps(
            {
                "clinical_summary": "MOCK: Stable condition, no acute concerns noted.",
                "patient_updates": [
                    "MOCK: Appetite consistent.",
                    "MOCK: Mobility unchanged.",
                ],
                "care_plan": [
                    "MOCK: Continue current interventions.",
                    "MOCK: Reassess in 30 days.",
                ],
            }
        )

    model_id = config.get("model_id")
    provider = config.get("provider", "anthropic")
    if not model_id:
        raise HTTPException(status_code=500, detail="Model ID missing in prompt config.")

    profile = os.getenv("AWS_PROFILE")
    region = os.getenv("AWS_REGION")
    session = boto3.Session(profile_name=profile, region_name=region)
    client = session.client("bedrock-runtime")
    model_id, body = build_bedrock_request(provider, model_id, system_prompt, user_prompt, config)
    response = client.invoke_model(modelId=model_id, body=body)
    response_body = response["body"].read().decode("utf-8")
    return parse_bedrock_response(provider, response_body)


@app.post("/summarize")
async def summarize(request: Request) -> JSONResponse:
    content_type = request.headers.get("content-type", "")
    prompt_name = None
    version = None
    text = None
    upload = None
    segments = None

    if content_type.startswith("application/json"):
        payload = await request.json()
        prompt_name = payload.get("prompt_name")
        version = payload.get("version")
        text = payload.get("text")
        segments = payload.get("segments")
    else:
        form = await request.form()
        prompt_name = form.get("prompt_name")
        version = form.get("version")
        text = form.get("text")
        upload = form.get("file")
        segs_raw = form.get("segments")
        if segs_raw is not None:
            if isinstance(segs_raw, str):
                try:
                    segments = json.loads(segs_raw)
                except json.JSONDecodeError:
                    raise HTTPException(status_code=400, detail="segments must be valid JSON.")
            else:
                segments = segs_raw

    if not prompt_name:
        raise HTTPException(status_code=400, detail="prompt_name is required.")

    file_text = ""
    if upload is not None:
        file_text = await read_upload(upload)

    combined_text = "\n\n".join(part for part in [text, file_text] if part)
    if not combined_text.strip():
        raise HTTPException(status_code=400, detail="Provide text or a file upload.")

    if prompt_name == "summary_with_evidence":
        if segments is None:
            segments = []
        if not isinstance(segments, list):
            raise HTTPException(status_code=400, detail="segments must be a list for summary_with_evidence.")
        # Normalize to {start_time, end_time, speaker_label} only
        segments = [
            {
                "start_time": str(s.get("start_time", "")),
                "end_time": str(s.get("end_time", "")),
                "speaker_label": str(s.get("speaker_label", "")),
            }
            for s in segments
            if isinstance(s, dict)
        ]

    config = load_prompt_config(prompt_name, version)
    system_prompt = config["system_prompt"]

    if prompt_name == "summary_with_evidence":
        system_prompt = system_prompt.replace("{{TRANSCRIPT_TEXT}}", combined_text)
        system_prompt = system_prompt.replace("{{SEGMENTS}}", json.dumps(segments, indent=2))
        user_prompt = "Generate the narrative summary, patient updates, and plan with evidence segments."
    else:
        user_prompt = combined_text

    model_output = invoke_bedrock(system_prompt, user_prompt, config)
    structured = extract_structured_output(model_output)
    response_payload = normalize_output(structured, prompt_name=prompt_name)

    if prompt_name == "summary":
        response_payload = {"clinical_summary": response_payload["clinical_summary"]}

    log_event(
        "summary_generated",
        prompt_name=prompt_name,
        version=config.get("version", version),
        provider=config.get("provider", "anthropic"),
        mock=os.getenv("MOCK_BEDROCK", "false").lower() == "true",
    )

    return JSONResponse(content=response_payload)


@app.post("/transcribe")
async def transcribe_audio(file: UploadFile = File(...)) -> JSONResponse:
    filename = file.filename or ""
    if not filename.lower().endswith(".mp3"):
        raise HTTPException(status_code=400, detail="Only .mp3 files are supported.")

    data = await file.read()
    if len(data) > MAX_AUDIO_SIZE_BYTES:
        raise HTTPException(status_code=400, detail="Audio file exceeds 50 MB limit.")

    tmp_dir = tempfile.mkdtemp()
    tmp_path = Path(tmp_dir) / filename
    try:
        tmp_path.write_bytes(data)
        result = transcribe_full(str(tmp_path))
        log_event("transcription_completed", filename=filename)
        return JSONResponse(content=result)
    except Exception as exc:
        log_event("transcription_failed", filename=filename, error=str(exc))
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    finally:
        if tmp_path.exists():
            tmp_path.unlink()
        Path(tmp_dir).rmdir()


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host="127.0.0.1",
        port=8003,
        reload=True,
    )
