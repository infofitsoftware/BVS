from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
import uuid
from pathlib import Path

import boto3
from dotenv import load_dotenv

MODULE_ROOT = Path(__file__).resolve().parent

POLL_INTERVAL_SECONDS = 15
MAX_POLL_SECONDS = 600  # 10 minutes


def load_env() -> None:
    """Load AWS credentials from audio_processor/.env."""
    load_dotenv(MODULE_ROOT / ".env")


def _get_clients() -> tuple:
    """Return configured S3 and Transcribe boto3 clients."""
    session = boto3.Session(
        aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
        aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
        region_name=os.getenv("AWS_REGION", "us-east-2"),
    )
    s3 = session.client("s3")
    transcribe = session.client("transcribe")
    return s3, transcribe


def upload_to_s3(file_path: str | Path) -> str:
    """Upload an MP3 file to S3 and return the s3:// URI."""
    file_path = Path(file_path)
    bucket = os.getenv("S3_BUCKET_NAME")
    if not bucket:
        raise RuntimeError("S3_BUCKET_NAME is not set in .env")

    s3_key = f"transcribe-input/{file_path.name}"
    s3, _ = _get_clients()
    s3.upload_file(str(file_path), bucket, s3_key)
    return f"s3://{bucket}/{s3_key}"


def start_transcription(job_name: str, s3_uri: str) -> str:
    """Start an Amazon Transcribe job and return the job name."""
    _, transcribe = _get_clients()
    bucket = os.getenv("S3_BUCKET_NAME")

    transcribe.start_transcription_job(
        TranscriptionJobName=job_name,
        Media={"MediaFileUri": s3_uri},
        MediaFormat="mp3",
        LanguageCode="en-US",
        OutputBucketName=bucket,
        OutputKey=f"transcribe-output/{job_name}.json",
    )
    return job_name


def poll_transcription(job_name: str) -> str:
    """Poll until the job completes and return the transcript file URI."""
    _, transcribe = _get_clients()
    elapsed = 0

    while elapsed < MAX_POLL_SECONDS:
        response = transcribe.get_transcription_job(
            TranscriptionJobName=job_name,
        )
        status = response["TranscriptionJob"]["TranscriptionJobStatus"]

        if status == "COMPLETED":
            return response["TranscriptionJob"]["Transcript"]["TranscriptFileUri"]

        if status == "FAILED":
            reason = response["TranscriptionJob"].get("FailureReason", "Unknown")
            raise RuntimeError(f"Transcription job failed: {reason}")

        time.sleep(POLL_INTERVAL_SECONDS)
        elapsed += POLL_INTERVAL_SECONDS

    raise TimeoutError(
        f"Transcription job did not complete within {MAX_POLL_SECONDS} seconds."
    )


def get_transcript_result(transcript_uri: str) -> dict:
    """Fetch the transcript JSON from the URI and return the full result."""
    with urllib.request.urlopen(transcript_uri) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_transcript_text(transcript_uri: str) -> str:
    """Fetch the transcript JSON from the URI and extract the plain text."""
    data = get_transcript_result(transcript_uri)
    transcripts = data.get("results", {}).get("transcripts", [])
    if not transcripts:
        return ""
    return transcripts[0].get("transcript", "")


def transcribe(file_path: str | Path) -> str:
    """Full pipeline: upload MP3 to S3, transcribe, and return text."""
    result = transcribe_full(file_path)
    return result["transcript"]


def transcribe_full(file_path: str | Path) -> dict:
    """
    Full pipeline: upload MP3 to S3, transcribe, and return the full Transcribe result.
    Returns a dict with:
      - transcript: plain text transcript (for backward compatibility)
      - jobName, accountId, status: job metadata
      - results: full AWS Transcribe results (transcripts, speaker_labels.segments, items)
    """
    load_env()

    file_path = Path(file_path)
    if not file_path.exists():
        raise FileNotFoundError(f"Audio file not found: {file_path}")

    job_name = f"transcribe-{uuid.uuid4().hex[:12]}"

    s3_uri = upload_to_s3(file_path)
    start_transcription(job_name, s3_uri)
    transcript_uri = poll_transcription(job_name)
    data = get_transcript_result(transcript_uri)

    results = data.get("results", {})
    transcripts = results.get("transcripts", [])
    transcript_text = transcripts[0].get("transcript", "") if transcripts else ""

    return {
        "transcript": transcript_text,
        "jobName": data.get("jobName", job_name),
        "accountId": data.get("accountId"),
        "status": data.get("status", "COMPLETED"),
        "results": results,
    }


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python transcribe_engine.py <path-to-mp3>")
        sys.exit(1)

    result = transcribe(sys.argv[1])
    print("--- Transcript ---")
    print(result)
