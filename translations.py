from __future__ import annotations

import json
import string

from nonebot import logger

from .config import TRANSLATIONS_FILE


def load_command_translations() -> dict[str, str]:
    """读取命令中文翻译映射。"""

    try:
        with TRANSLATIONS_FILE.open("r", encoding="utf-8") as file:
            raw_translations = json.load(file)
    except (OSError, json.JSONDecodeError) as exc:
        logger.error(f"读取 MC 命令翻译文件失败: {exc}")
        return {}

    if not isinstance(raw_translations, dict):
        logger.error("MC 命令翻译文件必须是 JSON 对象")
        return {}

    translations: dict[str, str] = {}
    for raw_command, raw_description in raw_translations.items():
        command = str(raw_command).strip().lower().lstrip("/")
        description = str(raw_description).strip()
        if command and description:
            translations[command] = description
    return translations


def _format_translation_template(template: str, words: list[str]) -> str | None:
    """用完整命令词序号填充翻译模板，参数不足时返回 None。"""

    formatter = string.Formatter()
    field_names = [
        field_name
        for _, field_name, _, _ in formatter.parse(template)
        if field_name is not None and field_name != ""
    ]

    try:
        indexes = [int(field_name) for field_name in field_names]
    except ValueError:
        logger.warning(f"命令翻译模板包含不支持的占位符: {template}")
        return None

    if any(index < 0 or index >= len(words) for index in indexes):
        return None
    return template.format(*words)


def translate_command(command: str, translations: dict[str, str]) -> str | None:
    """按最长命令前缀匹配中文模板。"""

    normalized_command = command.strip().lower().lstrip("/")
    if not normalized_command:
        return None

    words = command.strip().lstrip("/").split()
    for command_prefix in sorted(translations, key=len, reverse=True):
        if normalized_command == command_prefix or normalized_command.startswith(
            f"{command_prefix} "
        ):
            return _format_translation_template(translations[command_prefix], words)
    return None
