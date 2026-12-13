"""Потоковое чтение и запись кадров через ffmpeg (rawvideo RGBA по пайпам).

Главное отличие от первой версии: stderr ffmpeg **постоянно вычитывается в фоновом потоке**.
Если этого не делать, ffmpeg при большом количестве предупреждений блокируется на записи в stderr,
а Python — на записи/чтении пайпа, и обработка зависает навсегда.
"""

from __future__ import annotations

import subprocess
import threading
from collections import deque
from pathlib import Path
from typing import Iterator

import numpy as np

from jclarity.tools_locator import SUBPROCESS_FLAGS, find_ffmpeg


class FfmpegError(RuntimeError):
    """Ошибка ffmpeg (в сообщении — хвост его stderr)."""


class _StderrTail(threading.Thread):
    def __init__(self, stream, maxlines: int = 60) -> None:
        super().__init__(daemon=True)
        self._stream = stream
        self.lines: deque[str] = deque(maxlen=maxlines)
        self.start()

    def run(self) -> None:
        try:
            for raw in iter(self._stream.readline, b""):
                self.lines.append(raw.decode("utf-8", errors="replace").rstrip())
        except Exception:
            pass

    def tail(self, n: int = 12) -> str:
        return "\n".join(list(self.lines)[-n:])


def _need_ffmpeg(path: str | None = None) -> str:
    ffmpeg = path or find_ffmpeg()
    if not ffmpeg:
        raise FfmpegError(
            "FFmpeg не найден. Установите его (install_windows.bat / winget install Gyan.FFmpeg) "
            "или укажите путь в jclarity.toml → [export] ffmpeg_path."
        )
    return ffmpeg


def _matrix_for(color_space: str, height: int) -> str:
    """Матрица YUV→RGB: по тегу потока, а для неразмеченных HD-видео — BT.709 (как у плееров)."""
    cs = (color_space or "").lower()
    if cs in ("bt2020nc", "bt2020c", "bt2020"):
        return "bt2020"
    if cs in ("bt709",):
        return "bt709"
    if cs in ("smpte170m", "bt470bg", "bt470m"):
        return "bt601"
    return "bt709" if height >= 720 else "bt601"


class VideoReader:
    """Итератор кадров видео как массивов ``(H, W, 4) uint8`` (RGBA, строки сверху вниз)."""

    def __init__(
        self,
        path: str | Path,
        width: int,
        height: int,
        *,
        start_sec: float = 0.0,
        duration_sec: float | None = None,
        fps: float | None = None,
        color_space: str = "",
        src_height: int | None = None,
        ffmpeg: str | None = None,
        fit: str = "stretch",
    ) -> None:
        """``fit``: ``stretch`` — растянуть кадр до width×height; ``contain`` — вписать с сохранением пропорций,
        свободное место заливается непрозрачным чёрным (так клипы разного размера склеиваются в один файл)."""
        self.width, self.height = int(width), int(height)
        self.frame_bytes = self.width * self.height * 4
        self._ffmpeg = _need_ffmpeg(ffmpeg)
        matrix = _matrix_for(color_space, src_height or height)
        if fit == "contain":
            vf = (
                f"scale={self.width}:{self.height}:force_original_aspect_ratio=decrease:flags=bicubic:in_color_matrix={matrix},"
                f"format=rgba,pad={self.width}:{self.height}:(ow-iw)/2:(oh-ih)/2:color=black"
            )
        else:
            vf = f"scale={self.width}:{self.height}:flags=bicubic:in_color_matrix={matrix}"
        if fps:
            vf += f",fps={fps:g}"
        cmd = [self._ffmpeg, "-v", "error", "-nostdin"]
        if start_sec and start_sec > 0:
            cmd += ["-ss", f"{start_sec:.6f}"]
        cmd += ["-i", str(path)]
        if duration_sec is not None and duration_sec > 0:
            cmd += ["-t", f"{duration_sec:.6f}"]
        cmd += ["-an", "-sn", "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgba", "-"]
        self.command = cmd
        self._proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, creationflags=SUBPROCESS_FLAGS
        )
        self._err = _StderrTail(self._proc.stderr)
        self.frames_read = 0

    def __enter__(self) -> "VideoReader":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __iter__(self) -> Iterator[np.ndarray]:
        stdout = self._proc.stdout
        assert stdout is not None
        while True:
            buf = stdout.read(self.frame_bytes)
            if not buf or len(buf) < self.frame_bytes:
                break
            self.frames_read += 1
            yield np.frombuffer(buf, dtype=np.uint8).reshape(self.height, self.width, 4)
        # Конец потока: проверяем, что ffmpeg завершился без ошибок.
        rc = self._proc.wait()
        self._err.join(timeout=2)
        if rc != 0 and self.frames_read == 0:
            raise FfmpegError(f"Не удалось декодировать видео (код {rc}):\n{self._err.tail()}")

    def close(self) -> None:
        proc = self._proc
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover
            pass
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass


class FfmpegWriter:
    """Запись кадров RGBA в ffmpeg по stdin. Команду строит ``exporter.build_ffmpeg_command``."""

    def __init__(self, command: list[str], output_path: Path) -> None:
        self.command = command
        self.output_path = output_path
        self._proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=SUBPROCESS_FLAGS
        )
        self._err = _StderrTail(self._proc.stderr)
        self.frames_written = 0
        self._closed = False

    def write(self, frame: np.ndarray) -> None:
        stdin = self._proc.stdin
        assert stdin is not None
        try:
            stdin.write(np.ascontiguousarray(frame).data)
        except (BrokenPipeError, OSError) as exc:
            self._proc.wait(timeout=10)
            self._err.join(timeout=2)
            raise FfmpegError(f"FFmpeg завершился во время записи кадра {self.frames_written + 1}:\n{self._err.tail()}") from exc
        self.frames_written += 1

    def close(self) -> None:
        """Завершает запись; бросает FfmpegError, если ffmpeg вернул ошибку."""
        if self._closed:
            return
        self._closed = True
        try:
            if self._proc.stdin:
                self._proc.stdin.close()
        except OSError:
            pass
        rc = self._proc.wait()
        self._err.join(timeout=3)
        if rc != 0:
            raise FfmpegError(f"FFmpeg завершился с ошибкой (код {rc}):\n{self._err.tail()}")

    def abort(self) -> None:
        """Прерывает запись и удаляет недописанный файл."""
        self._closed = True
        try:
            self._proc.kill()
        except OSError:
            pass
        try:
            self._proc.wait(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover
            pass
        try:
            if self._proc.stdin:
                self._proc.stdin.close()
        except OSError:
            pass
        try:
            self.output_path.unlink(missing_ok=True)
        except OSError:
            pass


def extract_frame(
    path: str | Path,
    width: int,
    height: int,
    at_sec: float = 0.0,
    *,
    color_space: str = "",
    src_height: int | None = None,
    ffmpeg: str | None = None,
    fit: str = "stretch",
) -> np.ndarray:
    """Один кадр видео (для превью и экспорта в изображение)."""
    with VideoReader(
        path, width, height, start_sec=max(0.0, at_sec), duration_sec=None, color_space=color_space,
        src_height=src_height, ffmpeg=ffmpeg, fit=fit,
    ) as reader:
        for frame in reader:
            return frame.copy()
    raise FfmpegError(f"В файле нет кадра на позиции {at_sec:.2f} с.")


# ---------------------------------------------------------------------------- звук таймлайна --
AUDIO_RATE = 48000


def build_timeline_audio(
    segments: list[tuple[Path, float, float, float]],
    total_duration: float,
    output_path: Path,
    *,
    ffmpeg: str | None = None,
) -> Path:
    """Сводит звук клипов таймлайна в один WAV (PCM 16 бит, 48 кГц, стерео) длиной ``total_duration``.

    ``segments`` — ``(файл, начало в файле, длительность, позиция на таймлайне)``. Каждый кусок вырезается,
    сдвигается на свою позицию и микшируется поверх тишины полной длины: пропуски между клипами остаются тишиной,
    звук короче видео не сдвигает следующие клипы, а клипы разных слоёв, звучащие одновременно, складываются.
    """
    if not segments:
        raise FfmpegError("Нет клипов со звуком для сборки дорожки.")
    total = max(0.05, float(total_duration))
    cmd = [_need_ffmpeg(ffmpeg), "-y", "-v", "error", "-nostdin"]
    base = f"anullsrc=r={AUDIO_RATE}:cl=stereo,atrim=duration={total:.6f},asetpts=PTS-STARTPTS[base]"
    chains: list[str] = [base]
    labels = ["[base]"]
    for i, (path, start, dur, offset) in enumerate(segments):
        cmd += ["-i", str(path)]
        delay = max(0, round(float(offset) * AUDIO_RATE))
        chains.append(
            f"[{i}:a:0]aresample={AUDIO_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"atrim=start={max(0.0, float(start)):.6f}:duration={max(0.001, float(dur)):.6f},asetpts=PTS-STARTPTS,"
            f"adelay={delay}S|{delay}S[a{i}]"
        )
        labels.append(f"[a{i}]")
    n = len(labels)
    mix = f"{''.join(labels)}amix=inputs={n}:duration=first:dropout_transition=0:normalize=0,atrim=duration={total:.6f}[aout]"
    out_args = ["-map", "[aout]", "-c:a", "pcm_s16le", "-f", "wav", str(output_path)]

    def _run(graph: str) -> subprocess.CompletedProcess:
        return subprocess.run(cmd + ["-filter_complex", graph] + out_args, capture_output=True, creationflags=SUBPROCESS_FLAGS, timeout=1800)

    proc = _run(";".join(chains + [mix]))
    if proc.returncode != 0 and b"normalize" in proc.stderr:
        # ffmpeg старше 4.4 не знает amix=normalize — микшируем как умеем (громкость делится на число дорожек).
        proc = _run(";".join(chains + [mix.replace(":normalize=0", "")]))
    if proc.returncode != 0 or not output_path.exists():
        output_path.unlink(missing_ok=True)
        tail = proc.stderr.decode("utf-8", errors="replace").strip()[-600:]
        raise FfmpegError(f"Не удалось собрать звук таймлайна: {tail}")
    return output_path
