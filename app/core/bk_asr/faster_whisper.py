import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import time
from functools import lru_cache
from pathlib import Path

from ..utils.logger import setup_logger
from ..utils.subprocess_helper import StreamReader
from .asr_data import ASRData, ASRDataSeg
from .base import BaseASR

logger = setup_logger("faster_whisper")


@lru_cache(maxsize=1)
def is_rtx_50_series() -> bool:
    """检测是否为 RTX 50 系显卡"""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as e:
        logger.debug("无法检测 GPU 型号: %s", e)
        return False

    if result.returncode != 0:
        logger.debug("nvidia-smi 检测失败: %s", result.stderr.strip())
        return False

    for gpu_name in result.stdout.splitlines():
        gpu_name = gpu_name.strip()
        if re.search(r"rtx\s*50\d{2}", gpu_name, re.IGNORECASE):
            logger.info("检测到 RTX 50 系显卡: %s", gpu_name)
            return True
    return False


@lru_cache(maxsize=4)
def _xxl_cuda_available(program: str) -> bool:
    """检查 faster-whisper-xxl 是否能使用 CUDA。"""
    try:
        result = subprocess.run(
            [program, "--checkcuda"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as e:
        logger.debug("faster-whisper CUDA 检测失败: %s", e)
        return False

    if result.returncode != 0:
        logger.debug("faster-whisper CUDA 检测返回 %s", result.returncode)
        return False

    output = f"{result.stdout}\n{result.stderr}"
    match = re.search(r"CUDA device:\s*(\d+)", output, re.IGNORECASE)
    if match:
        return int(match.group(1)) > 0
    return True


def resolve_faster_whisper_device(device: str) -> tuple[str, str]:
    """解析运行设备，返回 (实际设备, 程序名)。

    auto 优先使用 faster-whisper-xxl 的 CUDA；xxl 不存在或 CUDA 不可用时回退 CPU，
    此时若 xxl 存在仍优先使用 xxl（与原 cpu 分支行为一致）。
    """
    device = (device or "auto").strip().lower()
    xxl_path = shutil.which("faster-whisper-xxl")

    if device == "auto":
        if xxl_path and _xxl_cuda_available(xxl_path):
            return "cuda", "faster-whisper-xxl"
        logger.info("未检测到可用的 faster-whisper CUDA，auto 回退到 CPU")
        device = "cpu"

    if device == "cpu":
        if xxl_path:
            return "cpu", "faster-whisper-xxl"
        if not shutil.which("faster-whisper"):
            raise OSError("faster-whisper程序未找到，请确保已经下载。")
        return "cpu", "faster-whisper"

    if device == "cuda":
        if not xxl_path:
            raise OSError("faster-whisper-xxl 程序未找到，请确保已经下载。")
        return "cuda", "faster-whisper-xxl"

    raise ValueError(f"不支持的 Faster Whisper 运行设备: {device}")


class FasterWhisperASR(BaseASR):
    def __init__(
        self,
        audio_path: str,
        faster_whisper_program: str,
        whisper_model: str,
        model_dir: str,
        language: str = "zh",
        device: str = "cpu",
        output_dir: str = None,
        output_format: str = "srt",
        use_cache: bool = False,
        need_word_time_stamp: bool = False,
        # VAD 相关参数
        vad_filter: bool = True,
        vad_threshold: float = 0.4,
        vad_method: str = "",  # https://github.com/Purfview/whisper-standalone-win/discussions/231
        # 音频处理
        ff_mdx_kim2: bool = False,
        # 文本处理参数
        one_word: int = 0,
        sentence: bool = False,
        max_line_width: int = 100,
        max_line_count: int = 1,
        max_comma: int = 20,
        max_comma_cent: int = 50,
        prompt: str = None,
    ):
        super().__init__(audio_path, use_cache)

        # 基本参数
        self.model_path = whisper_model
        self.model_dir = model_dir
        self.faster_whisper_program = faster_whisper_program
        self.need_word_time_stamp = need_word_time_stamp
        self.language = language
        self.device = (device or "auto").strip().lower()
        self.output_dir = output_dir
        self.output_format = output_format

        # VAD 参数
        self.vad_filter = vad_filter
        self.vad_threshold = vad_threshold
        self.vad_method = vad_method

        # 音频处理参数
        self.ff_mdx_kim2 = ff_mdx_kim2

        # 文本处理参数
        self.one_word = one_word
        self.sentence = sentence
        self.max_line_width = max_line_width
        self.max_line_count = max_line_count
        self.max_comma = max_comma
        self.max_comma_cent = max_comma_cent
        self.prompt = prompt

        self.process = None

        # 断句宽度
        if self.language in ["zh", "ja", "ko"]:
            self.max_line_width = 30
        else:
            self.max_line_width = 90

        # 断句选项
        if self.need_word_time_stamp:
            self.one_word = 1
        else:
            self.one_word = 0
            self.sentence = True

        # 根据设备选择程序（auto 在此解析为 cuda/cpu）
        self.device, program = resolve_faster_whisper_device(self.device)
        self.faster_whisper_program = program
        if self.faster_whisper_program == "faster-whisper":
            self.vad_method = None

    def _build_command(self, audio_path: str) -> list[str]:
        """构建命令行参数"""

        cmd = [
            str(self.faster_whisper_program),
            "-m",
            str(self.model_path),
            # "--verbose", "true",
            "--print_progress",
        ]

        # 添加模型目录参数
        if self.model_dir:
            cmd.extend(["--model_dir", str(self.model_dir)])

        # 基本参数
        cmd.extend(
            [
                str(audio_path),
                "-d",
                self.device,
                "--output_format",
                self.output_format,
            ]
        )

        # 有指定语言才传 -l，空字符串让 faster-whisper 自动检测
        if self.language:
            cmd.extend(["-l", self.language])

        # 输出目录
        if self.output_dir:
            cmd.extend(["-o", str(self.output_dir)])
        else:
            cmd.extend(["-o", "source"])

        # VAD 相关参数
        if self.vad_filter:
            cmd.extend(
                [
                    "--vad_filter",
                    "true",
                    "--vad_threshold",
                    f"{self.vad_threshold:.2f}",
                ]
            )
            if self.vad_method:
                cmd.extend(["--vad_method", self.vad_method])
        else:
            cmd.extend(["--vad_filter", "false"])

        # 人声分离
        if self.ff_mdx_kim2 and self.faster_whisper_program.startswith(
            "faster-whisper-xxl"
        ):
            cmd.append("--ff_mdx_kim2")

        # 文本处理参数
        if self.one_word:
            self.one_word = 1
        else:
            self.one_word = 0
        if self.one_word in [0, 1, 2]:
            cmd.extend(["--one_word", str(self.one_word)])

        if self.sentence:
            cmd.extend(
                [
                    "--sentence",
                    "--max_line_width",
                    str(self.max_line_width),
                    "--max_line_count",
                    str(self.max_line_count),
                    "--max_comma",
                    str(self.max_comma),
                    "--max_comma_cent",
                    str(self.max_comma_cent),
                ]
            )

        # 提示词
        if self.prompt:
            cmd.extend(["--initial_prompt", self.prompt])

        # 完成的提示音
        cmd.extend(["--beep_off"])

        # 检测 50 系显卡，添加 compute_type 参数
        if is_rtx_50_series():
            cmd.extend(["--compute_type", "float16"])

        return cmd

    def _make_segments(self, resp_data: str) -> list[ASRDataSeg]:
        asr_data = ASRData.from_srt(resp_data)

        # 幻觉文本关键词列表
        hallucination_keywords = [
            "请不吝点赞 订阅 转发",
            "打赏支持明镜",
        ]

        # 过滤掉音乐标记和幻觉文本
        filtered_segments = []
        for seg in asr_data.segments:
            text = seg.text.strip()

            # 跳过音乐标记
            if text.startswith(("【", "[", "(", "（")):
                continue

            # 跳过包含幻觉关键词的文本
            if any(keyword in text for keyword in hallucination_keywords):
                continue

            filtered_segments.append(seg)

        return filtered_segments

    def _run(self, callback=None) -> str:
        if callback is None:
            callback = lambda x, y: None

        with tempfile.TemporaryDirectory() as temp_path:
            temp_dir = Path(temp_path)
            wav_path = temp_dir / "audio.wav"
            output_path = wav_path.with_suffix(".srt")

            if isinstance(self.audio_path, str):
                shutil.copy2(self.audio_path, wav_path)
            else:
                if self.file_binary:
                    wav_path.write_bytes(self.file_binary)
                else:
                    raise ValueError("No audio data available")

            cmd = self._build_command(wav_path)

            logger.info("Faster Whisper 执行命令: %s", " ".join(cmd))
            callback(5, "Whisper识别")

            self.process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="ignore",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )

            # 使用独立线程异步读取输出，避免管道阻塞
            reader = StreamReader(self.process)
            reader.start_reading()

            is_finish = False
            error_msg = ""
            last_progress = 0

            # 实时处理输出
            while True:
                # 检查进程状态
                if self.process.poll() is not None:
                    # 进程已结束，等待读取线程收尾并读取剩余输出
                    time.sleep(0.1)
                    for stream_name, line in reader.get_remaining_output():
                        line = line.strip()
                        if not line:
                            continue
                        if match := re.search(r"(\d+)%", line):
                            progress = int(match.group(1))
                            if progress == 100:
                                is_finish = True
                            mapped_progress = int(5 + (progress * 0.9))
                            if mapped_progress > last_progress:
                                last_progress = mapped_progress
                                callback(mapped_progress, f"{mapped_progress}%")
                        if "Subtitles are written to" in line:
                            is_finish = True
                            callback(100, "识别完成")
                        if "error" in line or "Error" in line:
                            error_msg += line
                            logger.error(line)
                        else:
                            logger.info(line)
                    break

                # 读取输出
                output = reader.get_output(timeout=0.1)
                if not output:
                    continue

                stream_name, line = output
                line = line.strip()
                if not line:
                    continue

                # 解析进度百分比
                if match := re.search(r"(\d+)%", line):
                    progress = int(match.group(1))
                    if progress == 100:
                        is_finish = True
                    mapped_progress = int(5 + (progress * 0.9))
                    # 只允许进度单调递增
                    if mapped_progress > last_progress:
                        last_progress = mapped_progress
                        callback(mapped_progress, f"{mapped_progress}%")
                if "Subtitles are written to" in line:
                    is_finish = True
                    callback(100, "识别完成")
                if "error" in line or "Error" in line:
                    error_msg += line
                    logger.error(line)
                else:
                    logger.info(line)

            logger.info("Faster Whisper 返回值: %s", self.process.returncode)
            if not is_finish:
                logger.error("Faster Whisper 错误: %s", error_msg)
                raise RuntimeError(error_msg)

            # 判断是否识别成功
            if not output_path.exists():
                raise RuntimeError(f"Faster Whisper 输出文件不存在: {output_path}")

            logger.info("Faster Whisper 识别完成")

            callback(100, "识别完成")

            return output_path.read_text(encoding="utf-8")

    def _get_key(self):
        """获取缓存key"""
        cmd = self._build_command("")
        cmd_hash = hashlib.md5(str(cmd).encode()).hexdigest()
        return f"{self.crc32_hex}-{cmd_hash}"
