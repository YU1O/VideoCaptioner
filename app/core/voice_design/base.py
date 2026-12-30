"""通用音色设计引擎接口。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence

ProgressCallback = Callable[[str], None]


@dataclass(frozen=True)
class VoiceDesignEngineInfo:
    """音色设计引擎的展示信息与能力。"""

    id: str
    name: str
    description: str
    languages: Sequence[tuple[str, str]] = field(default_factory=tuple)
    default_language: str = "Chinese"
    example_description: str = ""


@dataclass
class VoiceDesignRequest:
    text: str
    description: str
    language: str
    output_path: str


@dataclass
class VoiceDesignResult:
    audio_path: str
    engine_id: str
    message: str = ""


class VoiceDesignEngine(ABC):
    """音色设计引擎基类；新增模型时实现这个接口并注册即可。"""

    info: VoiceDesignEngineInfo

    @abstractmethod
    def check_ready(self) -> Optional[str]:
        """返回不可用原因；可用时返回 None。"""

    @abstractmethod
    def design(
        self,
        request: VoiceDesignRequest,
        progress: Optional[ProgressCallback] = None,
    ) -> VoiceDesignResult:
        ...

    def close(self) -> None:
        """释放常驻进程或显存；默认无操作。"""
