import hashlib
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import errno

import httpx

from app.models.evidence import CreateEvidence, Evidence


# Internal MediaMTX playback API URL
MEDIAMTX_URL = os.environ["MEDIAMTX_PLAYBACK_URL"]

# Permanent evidence directory
EVIDENCE_DIR = Path(os.environ["EVIDENCE_DIR"])

# Keep partial downloads separate from completed evidence files
TEMP_DIR = EVIDENCE_DIR / ".tmp"

EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
TEMP_DIR.mkdir(parents=True, exist_ok=True)


class EvidenceUnavailableError(Exception):
    pass


def delete_local_evidence_files(evidence_id: str, relative_path: str) -> None:
    """Delete the video and metadata for one uploaded clip."""
    path = Path(relative_path)

    # Core stores clips as <date>/<evidence_id>/video.mp4.
    if len(path.parts) != 3 or path.parts[1:] != (evidence_id, "video.mp4"):
        raise ValueError(f"Unexpected evidence path: {relative_path}")

    root = EVIDENCE_DIR.resolve()
    clip_dir = root / path.parent
    if clip_dir.resolve() != clip_dir or not clip_dir.is_relative_to(root):
        raise ValueError(f"Invalid evidence directory: {clip_dir}")

    (clip_dir / "video.mp4").unlink(missing_ok=True)
    (clip_dir / "metadata.json").unlink(missing_ok=True)

    try:
        clip_dir.rmdir()
    except FileNotFoundError:
        pass  # A previous cleanup already removed it.

    # Remove the date folder only when its last clip is gone.
    try:
        clip_dir.parent.rmdir()
    except OSError as exc:
        if exc.errno not in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST):
            raise


async def available_window(request, detection_time):
    """Choose clip start and end times from the footage already recorded."""
    # Get the times of the recordings saved for this stream.
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.get(
            f"{MEDIAMTX_URL}/list",
            params={"path": request.stream_key},
        )
        response.raise_for_status()

    for span in response.json():
        # Read the recording's start time and calculate its end time.
        available_start = datetime.fromisoformat(
            span["start"].replace("Z", "+00:00")
        )
        available_end = available_start + timedelta(
            seconds=span["duration"]
        )

        # Find a recording that includes the detection.
        if available_start <= detection_time < available_end:
            # Start later if the requested earlier footage is missing.
            start = max(request.requested_start, available_start)
            # End earlier if saved footage ends before the requested end.
            end = min(request.requested_end, available_end)

            # Return the shorter clip times if they still include the detection.
            if start <= detection_time < end:
                return start, end

    # No usable footage was found for this detection.
    raise EvidenceUnavailableError(
        "No recorded footage covers the detection"
    )


async def create_evidence(
    request: CreateEvidence,
    detection_time: datetime,
) -> Evidence:
    """
    Retrieve a recorded interval from MediaMTX and store it
    as permanent evidence.

    Workflow:

        MediaMTX recording
              ↓
        temporary MP4
              ↓
        calculate SHA-256
              ↓
        move to final evidence directory
              ↓
        create metadata.json
    """

    # Store the requested interval in UTC; these are not measured video times
    start_utc = request.requested_start.astimezone(timezone.utc)
    end_utc = request.requested_end.astimezone(timezone.utc)

    # Keep the folder based on the original requested start date in UTC.
    # Retries can then find the clip even if its start time was shortened.
    event_date = start_utc.date().isoformat()

    # Example:
    #
    # 2026-10-30/
    # └── <evidence-id>/
    # Each evidence clip gets its own directory
    relative_directory = Path(event_date) / request.evidence_id
    evidence_directory = EVIDENCE_DIR / relative_directory

    # The evidence directory supplies the unique identity
    video_name = "video.mp4"

    video_path = evidence_directory / video_name
    metadata_path = evidence_directory / "metadata.json"

    # Reuse completed evidence on retries. This validates the metadata
    # structure but does not recheck the video's hash or prevent concurrent retries
    if video_path.exists() and metadata_path.exists():
        return Evidence.model_validate_json(metadata_path.read_text())

    # Shorten the requested clip to the footage available for this detection.
    start, end = await available_window(request, detection_time)
    start_utc = start.astimezone(timezone.utc)
    end_utc = end.astimezone(timezone.utc)
    duration = (end_utc - start_utc).total_seconds()

    # Download into .tmp first
    #
    # This prevents partially downloaded videos from appearing
    # inside the final evidence directory
    temp_path = TEMP_DIR / f"{request.evidence_id}.mp4"

    # Parameters expected by MediaMTX's playback API
    params = {
        "path": request.stream_key,
        "start": start_utc.isoformat(),
        "duration": duration,
        "format": "mp4",
    }

    # SHA-256 lets us later verify that the evidence file
    # has not changed or become corrupted
    hasher = hashlib.sha256()

    try:
        async with httpx.AsyncClient(timeout=10) as client:

            # Stream the response rather than loading the entire
            # evidence file into RAM
            async with client.stream(
                "GET",
                f"{MEDIAMTX_URL}/get",
                params=params,
            ) as response:

                # Raise an exception for HTTP errors
                response.raise_for_status()

                with temp_path.open("wb") as file:

                    async for chunk in response.aiter_bytes():

                        # Write each network chunk directly to disk
                        file.write(chunk)

                        # Calculate the integrity hash at the same time
                        hasher.update(chunk)

                    # Push Python's buffered data to the OS
                    file.flush()

                    # Ask the OS to flush the file to disk
                    os.fsync(file.fileno())

        # Only create the final directory after MediaMTX
        # successfully returned the complete video
        evidence_directory.mkdir(
            parents=True,
            exist_ok=True,
        )

        # Atomic rename from temporary file to final evidence file
        os.replace(
            temp_path,
            video_path,
        )

        # Metadata stored alongside the video
        evidence = Evidence(
            evidence_id=request.evidence_id,
            event_id=request.event_id,
            drone_id=request.drone_id,
            stream_key=request.stream_key,

            requested_start=start_utc,
            requested_end=end_utc,

            # Store a relative path instead of a container-specific
            # absolute path such as /data/evidence/...
            relative_path=str(relative_directory / video_name),

            size_bytes=video_path.stat().st_size,

            # Integrity fingerprint of the actual evidence bytes
            sha256=hasher.hexdigest(),
        )

        # Write metadata through a temporary file as well
        temp_metadata = evidence_directory / ".metadata.tmp"

        temp_metadata.write_text(
            evidence.model_dump_json(indent=2)
        )

        # Expose metadata.json only when completely written
        os.replace(
            temp_metadata,
            metadata_path,
        )

        return evidence

    except Exception:

        # Remove a partial download if anything failed
        if temp_path.exists():
            temp_path.unlink()

        # Let the API workflow update the evidence record and report the failure
        raise

