# app/core/storage/cache_manager.py
import hashlib
import json
import logging
from datetime import datetime, date, timedelta
from typing import Any, Dict, List, Optional, TypeVar, Generic
from sqlalchemy import and_
from sqlalchemy.orm import Session

from .constants import CACHE_CONFIG, OperationType, TranslatorType
from .database import DatabaseManager
from .models import (
    LLMCache,
    TranslationCache,
    UsageStatistics,
    ASRCache,
    ASRRateLimitRecord,
    DailyServiceUsage,
    KeyValueCacheEntry,
)
from app.config import CACHE_PATH

logger = logging.getLogger(__name__)

ASR_CACHE_MAX_AGE = timedelta(days=2)

# 全局缓存开关（设置页“启用缓存”控制 ASR / LLM / 翻译缓存）
_cache_enabled = True


def set_cache_enabled(enabled: bool) -> None:
    global _cache_enabled
    _cache_enabled = bool(enabled)


def is_cache_enabled() -> bool:
    return _cache_enabled


class BaseManager:
    """基础管理器类，提供通用的数据库操作和错误处理"""

    def __init__(self, db_manager: DatabaseManager):
        self.db_manager = db_manager
        self._setup_logging()

    def _setup_logging(self):
        """设置日志记录"""
        self.logger = logging.getLogger(self.__class__.__name__)

    def _handle_db_error(self, operation: str, error: Exception) -> None:
        """统一处理数据库错误"""
        error_msg = f"Error during {operation}: {str(error)}"
        self.logger.error(error_msg)
        raise type(error)(error_msg) from error

    @staticmethod
    def _generate_hash(content: str, params: Optional[Dict[str, Any]] = None) -> str:
        """生成内容和参数的组合哈希值"""
        if not content:
            raise ValueError("Content cannot be empty")
        params = params or {}
        combined = f"{content}{json.dumps(params, sort_keys=True)}"
        return hashlib.md5(combined.encode()).hexdigest()

    def _validate_translator_type(self, translator_type: str) -> None:
        """验证翻译器类型"""
        valid_types = [t.value for t in TranslatorType]
        if translator_type not in valid_types:
            raise ValueError(f"Invalid translator type. Must be one of: {valid_types}")

    def _validate_operation_type(self, operation_type: str) -> None:
        """验证操作类型"""
        valid_types = [t.value for t in OperationType]
        if operation_type not in valid_types:
            raise ValueError(f"Invalid operation type. Must be one of: {valid_types}")


class CacheManager(BaseManager):
    """缓存管理器，提供高级缓存操作接口"""

    def __init__(self, app_data_path: str):
        if not app_data_path:
            raise ValueError("app_data_path cannot be empty")
        super().__init__(DatabaseManager(app_data_path))

    def cleanup_old_cache(self) -> None:
        """清理过期缓存（ASR 缓存保留 2 天，翻译/LLM 缓存保留 30 天）"""
        cleanup_date = datetime.utcnow() - CACHE_CONFIG["max_age"]
        asr_cleanup_date = datetime.utcnow() - ASR_CACHE_MAX_AGE
        try:
            with self.db_manager.get_session() as session:
                for model in [TranslationCache, LLMCache]:
                    session.query(model).filter(
                        model.created_at < cleanup_date
                    ).delete()
                session.query(ASRCache).filter(
                    ASRCache.updated_at < asr_cleanup_date
                ).delete()
                session.commit()
                self.logger.info("Cleaned up old cache entries")
        except Exception as e:
            self._handle_db_error("cleanup_old_cache", e)

    def get_translation(
        self, text: str, translator_type: str, **params
    ) -> Optional[str]:
        """获取翻译缓存"""
        if not is_cache_enabled():
            return None
        if not text:
            raise ValueError("Text cannot be empty")
        self._validate_translator_type(translator_type)

        hash_key = self._generate_hash(text, params)
        try:
            with self.db_manager.get_session() as session:
                cache_result = (
                    session.query(TranslationCache)
                    .filter_by(content_hash=hash_key, translator_type=translator_type)
                    .first()
                )
                return str(cache_result.translated_text) if cache_result else None
        except Exception as e:
            self.logger.error(f"Error getting translation cache: {str(e)}")
            return None

    def set_translation(
        self, text: str, translated_text: str, translator_type: str, **params
    ):
        """设置翻译缓存"""
        if not is_cache_enabled():
            return
        if not text or not translated_text:
            raise ValueError("Text and translated text cannot be empty")
        self._validate_translator_type(translator_type)

        hash_key = self._generate_hash(text, params)
        try:
            with self.db_manager.get_session() as session:
                translation = TranslationCache(
                    source_text=text,
                    translated_text=translated_text,
                    translator_type=translator_type,
                    params=params,
                    content_hash=hash_key,
                )
                session.add(translation)
                session.commit()
                # self.logger.info(f"Cached translation for {translator_type}")
        except Exception as e:
            self.logger.error(f"Error setting translation cache: {str(e)}")
            raise

    def get_llm_result(self, prompt: str, model_name: str, **params) -> Optional[str]:
        """获取LLM结果缓存"""
        if not is_cache_enabled():
            return None
        if not prompt or not model_name:
            raise ValueError("Prompt and model name cannot be empty")

        hash_key = self._generate_hash(prompt, params)
        try:
            with self.db_manager.get_session() as session:
                result = (
                    session.query(LLMCache)
                    .filter_by(content_hash=hash_key, model_name=model_name)
                    .first()
                )
                return str(result.result) if result else None
        except Exception as e:
            self.logger.error(f"Error getting LLM cache: {str(e)}")
            return None

    def set_llm_result(self, prompt: str, result: str, model_name: str, **params):
        """设置LLM结果缓存"""
        if not is_cache_enabled():
            return
        if not prompt or not result or not model_name:
            raise ValueError("Prompt, result and model name cannot be empty")

        hash_key = self._generate_hash(prompt, params)
        try:
            with self.db_manager.get_session() as session:
                llm_result = LLMCache(
                    prompt=prompt,
                    result=result,
                    model_name=model_name,
                    params=params,
                    content_hash=hash_key,
                )
                session.add(llm_result)
                session.commit()
                # self.logger.info(f"Cached LLM result for {model_name}")
        except Exception as e:
            self.logger.error(f"Error setting LLM cache: {str(e)}")
            raise

    def update_usage_stats(
        self, operation_type: str, service_name: str, token_count: int = 0
    ):
        """更新使用统计"""
        self._validate_operation_type(operation_type)
        if not service_name:
            raise ValueError("Service name cannot be empty")
        if token_count < 0:
            raise ValueError("Token count cannot be negative")

        try:
            with self.db_manager.get_session() as session:
                stats = (
                    session.query(UsageStatistics)
                    .filter_by(operation_type=operation_type, service_name=service_name)
                    .first()
                )

                if not stats:
                    stats = UsageStatistics(
                        operation_type=operation_type,
                        service_name=service_name,
                        call_count=0,
                        token_count=0,
                    )
                    session.add(stats)
                    session.flush()

                session.query(UsageStatistics).filter_by(
                    operation_type=operation_type, service_name=service_name
                ).update(
                    {
                        "call_count": UsageStatistics.call_count + 1,
                        "token_count": UsageStatistics.token_count + token_count,
                        "last_updated": datetime.utcnow(),
                    }
                )

                session.commit()
                self.logger.info(
                    f"Updated usage stats for {operation_type}:{service_name}"
                )
        except Exception as e:
            self.logger.error(f"Error updating usage stats: {str(e)}")
            raise

    def get_usage_stats(
        self, operation_type: Optional[str] = None
    ) -> Dict[str, Dict[str, Any]]:
        """获取使用统计信息"""
        if operation_type:
            self._validate_operation_type(operation_type)

        try:
            with self.db_manager.get_session() as session:
                query = session.query(UsageStatistics)
                if operation_type:
                    query = query.filter_by(operation_type=operation_type)

                stats = query.all()
                return {
                    f"{stat.operation_type}_{stat.service_name}": {
                        "call_count": stat.call_count,
                        "token_count": stat.token_count,
                        "last_updated": stat.last_updated.isoformat(),
                    }
                    for stat in stats
                }
        except Exception as e:
            self.logger.error(f"Error getting usage stats: {str(e)}")
            return {}

    def get_asr_result(self, crc32_hex: str, asr_type: str) -> Optional[dict]:
        """获取语音识别缓存结果（超过 2 天视为过期并清理）"""
        if not is_cache_enabled():
            return None
        if not crc32_hex or not asr_type:
            raise ValueError("CRC32 hex and ASR type cannot be empty")

        try:
            with self.db_manager.get_session() as session:
                result = (
                    session.query(ASRCache)
                    .filter_by(crc32_hex=crc32_hex, asr_type=asr_type)
                    .first()
                )
                if not result:
                    return None

                last_updated = result.updated_at or result.created_at
                if (
                    last_updated is not None
                    and last_updated < datetime.utcnow() - ASR_CACHE_MAX_AGE
                ):
                    session.delete(result)
                    session.commit()
                    return None
                return result.result_data  # type: ignore
        except Exception as e:
            self.logger.error(f"Error getting ASR cache: {str(e)}")
            return None

    def set_asr_result(self, crc32_hex: str, asr_type: str, result_data: dict):
        """设置语音识别缓存结果"""
        if not is_cache_enabled():
            return
        if not crc32_hex or not asr_type or not result_data:
            raise ValueError("CRC32 hex, ASR type and result data cannot be empty")

        try:
            with self.db_manager.get_session() as session:
                # 检查是否已存在相同的缓存
                existing_cache = (
                    session.query(ASRCache)
                    .filter_by(crc32_hex=crc32_hex, asr_type=asr_type)
                    .first()
                )
                if existing_cache:
                    session.query(ASRCache).filter_by(
                        crc32_hex=crc32_hex, asr_type=asr_type
                    ).update(
                        {"result_data": result_data, "updated_at": datetime.utcnow()}
                    )
                else:
                    asr_cache = ASRCache(
                        crc32_hex=crc32_hex, asr_type=asr_type, result_data=result_data
                    )
                    session.add(asr_cache)

                session.commit()
                self.logger.info(f"Cached ASR result for {asr_type}")
        except Exception as e:
            self.logger.error(f"Error setting ASR cache: {str(e)}")
            raise

    def check_and_record_asr_rate_limit(
        self,
        service_name: str,
        audio_duration: float,
        max_calls: int,
        max_duration: float,
        window_seconds: int,
    ) -> tuple[bool, str]:
        """检查公共 ASR 滑动窗口限流；通过后记录本次调用时长。"""
        if not service_name or max_calls <= 0 or max_duration <= 0:
            raise ValueError("Invalid ASR rate limit parameters")
        duration = max(0.0, float(audio_duration or 0.0))
        now = datetime.utcnow()
        cutoff = now - timedelta(seconds=window_seconds)

        try:
            with self.db_manager.get_session() as session:
                records = (
                    session.query(ASRRateLimitRecord)
                    .filter(
                        ASRRateLimitRecord.service_name == service_name,
                        ASRRateLimitRecord.created_at >= cutoff,
                    )
                    .all()
                )
                call_count = len(records)
                total_duration = sum(record.audio_duration or 0.0 for record in records)

                if total_duration + duration > max_duration:
                    return False, "duration"
                if call_count >= max_calls:
                    return False, "calls"

                session.add(
                    ASRRateLimitRecord(
                        service_name=service_name,
                        audio_duration=duration,
                        created_at=now,
                    )
                )
                # 顺便清理该服务的过期记录，避免表无限增长
                session.query(ASRRateLimitRecord).filter(
                    ASRRateLimitRecord.service_name == service_name,
                    ASRRateLimitRecord.created_at < cutoff,
                ).delete(synchronize_session=False)
                session.commit()
                return True, ""
        except Exception as e:
            self.logger.error(f"Error checking ASR rate limit: {str(e)}")
            raise


class KeyValueCacheStore(BaseManager):
    """基于 SQLite 的通用键值状态存储，不随全局推理缓存开关关闭。"""

    def get(self, key: str, default=None):
        if not key:
            return default
        try:
            with self.db_manager.get_session() as session:
                entry = (
                    session.query(KeyValueCacheEntry).filter_by(key=key).first()
                )
                if not entry:
                    return default
                if entry.expires_at is not None and entry.expires_at < datetime.utcnow():
                    session.delete(entry)
                    session.commit()
                    return default
                return entry.value
        except Exception as e:
            self.logger.error(f"Error getting key-value cache: {str(e)}")
            return default

    def set(self, key: str, value, expire: Optional[int] = None):
        if not key:
            raise ValueError("Key cannot be empty")
        now = datetime.utcnow()
        expires_at = (
            now + timedelta(seconds=expire) if expire is not None else None
        )
        try:
            with self.db_manager.get_session() as session:
                entry = (
                    session.query(KeyValueCacheEntry).filter_by(key=key).first()
                )
                if entry:
                    entry.value = value
                    entry.expires_at = expires_at
                    entry.updated_at = now
                else:
                    session.add(
                        KeyValueCacheEntry(
                            key=key,
                            value=value,
                            expires_at=expires_at,
                            updated_at=now,
                        )
                    )
                session.commit()
        except Exception as e:
            self.logger.error(f"Error setting key-value cache: {str(e)}")
            raise


_version_state_cache: Optional[KeyValueCacheStore] = None


def get_version_state_cache() -> KeyValueCacheStore:
    """获取版本检查状态缓存（懒加载，复用本地 cache.db）。"""
    global _version_state_cache
    if _version_state_cache is None:
        _version_state_cache = KeyValueCacheStore(
            DatabaseManager(str(CACHE_PATH))
        )
    return _version_state_cache


class ServiceUsageManager(BaseManager):
    """服务使用管理器"""

    def get_service_usage(self, service_name: str) -> Optional[DailyServiceUsage]:
        """获取今日服务使用记录"""
        if not service_name:
            raise ValueError("Service name cannot be empty")

        today = date.today()
        try:
            with self.db_manager.get_session() as session:
                usage = (
                    session.query(DailyServiceUsage)
                    .filter(
                        and_(
                            DailyServiceUsage.service_name == service_name,
                            DailyServiceUsage.usage_date == today,
                        )
                    )
                    .first()
                )
                if usage:
                    session.refresh(usage)  # 确保获取最新数据
                return usage
        except Exception as e:
            self._handle_db_error("get_service_usage", e)
            return None

    def increment_usage(self, service_name: str, daily_limit: int) -> bool:
        """增加服务使用次数"""
        if not service_name or daily_limit <= 0:
            raise ValueError("Invalid service name or daily limit")

        today = date.today()
        try:
            with self.db_manager.get_session() as session:
                try:
                    result = (
                        session.query(DailyServiceUsage)
                        .filter(
                            and_(
                                DailyServiceUsage.service_name == service_name,
                                DailyServiceUsage.usage_date == today,
                            )
                        )
                        .first()
                    )

                    if result:
                        if result.usage_count >= daily_limit:
                            return False
                        result.usage_count += 1
                    else:
                        session.add(
                            DailyServiceUsage(
                                service_name=service_name,
                                usage_date=today,
                                usage_count=1,
                                daily_limit=daily_limit,
                            )
                        )

                    session.commit()
                    return True
                except Exception:
                    session.rollback()
                    raise
        except Exception as e:
            self._handle_db_error("increment_usage", e)
            return False

    def check_service_available(self, service_name: str, daily_limit: int) -> bool:
        """检查服务是否可用"""
        if not service_name or daily_limit <= 0:
            raise ValueError("Invalid service name or daily limit")

        try:
            with self.db_manager.get_session() as session:
                usage = (
                    session.query(DailyServiceUsage)
                    .filter(
                        and_(
                            DailyServiceUsage.service_name == service_name,
                            DailyServiceUsage.usage_date == date.today(),
                        )
                    )
                    .first()
                )
                if usage:
                    session.refresh(usage)  # 确保获取最新数据
                return not usage or usage.usage_count < daily_limit
        except Exception as e:
            self._handle_db_error("check_service_available", e)
            return False

    def get_remaining_usage(self, service_name: str, daily_limit: int) -> int:
        """获取服务剩余可用次数"""
        if not service_name or daily_limit <= 0:
            raise ValueError("Invalid service name or daily limit")

        try:
            with self.db_manager.get_session() as session:
                usage = (
                    session.query(DailyServiceUsage)
                    .filter(
                        and_(
                            DailyServiceUsage.service_name == service_name,
                            DailyServiceUsage.usage_date == date.today(),
                        )
                    )
                    .first()
                )
                if usage:
                    session.refresh(usage)  # 确保获取最新数据
                    return max(0, daily_limit - usage.usage_count)
                return daily_limit
        except Exception as e:
            self._handle_db_error("get_remaining_usage", e)
            return 0
