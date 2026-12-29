"""Local, bounded media extraction. Originals live only in a private temporary directory."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from veritasgraph import pii
from veritasgraph.extensions import registry

LIMIT = 24 * 1024 * 1024
VIDEO = {".mp4", ".webm", ".mov"}
AUDIO = {".wav", ".mp3", ".m4a", ".flac", ".ogg"}


def run(args, env=None, timeout=90):
    result = subprocess.run(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=timeout,
        check=True,
        env=env,
    )
    return result.stdout.decode("utf8")


def ocr(path):
    root = Path(sys.prefix) / "vg-ocr/usr"
    env = os.environ.copy()
    binary = shutil.which("tesseract")
    if not binary:
        binary = root / "bin/tesseract"
        env.update(
            LD_LIBRARY_PATH=str(root / "lib/x86_64-linux-gnu"),
            TESSDATA_PREFIX=str(root / "share/tesseract-ocr/5/tessdata"),
        )
    return run([binary, path, "stdout", "--psm", "6"], env)


def load(name, raw, check=lambda: None):
    suffix = Path(name).suffix.lower()
    if not 0 < len(raw) <= LIMIT:
        raise ValueError("Expected a nonempty file up to 24 MiB")
    if ("loader", suffix) in registry().entries:
        yield from registry().get("loader", suffix)(raw)
        return
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        path = root / "input"
        path.write_bytes(raw)
        if suffix in {".jpg", ".jpeg", ".png"}:
            from PIL import Image

            with Image.open(path, formats=["PNG", "JPEG"]) as img:
                if img.width * img.height > 16000000:
                    raise ValueError("Image too large")
                img.verify()
            yield ocr(path), {"method": "ocr", "page": 1}
        elif suffix == ".pdf":
            info = run(["pdfinfo", path], dict(os.environ, LC_ALL="C"))
            pages = int(
                next(
                    line.split(":")[1]
                    for line in info.splitlines()
                    if line.startswith("Pages:")
                )
            )
            if pages > 40:
                raise ValueError("PDF exceeds 40 pages")
            for page in range(1, pages + 1):
                check()
                run(
                    [
                        "pdftoppm",
                        "-scale-to",
                        "2000",
                        "-f",
                        str(page),
                        "-l",
                        str(page),
                        "-singlefile",
                        "-png",
                        path,
                        root / "scan",
                    ]
                )
                yield ocr(root / "scan.png"), {"method": "ocr", "page": page}
        elif suffix in AUDIO | VIDEO:
            options = [
                "-protocol_whitelist",
                "file",
                "-format_whitelist",
                "wav,mp3,mov,matroska,webm,flac,ogg",
            ]
            # Restrict demuxers to media containers, excluding playlists and concat scripts.
            info = json.loads(
                run(
                    [
                        "ffprobe",
                        "-v",
                        "error",
                        *options,
                        "-show_entries",
                        "format=duration:stream=codec_type,width,height",
                        "-of",
                        "json",
                        path,
                    ]
                )
            )
            duration = float(info["format"].get("duration", 0))
            if not 0 < duration <= 600:
                raise ValueError("Media must be at most 10 minutes")
            streams = info["streams"]
            if any(s.get("width", 0) * s.get("height", 0) > 16000000 for s in streams):
                raise ValueError("Video too large")
            ff = [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                *options,
                "-i",
                path,
                "-t",
                "600",
            ]
            if any(s["codec_type"] == "audio" for s in streams):
                check()
                wav = root / "audio.wav"
                run(ff + ["-vn", "-ar", "16000", "-ac", "1", wav])
                base = Path.home() / ".cache/hyperframes/whisper"
                binary = (
                    os.getenv("VG_WHISPER_CLI")
                    or shutil.which("whisper-cli")
                    or base / "whisper.cpp/build/bin/whisper-cli"
                )
                model = (
                    os.getenv("VG_WHISPER_MODEL") or base / "models/ggml-small.en.bin"
                )
                run(
                    [binary, "-m", model, "-f", wav, "-oj", "-of", root / "speech"],
                    timeout=300,
                )
                for item in json.loads((root / "speech.json").read_text())[
                    "transcription"
                ]:
                    offsets = item["offsets"]
                    yield (
                        item["text"],
                        {
                            "method": "speech",
                            "start": offsets["from"] / 1000,
                            "end": offsets["to"] / 1000,
                        },
                    )
            if suffix in VIDEO and any(s["codec_type"] == "video" for s in streams):
                run(
                    ff
                    + [
                        "-an",
                        "-vf",
                        "fps=1/15:start_time=0:round=up,scale=1280:720:force_original_aspect_ratio=decrease",
                        "-vsync",
                        "vfr",
                        "-frames:v",
                        "40",
                        root / "frame%03d.png",
                    ]
                )
                for i, frame in enumerate(sorted(root.glob("frame*.png"))):
                    check()
                    yield ocr(frame), {"method": "frame_ocr", "start": i * 15}
        else:
            raise ValueError("Unsupported file format")


def ingest(
    engine, name, raw, model, actor, progress=lambda *args: None, cancel=lambda: False
):
    from studio_api.graphrag_engine import _chunk_text

    sha = hashlib.sha256(raw).hexdigest()
    doc = "doc_" + sha
    deadline = time.monotonic() + 600

    def check():
        if cancel():
            raise InterruptedError()
        if time.monotonic() > deadline:
            raise TimeoutError()

    chunks = []
    for text, locator in load(name, raw, check):
        check()
        for chunk in _chunk_text(text):
            if len(chunks) >= 100:
                raise ValueError("Media exceeds 100 chunks")
            chunks.append((*pii.prepare_chunk(chunk), locator))
        progress("extracting", len(chunks))
    if not chunks:
        raise ValueError("No readable content")
    parsed = []
    vocab = engine._vocabulary()
    for i, (text, flags, loc) in enumerate(chunks):
        check()
        with engine._read():
            if doc + "#0" in engine.sources:
                return {"doc_id": doc, "duplicate": True}
        parsed.append(engine.extract_chunk(text, model, vocab=vocab))
        progress("indexing", i + 1)
    with engine._write():
        check()
        if doc + "#0" in engine.sources:
            return {"doc_id": doc, "duplicate": True}
        for i, (text, flags, loc) in enumerate(chunks):
            sid = f"{doc}#{i}"
            engine.merge_chunk(
                sid, doc, name, text, parsed[i], pii_flags=flags, vocab=vocab
            )
            engine.sources[sid].update(digest=sha, locator=loc)
        check()
        engine._audit(actor, "media.ingest", doc, {"chunks": len(chunks)})
    return {"doc_id": doc, "chunks": len(chunks)}
