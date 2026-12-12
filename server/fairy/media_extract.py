"""Local, bounded extraction from an owner-selected media file, never a remote URL."""

import base64
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from fastapi import HTTPException

from .document_extract import extract_image, join_segments
from .voice import MAX_AUDIO_SECONDS, VoiceService

AUDIO_SUFFIXES = {".m4a", ".mp3", ".wav", ".aac", ".caf", ".aif", ".aiff", ".flac", ".ogg"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
MEDIA_SUFFIXES = AUDIO_SUFFIXES | VIDEO_SUFFIXES
MAX_MEDIA_BYTES = 64 * 1024 * 1024
SIZE_LIMIT = "音视频超过 64 MiB，请压缩或分段上传"
TIME_LIMIT = "音视频超过 5 分钟，请剪辑或分段上传"
_MEDIA_SLOT = threading.BoundedSemaphore(1)


def _listen(path):
    try:
        return VoiceService().transcribe_file(path), ""
    except HTTPException as error:
        return "", {
            "local_asr_not_configured": "未配置本地语音识别，未转写音轨",
            "local_asr_no_speech": "未识别到清晰语音",
            "local_audio_decode_failed": "本机无法解码此音频，请尝试 WAV 或 M4A",
            "audio_too_long": TIME_LIMIT,
        }.get(error.detail, "本地语音转写失败")


def _focus_time(question):
    clock = re.search(r"(?<![\d:])(\d{1,2})[:：]([0-5]\d)(?!\d)", question)
    if clock:
        return int(clock[1]) * 60 + int(clock[2])
    point = re.search(r"(?:(\d{1,2})\s*分\s*)?(\d{1,4})\s*秒", question)
    if point:
        return int(point[1] or 0) * 60 + int(point[2])
    return None


def _stamp(seconds):
    tenths = round(seconds * 10)
    return f"{tenths // 600:02}:{tenths % 600 / 10:04.1f}"


def _ffmpeg():
    return next(
        (
            path
            for path in (
                os.getenv("FAIRY_FFMPEG"),
                shutil.which("ffmpeg"),
                "/opt/homebrew/bin/ffmpeg",
                "/usr/local/bin/ffmpeg",
            )
            if path and os.path.isfile(path) and os.access(path, os.X_OK)
        ),
        None,
    )


def _run_ffmpeg(exe, args, timeout=10):
    return subprocess.run(
        [exe, "-nostdin", "-v", "error", "-max_alloc", "67108864", "-filter_threads", "2", *args],
        env={"PATH": os.defpath},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=timeout,
    ).stdout


_TIMES = re.compile(
    r"^\[(\d\d:[0-5]\d:[0-5]\d[.,]\d{3})\s*-->\s*(\d\d:[0-5]\d:[0-5]\d[.,]\d{3})\]\s*(.*)$"
)
_SILENCE = re.compile(
    r"\s*[\[（(【]\s*(?:blank[_ ]audio|music|silence|applause|inaudible|no speech|noise|"
    r"音乐|音樂|背景音乐|静音|掌声|无声|听不清)\s*[\]）)】]\s*",
    re.IGNORECASE,
)


def _speech_segments(transcript):
    for line in transcript.splitlines():
        label = "语音转写（无时间码）"
        match = _TIMES.fullmatch(line.strip())
        if match:
            start, end, line = match.groups()
            start, end = start.replace(",", "."), end.replace(",", ".")
            if end <= start:
                continue
            label = f"语音 {start}–{end}"
        line = _SILENCE.sub(" ", line).strip()
        if any(char.isalnum() for char in line):
            yield label, line


def _media_text(frames, transcript, warnings):
    # Index only source words. Duration, decoder errors and system messages stay outside the text.
    parts = [*frames, *_speech_segments(transcript)]
    if not parts:
        return {
            "status": "；".join(warnings) or "未识别到可收录的语音或画面文字",
            "code": "no_media_evidence",
        }
    result = join_segments(parts)
    result.update(method="local_media", partial=bool(warnings) or len(transcript) >= 16000)
    return result


def _frame_time(log, point):
    # FFmpeg may seek to the first frame AFTER a requested offset. Read the actual PTS.
    match = re.search(rb"^frame:0\s+pts:\d+\s+pts_time:([0-9.]+)", log, re.MULTILINE)
    if not match:
        return "约 " + _stamp(point)
    milliseconds = round(float(match[1]) * 1000)
    minutes, ms = divmod(milliseconds, 60000)
    return f"00:{minutes:02}:{ms // 1000:02}.{ms % 1000:03}"


def _decode_video(source, question, include_image, for_library):
    exe = _ffmpeg()
    if not exe:
        return {"status": "本机未安装 FFmpeg，无法解码视频", "code": "ffmpeg_unavailable"}
    root = source.parent
    deadline = time.monotonic() + 40

    def run(args):
        return _run_ffmpeg(exe, args, min(10, max(0.1, deadline - time.monotonic())))

    # Force the container, disallow external track references and never follow playlists.
    def movie(at=0):
        container = (
            ["-f", "matroska"]
            if source.suffix in (".mkv", ".webm")
            else ["-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0"]
        )
        return [
            "-protocol_whitelist",
            "file",
            *container,
            "-max_streams",
            "16",
            "-threads",
            "2",
            "-max_pixels",
            "16777216",
            "-ss",
            str(at),
            "-i",
            str(source),
        ]

    # Inspect the selected packet timelines without decoding the entire video or
    # parsing user-supplied container tags. Stop one second past the duration cap.
    progress = run(
        [
            *movie(),
            "-map",
            "0:V:0",
            "-map",
            "0:a:0?",
            "-c",
            "copy",
            "-t",
            str(MAX_AUDIO_SECONDS + 1),
            "-progress",
            "pipe:1",
            "-f",
            "null",
            "-",
        ]
    )
    times = re.findall(rb"^out_time_us=(\d+)$", progress, re.MULTILINE)
    if not times or int(times[-1]) <= 0:
        return {"status": "无法读取视频时长，请尝试重新导出 MP4 或 MOV"}
    duration = int(times[-1]) / 1_000_000
    if duration > MAX_AUDIO_SECONDS:
        return {"status": TIME_LIMIT, "code": "home_source_too_large"}

    warnings = []
    focus = _focus_time(question)
    points = [duration * (i + 0.5) / 4 for i in range(4)]
    if focus is not None:
        if focus < duration:
            nearest = min(range(4), key=lambda i: abs(points[i] - focus))
            points[nearest] = focus
        else:
            warnings.append("所问时间超出视频时长")

    frames = []
    notes = []
    image = None
    ocr_failed = False
    for point in points:
        if time.monotonic() >= deadline:
            break
        frame = root / f"frame-{len(frames)}.jpg"
        try:
            frame_log = run(
                [
                    "-copyts",
                    "-start_at_zero",
                    *movie(point),
                    "-map",
                    "0:V:0",
                    "-frames:v",
                    "1",
                    "-vf",
                    (
                        "metadata=mode=add:key=fairy_marker:value=1,"
                        "metadata=mode=print:key=fairy_marker:file=-,"
                        "scale=960:960:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1"
                    ),
                    "-q:v",
                    "3",
                    "-f",
                    "image2",
                    str(frame),
                ]
            )
            if not frame.is_file() or not 0 < frame.stat().st_size <= 2_000_000:
                continue
        except subprocess.SubprocessError:
            continue
        frames.append(_frame_time(frame_log, point))
        if not ocr_failed:
            try:
                # A cold Vision model can take longer than the usual single-image request.
                timeout = min(32 if len(frames) == 1 else 8, max(0.1, deadline - time.monotonic()))
                text = extract_image(frame.read_bytes(), ".jpg", timeout=timeout)["text"]
                text = " ".join(text.split())[:400]
                if any(char.isalnum() for char in text):
                    notes.append((f"画面文字 {frames[-1]}", text))
            except ValueError as error:
                if str(error) != "no_extractable_text_ocr_not_available":
                    ocr_failed = True
    if len(frames) < len(points):
        warnings.append(f"仅成功抽帧 {len(frames)}/{len(points)} 张")
    if ocr_failed:
        warnings.append("本机画面文字识别不可用或失败")
    elif not notes:
        warnings.append("抽帧未读到清晰文字")
    if include_image and frames:
        grid = root / "grid.jpg"
        try:
            run(
                [
                    "-protocol_whitelist",
                    "file",
                    "-f",
                    "image2",
                    "-i",
                    str(root / "frame-%d.jpg"),
                    "-vf",
                    (
                        "scale=640:480:force_original_aspect_ratio=decrease,"
                        "pad=640:480:(ow-iw)/2:(oh-ih)/2,setsar=1,tile=2x2"
                    ),
                    "-frames:v",
                    "1",
                    "-q:v",
                    "3",
                    "-f",
                    "image2",
                    str(grid),
                ]
            )
            if 0 < grid.stat().st_size < 3_000_000:
                image = base64.b64encode(grid.read_bytes()).decode("ascii")
        except (OSError, subprocess.SubprocessError):
            warnings.append("未生成抽帧预览图")

    audio = root / "track.wav"
    transcript = ""
    try:
        run(
            [
                *movie(),
                "-map",
                "0:a:0",
                "-t",
                str(MAX_AUDIO_SECONDS + 1),
                "-af",
                "aresample=16000:async=1:first_pts=0",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                str(audio),
            ]
        )
        transcript, error = _listen(audio)
        if error:
            warnings.append(error)
    except subprocess.SubprocessError:
        warnings.append("无可用音轨或音轨解码失败")
    if for_library:
        return _media_text(notes, transcript, warnings)
    if not (notes or transcript or image):
        return {"status": "；".join(warnings)}
    header = f"视频约 {_stamp(duration)}，仅抽帧取样，可能遗漏前后变化。"
    if frames:
        header += (
            ("拼图从左到右、从上到下" if image else "取样时间") + "约为 " + "、".join(frames) + "。"
        )
    evidence = [f"〔{label}〕{text}" for label, text in notes]
    result = _evidence("video", header, evidence, transcript, warnings, focus)
    if image:
        result["image"] = image
    return result


def _evidence(kind, header, notes, transcript, warnings, focus):
    if transcript:
        if len(transcript) > 9000:
            warnings.append("转写过长，仅展示部分内容")
        if focus is not None:
            times = re.finditer(r"\[(\d\d):(\d\d):(\d\d)\.", transcript)
            starts = [(int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]), m.start()) for m in times]
            nearby = [offset for second, offset in starts if second <= focus]
            if nearby:
                start = nearby[-1]
                transcript = transcript[start : start + 4500]
                warnings.append(f"仅列出约 {_stamp(focus)} 所在片段起的转写")
        notes.append("语音转写（可能有误）\n" + transcript[:9000])
    if warnings:
        header += "仅有部分内容可用。" + "；".join(warnings) + "。"
    value = "\n".join([header, *notes])
    return {"format": kind, "excerpt": value, "overview": value}


def extract_media(
    data: bytes, suffix: str, question: str = "", *, include_image=False, for_library=False
):
    """Return text evidence, plus a chat-only contact sheet when requested, or a visible status."""
    suffix = suffix.lower()
    if suffix not in MEDIA_SUFFIXES:
        return {"status": "暂不支持该音视频格式，请尝试 WAV、M4A、MP3、MP4 或 MOV"}
    if len(data) > MAX_MEDIA_BYTES:
        return {"status": SIZE_LIMIT}
    if not data:
        return {"status": "音视频为空，无法读取"}
    if not _MEDIA_SLOT.acquire(timeout=2):
        return {"status": "本地音视频分析正忙，请稍后重试"}
    try:
        with tempfile.TemporaryDirectory(prefix="fairy-media-") as directory:
            source = Path(directory) / ("input" + suffix)
            source.write_bytes(data)
            if suffix in VIDEO_SUFFIXES:
                return _decode_video(source, question, include_image and not for_library, for_library)
            if suffix == ".ogg":
                exe = _ffmpeg()
                if not exe:
                    return {
                        "status": "本机未安装 FFmpeg，无法解码 Ogg 音频",
                        "code": "ffmpeg_unavailable",
                    }
                output = Path(directory) / "track.wav"
                _run_ffmpeg(
                    exe,
                    [
                        "-protocol_whitelist",
                        "file",
                        "-f",
                        "ogg",
                        "-max_streams",
                        "16",
                        "-i",
                        str(source),
                        "-map",
                        "0:a:0",
                        "-t",
                        str(MAX_AUDIO_SECONDS + 1),
                        "-ac",
                        "1",
                        "-ar",
                        "16000",
                        "-c:a",
                        "pcm_s16le",
                        str(output),
                    ],
                )
                source = output
            transcript, error = _listen(source)
            if error:
                code = "media_extract_failed"
                if "未配置" in error:
                    code = "local_asr_not_configured"
                elif error == TIME_LIMIT:
                    code = "home_source_too_large"
                return {"status": error, "code": code}
            if for_library:
                return _media_text([], transcript, [])
            return _evidence("audio", "音频来自本地转写。", [], transcript, [], _focus_time(question))
    except (OSError, subprocess.SubprocessError, ValueError):
        return {"status": "本机无法读取该音视频，可能已损坏、受保护或格式不支持"}
    finally:
        _MEDIA_SLOT.release()
