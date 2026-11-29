"""__NAME__领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService


class RectifyOrderService(BaseModuleService):
    MODULE = "rectify_order"
    ENTITY = "督办单"
    OPERATION_TERM = "下达督办"
    LIST_FIELDS = ["污染问题", "责任单位", "整改期限", "执法依据", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["污染问题", "责任单位", "整改期限"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"下达督办": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = []

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        from app.business_engine import rectify_order_detail
        return rectify_order_detail(entry_id)

    def list_entries(self, **kwargs: Any):
        # 打开工作台前先补齐历史来源关联，待下达列表不会把同一举报重复显示。
        from app.business_engine import ensure_source_links
        ensure_source_links()
        return super().list_entries(**kwargs)

    def run_action(
        self,
        entry_id: int,
        action: str,
        *,
        operator: str | None = None,
        values: dict[str, Any] | None = None,
        previous_unit: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        # 正式下达必须核对举报来源、转办回执和实际受理草稿。
        if action == "下达督办":
            from app.business_engine import issue_rectify_order
            result = issue_rectify_order(entry_id, operator=operator)
            if not result.get("ok"):
                return None, result.get("message", "督办单下达失败")
            return self.get_entry(entry_id), result["message"]
        # 从督办工作台更正责任单位时，把更正挂回原举报并留痕。
        if action in {"更正责任单位", "受理更正"}:
            from app.business_engine import correct_public_report, rectify_order_detail
            detail = rectify_order_detail(entry_id)
            if detail is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            report_id = (detail.get("source") or {}).get("report_id")
            if report_id is None:
                return None, f"{self.ENTITY} {entry_id} 没有可更正的公众举报来源"
            result = correct_public_report(
                report_id,
                responsible_unit=(values or {}).get("责任单位"),
                operator=operator,
                previous_unit=previous_unit,
            )
            if not result.get("ok"):
                return None, result.get("message", "受理更正失败")
            return self.get_entry(entry_id), result.get("message", "受理更正已记录")
        return super().run_action(entry_id, action)
