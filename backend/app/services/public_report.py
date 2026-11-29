"""__NAME__领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService


class PublicReportService(BaseModuleService):
    MODULE = "public_report"
    ENTITY = "举报记录"
    OPERATION_TERM = "受理举报"
    LIST_FIELDS = ["举报内容", "举报人联系", "受理日期", "处理结论", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["举报内容", "举报人联系", "受理日期"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"受理举报": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = []

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        from app.business_engine import public_report_detail
        return public_report_detail(entry_id)

    def list_entries(self, **kwargs: Any):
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
        from app.business_engine import correct_public_report, transfer_public_report
        # 受理举报后立即转办：这一步幂等，重复提交不会生成第二张督办单。
        if action in {"受理举报", "转办督办", "转办整改"}:
            current = self.get_entry(entry_id)
            if current is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            if action == "受理举报":
                entry, message = super().run_action(entry_id, "受理举报")
                if entry is None:
                    return None, message
            elif current.get("status") != "已确认":
                # 未受理的举报不能靠“转办”隐式受理，也不留督办草稿。
                return None, "举报尚未受理，无法发起督办"
            result = transfer_public_report(entry_id, operator=operator)
            order = result.get("rectify_order_created")
            if not result.get("ok") or order is None:
                return None, result.get("message", "转办督办失败")
            # 返回举报自身（含来源关联、回执和督办单号），状态仍以举报为准。
            return self.get_entry(entry_id), result.get(
                "message", f"举报已转办为督办单{order.get('登记编号')}")
        # 从原举报更正责任单位，未下达草稿同步更新、已下达文书只追加更正。
        if action in {"更正责任单位", "受理更正", "补正责任单位"}:
            unit = (values or {}).get("责任单位")
            result = correct_public_report(
                entry_id,
                responsible_unit=unit,
                operator=operator,
                previous_unit=previous_unit,
            )
            if not result.get("ok"):
                return None, result.get("message", "受理更正失败")
            return self.get_entry(entry_id), result.get("message", "受理更正已记录")
        return super().run_action(entry_id, action)
