from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock


PLUGIN_DIR = Path(__file__).resolve().parents[1]
PACKAGE_NAME = "nonebot_plugin_minecraft_tools_test"

package = ModuleType(PACKAGE_NAME)
package.__path__ = [str(PLUGIN_DIR)]
sys.modules[PACKAGE_NAME] = package

nonebot = ModuleType("nonebot")
nonebot.get_driver = Mock()
sys.modules.setdefault("nonebot", nonebot)

log_module = ModuleType(f"{PACKAGE_NAME}.log")
log_module.logger = Mock()
sys.modules[f"{PACKAGE_NAME}.log"] = log_module

spec = importlib.util.spec_from_file_location(
    f"{PACKAGE_NAME}.config",
    PLUGIN_DIR / "config.py",
)
assert spec is not None and spec.loader is not None
config_module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = config_module
spec.loader.exec_module(config_module)


class DailyReportTimeConfigTest(unittest.TestCase):
    """验证日报发送时间配置的默认值、解析和回退行为。"""

    def get_daily_report_time(self, config: SimpleNamespace) -> tuple[int, int, int]:
        self.assertTrue(
            hasattr(config_module, "get_daily_report_time"),
            "config.py 应提供 get_daily_report_time()",
        )
        return config_module.get_daily_report_time(config)

    def test_missing_value_uses_end_of_day_default(self) -> None:
        report_time = self.get_daily_report_time(SimpleNamespace())

        self.assertEqual(report_time, (23, 59, 59))
        self.assertEqual(
            getattr(config_module, "DEFAULT_DAILY_REPORT_TIME", None),
            "23:59:59",
        )

    def test_valid_value_uses_strict_24_hour_time(self) -> None:
        config = SimpleNamespace(minecraft_daily_report_time="08:05:09")

        self.assertEqual(self.get_daily_report_time(config), (8, 5, 9))

    def test_invalid_values_fall_back_to_default(self) -> None:
        invalid_values = (
            "24:00:00",
            "23:60:00",
            "23:59:60",
            "8:05:09",
            "08:05",
            "not-a-time",
            "",
            None,
        )

        for raw_value in invalid_values:
            with self.subTest(raw_value=raw_value):
                config = SimpleNamespace(minecraft_daily_report_time=raw_value)
                self.assertEqual(
                    self.get_daily_report_time(config),
                    (23, 59, 59),
                )


if __name__ == "__main__":
    unittest.main()
